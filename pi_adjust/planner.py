"""Estimate changes at DUT ports, anchored to the supplied PowerSI sweep."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from itertools import combinations, product

import numpy as np

from .compute import Engine
from .spd import Board, Cap
from .spice import Model, parse_model
from .touchstone import Network, Port

MINIMIZE_LIMIT = 3.0
MINIMIZE_BOUND = math.nextafter(MINIMIZE_LIMIT, 0.0)


@dataclass(frozen=True)
class Target:
    mhz: float
    percent: float

    @property
    def minimize(self):
        return self.percent == 1

    @property
    def label(self):
        return "1% 최소화 (<3%)" if self.minimize else f"≤ {self.percent:.10g}%"

    def accepts(self, value):
        return bool(value <= (MINIMIZE_BOUND if self.minimize else self.percent))

    def display(self, value, digits=3):
        shown = f"{value:.{digits}f}"
        if self.minimize and self.accepts(value) and float(shown) == MINIMIZE_LIMIT:
            return "<" + shown
        if not self.minimize and not self.accepts(value) and float(shown) <= self.percent:
            return f">{self.percent:.10g}"
        return shown


@dataclass(frozen=True)
class ChannelSetting:
    enabled: bool = True
    targets: tuple[Target, ...] | None = None  # None follows the common targets.


def validate_targets(targets):
    if not 1 <= len(targets) <= 3 or len({t.mhz for t in targets}) != len(targets):
        raise ValueError("서로 다른 주파수 1~3개를 지정하세요.")
    if any(
        not math.isfinite(t.mhz) or t.mhz <= 0 or not math.isfinite(t.percent) or t.percent < 0
        for t in targets
    ):
        raise ValueError("주파수는 양수, 목표 편차는 0 이상으로 입력하세요.")


def deviation(values):
    """Input axes: SITE, frequency. Never round before comparing a limit."""
    values = np.asarray(values, dtype=float)
    mean = values.mean(axis=0)
    if not np.isfinite(values).all() or (values < 0).any() or np.any(mean <= 0):
        raise ValueError("평균이 0이거나 유효하지 않아 편차를 계산할 수 없습니다.")
    return 100 * (values.max(axis=0) - mean) / mean


def snap(samples, hz) -> np.ndarray:
    """Move a request onto the sample it equals up to unit-conversion rounding.

    0.0082 GHz × 1e9 and 8.2 MHz × 1e6 differ in the last bits. Without this an
    exact sample is reported as interpolated and the first sample as out of range.
    """
    samples = np.asarray(samples, dtype=float)
    hz = np.array(hz, dtype=float, ndmin=1)
    if samples.size:
        upper = np.clip(np.searchsorted(samples, hz), 0, samples.size - 1)
        for index in (np.maximum(upper - 1, 0), upper):
            near = np.isclose(hz, samples[index], rtol=1e-9, atol=0)
            hz[near] = samples[index][near]
    return hz


def covers(samples, hz) -> bool:
    """True when every request lies inside the sweep. No extrapolation."""
    hz = snap(samples, hz)
    return bool(len(samples) and hz.size and samples[0] <= hz.min() and hz.max() <= samples[-1])


def sample(network: Network, hz: np.ndarray, indices=None) -> np.ndarray:
    hz = snap(network.hz, hz)
    if not covers(network.hz, hz):
        raise ValueError(
            f"Touchstone 범위를 벗어난 목표입니다. "
            f"측정 범위 {network.hz[0] / 1e6:g} ~ {network.hz[-1] / 1e6:g} MHz"
        )
    if indices is None:
        indices = range(network.z.shape[1])
    return np.array([np.interp(hz, network.hz, network.z[:, i]) for i in indices])


def model_library(board: Board) -> tuple[dict[str, Model], list[str]]:
    models = {}
    warnings = []
    for part in sorted({c.part for c in board.caps}):
        try:
            models[part] = parse_model(board.models[part])
        except KeyError:
            warnings.append(f"{part} · .PartialCkt 미확인")
        except ValueError as e:
            warnings.append(f"{part} · {e}")
    return models, warnings


def branch_y(z, hz, distance):
    # Empirical mounting and spreading terms, not extracted routing parameters.
    mount_l = (0.14 + 0.012 * np.log1p(distance)) * 1e-9
    mount_r = 0.030 * np.sqrt(hz / 1e8)
    return 1 / (z + mount_r + 2j * np.pi * hz * mount_l)


@dataclass
class Rail:
    port: Port
    caps: tuple[Cap, ...]
    original: np.ndarray
    branches: dict[str, np.ndarray]
    reason: str
    hz: np.ndarray

    def __post_init__(self):
        self.count = sum(c.active for c in self.caps)
        if not self.branches:
            return
        ordered = sorted((c for c in self.caps if c.active), key=lambda c: (c.distance, c.ref))
        common = Counter(c.part for c in ordered).most_common(1)[0][0]
        d = [c.distance for c in ordered if c.part == common]
        # A compact bank is nearly parallel. An extended bank shares a series path.
        self.spread = float(np.clip((np.median(d) - min(d) - 2) / 2, 0, 1))
        self.pos = np.array([c.distance for c in ordered])
        # A lone near cap can have a different model. Use the inner half so a
        # distant outlier cannot inflate the path. Empirical ramp over 4–8 mm.
        gap = np.diff(self.pos[: self.count // 2 + 1]).max(initial=0)
        self.spread = max(self.spread, min(2, (gap - 4) / 2))
        self.order = {c.ref: i for i, c in enumerate(ordered)}
        self.step = self.spread * (0.00064 * np.sqrt(self.hz / 1e8) + 2j * np.pi * self.hz * 4e-12)
        self.admittance = np.array([self.branches[c.ref] for c in ordered])
        self.tail = np.empty_like(self.admittance)
        self._reduce()
        # A single shared path overstates spreading on parallel planes. A long
        # ladder's input impedance varies approximately with sqrt(series step).
        if self.spread:
            ratio = 0.4 * np.abs(self.original) / np.abs(self.tail[0])
            if np.any(ratio < 1):
                self.step *= np.minimum(1, ratio) ** 2
                self._reduce()

    def _reduce(self, holes=()):
        # Cache the impedance starting at each retained position.
        tail = self.tail.copy() if holes else self.tail
        start = max(holes) if holes else len(tail) - 1
        end = start + 1
        for j in range(start, -1, -1):
            if j in holes:
                continue
            y = self.admittance[j]
            if end < len(tail):
                y = y + 1 / (tail[end] + self.step * (self.pos[end] - self.pos[j]))
            tail[j] = 1 / y
            end = j
        return tail

    def estimate(self, removed, cache=None):
        if not removed:
            return self.original
        cut = {self.order[ref] for ref in removed}
        first = next(i for i in range(len(self.order)) if i not in cut)
        tail = self.tail
        with np.errstate(all="ignore"):
            if len(cut) != first:
                # Trying the same distant part after each nearby removal shares one reduction.
                holes = frozenset(i for i in cut if i > first)
                if cache is not None and holes in cache:
                    tail = cache[holes]
                else:
                    tail = self._reduce(holes)
                    if cache is not None:
                        if len(cache) == 12:
                            cache.pop(next(iter(cache)))
                        cache[holes] = tail
            z = tail[first] + self.step * (self.pos[first] - self.pos[0])
            return self.original + (z - self.tail[0])


@dataclass
class Channel:
    name: str
    rails: tuple[Rail, ...]
    targets: tuple[Target, ...]
    reason: str = ""
    enabled: bool = True
    preview: bool = False

    @property
    def tuned(self):
        return self.enabled and not self.preview

    def __post_init__(self):
        self.before = np.abs([r.original for r in self.rails])
        try:
            self.initial = deviation(self.before)
        except ValueError as exc:
            if self.tuned:
                raise ValueError(f"{self.name} · {exc}") from exc
            self.reason = str(exc)
            self.initial = np.full(len(self.targets), np.nan)
        self.limits = np.array([t.percent for t in self.targets])
        self.minimize = self.limits == 1
        self.bounds = np.where(self.minimize, MINIMIZE_BOUND, self.limits)
        self.refs = {c.ref for r in self.rails for c in r.caps}
        self.eligible = {
            c.ref
            for r in self.rails
            for c in r.caps
            if self.tuned and not self.reason and c.adjustable and c.ref in r.branches and r.count > 1
        }
        self.suggested = frozenset()
        self.set_removed(set())

    def set_removed(self, refs):
        if not set(refs) <= self.eligible:
            raise ValueError("이 채널에서 제거할 수 없는 부품입니다.")
        if not refs:
            self.removed = frozenset()
            self.after = self.before.copy()
            self.predicted = self.initial.copy()
            self.removal_warnings = []
            return
        after = []
        warnings = []
        for rail in self.rails:
            selected = rail.branches.keys() & refs
            if selected and len(selected) >= len(rail.branches):
                raise ValueError("NET마다 활성 Decap을 1개 이상 남겨야 합니다.")
            if selected:
                n = len(selected)
                if n >= 20 or n * 2 >= rail.count:
                    warnings.append(
                        f"{rail.port.net} · 대량 제거 {n:,}/{rail.count:,}개 ({n / rail.count:.1%})"
                    )
                remaining = {c.part for c in rail.caps if c.active and c.ref not in selected}
                for part in sorted({c.part for c in rail.caps if c.ref in selected} - remaining):
                    warnings.append(f"{rail.port.net} · {part} 전량 제거 · 공진 변화 확인")
            after.append(rail.estimate(selected))
        values = np.abs(after)
        result = deviation(values)
        self.removed = frozenset(refs)
        self.after = values
        self.predicted = result
        self.removal_warnings = warnings

    @property
    def met(self):
        return self.tuned and not self.reason and bool(np.all(self.predicted <= self.bounds))

    @property
    def needs_search(self):
        return bool(self.eligible) and (not self.met or np.any(self.predicted[self.minimize] > 0))

    def quality(self, dev):
        # Meet every bound first, then minimize the worst and total 1% deviations.
        residual = np.maximum(0, (dev - self.bounds) / np.maximum(self.bounds, 0.1))
        soft = dev[..., self.minimize]
        return (
            residual.max(axis=-1),
            residual.sum(axis=-1),
            soft.max(axis=-1, initial=0),
            soft.sum(axis=-1),
        )

    @property
    def increased_peak(self):
        return bool(np.any(self.after.max(axis=0) > self.before.max(axis=0) * (1 + 1e-10)))


def _joint_search(channel, lists, ceiling):
    """Compare all feasible combinations of nearest-first cuts on small banks."""
    choices = []
    size = len(channel.rails)
    for i, rail in enumerate(channel.rails):
        queues = [q for site, _, q in lists if site == i]
        lengths = [range(len(q) + 1) for q in queues]
        # Budget the Cartesian product, never the number of parts removed.
        if math.prod(map(len, lengths)) > 512:
            return None
        options = []
        for prefix in product(*lengths):
            if rail.count and sum(prefix) >= rail.count:
                continue
            cut = {c.ref for q, k in zip(queues, prefix) if k for c in q[-k:]}
            value = abs(rail.estimate(cut))
            if np.all(value <= ceiling):
                rank = sum(j * k for j, k in enumerate(prefix))
                options.append((cut, value, rank))
        size *= len(options)
        if size > 100_000:
            return None
        choices.append(options)
    indices = np.array(list(product(*(range(len(opts)) for opts in choices)))).T
    values, counts, ranks = [], [], []
    for opts, idx in zip(choices, indices):
        values.append(np.array([v for _, v, _ in opts])[idx])
        counts.append(np.array([len(refs) for refs, _, _ in opts])[idx])
        ranks.append(np.array([rank for _, _, rank in opts])[idx])
    # A zero mean invalidates only that combination, not all the other choices.
    valid = np.any(values, axis=0).all(axis=1)
    dev = deviation(np.asarray(values)[:, valid])
    broken = ((channel.initial <= channel.bounds) & (dev > channel.bounds)).any(axis=1)
    keys = (*channel.quality(dev), np.sum(counts, axis=0)[valid], np.sum(ranks, axis=0)[valid])
    best = np.lexsort((*reversed(keys), broken))[0]
    return set().union(*(opts[k][0] for opts, k in zip(choices, indices[:, valid][:, best])))


def _search(channel, models, include_larger):
    """Walk nearest-first lists, trying the next part on each site.

    Re-evaluate all targets on every move. Prefer a less uneven result among
    similarly effective steps. Keep the best feasible prefix if a limit is tight.
    """
    peak = channel.before.max(axis=0)
    if np.any(peak <= 0):
        return set()
    ceiling = peak * (1 + 1e-10)
    limits = channel.bounds
    minimize = channel.minimize.any()
    protected = channel.initial <= limits
    # Aim a little inside the requested limits, without editing passing channels.
    aim = np.where(channel.initial > limits, limits * 0.85, limits)
    scale = np.maximum(limits, 0.1)
    lists = []
    counts = np.array([r.count for r in channel.rails])
    for i, r in enumerate(channel.rails):
        groups = defaultdict(list)
        for c in r.caps:
            if c.ref in channel.eligible:
                groups[models[c.part].nominal].append(c)
        for rank, size in enumerate(sorted(groups)):
            if rank and not include_larger:
                break
            queue = sorted(groups[size], key=lambda c: (c.distance, c.ref), reverse=True)
            lists.append((i, rank, queue))
    if minimize or include_larger:
        joint = _joint_search(channel, lists, ceiling)
        if joint is not None:
            return joint
    current = channel.before.copy()
    selected = set()
    removed = [set() for _ in channel.rails]
    cache = [{} for _ in channel.rails]
    best = set()

    best_score = channel.quality(channel.initial)
    while True:
        candidates = []
        moves = []
        for i, rank, queue in lists:
            if not queue or counts[i] <= 1:
                continue
            rail = channel.rails[i]
            c = queue[-1]
            value = abs(rail.estimate(removed[i] | {c.ref}, cache[i]))
            if (
                not np.isfinite(value).all()
                or np.any(value > ceiling)
                or (not minimize and not np.any(value > current[i]))
            ):
                continue
            if minimize:
                moves.append((i, queue, value))
            trial = current.copy()
            trial[i] = value
            if not np.any(trial, axis=0).all():
                continue
            dev = deviation(trial)
            if np.any(protected & (dev > limits)):
                continue
            if minimize:
                score = channel.quality(dev)
                if score < best_score:
                    key = (score, rank, -counts[i], c.distance, c.ref)
                    candidates.append((key, [(i, queue)], trial, dev))
                continue
            excess = np.maximum(0, (dev - aim) / scale)
            shortfall = np.maximum(0, (peak - trial) / peak)
            unequal = np.mean((shortfall / (scale / 100)) ** 2)
            balance = counts[i] / max(1, counts.mean())
            score = (
                excess.max() + 0.1 * excess.sum() + unequal + 0.01 * rank - 0.75 * balance,
                rank,
                c.distance,
                c.ref,
            )
            candidates.append((score, [(i, queue)], trial, dev))
        if minimize and not candidates:
            # A single SITE can break a protected goal that a joint move preserves.
            for (i, q, a), (j, r, b) in combinations(moves, 2):
                if i == j:
                    continue
                trial = current.copy()
                trial[i], trial[j] = a, b
                if not np.any(trial, axis=0).all():
                    continue
                dev = deviation(trial)
                if np.any(protected & (dev > limits)):
                    continue
                score = channel.quality(dev)
                if score < best_score:
                    candidates.append((score, [(i, q), (j, r)], trial, dev))
        if not candidates:
            break
        _, steps, current, dev = min(candidates, key=lambda v: v[0])
        for i, queue in steps:
            ref = queue.pop().ref
            selected.add(ref)
            removed[i].add(ref)
            counts[i] -= 1
        score = channel.quality(dev)
        done = not any(score) if minimize else np.all(dev <= aim)
        if score < best_score or done:
            best, best_score = selected.copy(), score
        if done:
            break
    return best


def recommend(channel: Channel, models, allow_larger=False):
    channel.set_removed(set())
    if not channel.needs_search:
        channel.suggested = frozenset()
        return
    refs = _search(channel, models, False)
    channel.set_removed(refs)
    if allow_larger and channel.needs_search:
        alternative = _search(channel, models, True)
        previous = channel.quality(channel.predicted)
        channel.set_removed(alternative)
        if (channel.quality(channel.predicted), len(alternative)) >= (previous, len(refs)):
            channel.set_removed(refs)
    channel.suggested = channel.removed


def _suggest(channel, models, allow_larger):
    recommend(channel, models, allow_larger)
    return channel.suggested


def plan(
    board: Board,
    network: Network,
    ports: tuple[Port, ...],
    targets: tuple[Target, ...],
    models: dict[str, Model],
    allow_larger=False,
    engine: Engine | None = None,
    settings: dict[str, ChannelSetting] | None = None,
    *,
    preview=False,
) -> list[Channel]:
    validate_targets(targets)
    settings = settings or {}
    groups = defaultdict(list)
    seen = set()
    used = set()
    sites = set()
    for p in ports:
        if not p.dut:
            continue
        if not p.channel or not p.site or not p.net:
            raise ValueError(f"포트 {p.index + 1}의 채널, SITE, NET을 지정하세요.")
        if (p.channel, p.site) in seen or p.net in used:
            raise ValueError(f"중복된 채널·SITE 또는 NET입니다. 포트 연결을 확인하세요. ({p.net})")
        seen.add((p.channel, p.site))
        used.add(p.net)
        if p.channel not in settings or settings[p.channel].enabled:
            sites.add(p.site)
        groups[p.channel].append(p)
    if not groups or (not preview and len(sites) == 1):
        raise ValueError("비교할 DUT SITE가 2개 이상 필요합니다. 포트 연결을 확인하세요.")
    by_net = defaultdict(list)
    for c in board.caps:
        by_net[c.net].append(c)

    @cache
    def impedances(frequencies):
        result = {}
        for part, model in models.items():
            try:
                result[part] = model.impedance(frequencies)
            except (ValueError, FloatingPointError, np.linalg.LinAlgError):
                continue
        return result

    channels = []
    for name, group in groups.items():
        setting = settings.get(name, ChannelSetting())
        goals = targets if setting.targets is None else setting.targets
        group.sort(key=lambda p: (len(p.site), p.site))
        try:
            if setting.targets is not None:
                validate_targets(goals)
            hz = snap(network.hz, [t.mhz * 1e6 for t in goals])
            if not setting.enabled and not covers(network.hz, hz):
                # An unused common target can lie outside this sweep. Show an actual sample.
                positive = network.hz[network.hz > 0]
                if len(positive):
                    hz = positive[[np.argmin(abs(positive - hz[0]))]]
                    goals = (Target(hz[0] / 1e6, goals[0].percent),)
            base = sample(network, hz, [p.index for p in group])
        except ValueError as exc:
            raise ValueError(f"{name} · {exc}") from exc
        z_models = impedances(tuple(hz)) if setting.enabled and not preview else {}
        rails = []
        for p, original in zip(group, base):
            caps = tuple(by_net[p.net])
            if preview or not setting.enabled:
                rails.append(Rail(p, caps, original, {}, "", hz))
                continue
            active = [c for c in caps if c.active]
            issue = ""
            if not active:
                issue = "활성 Decap 없음"
            elif any(c.distance is None for c in active):
                issue = "DUT PAD 거리 미확인"
            elif any(c.part not in z_models for c in active):
                issue = "SPICE 모델 확인 필요"
            elif any(not c.adjustable for c in caps):
                issue = "Usage 확인 필요"
            branches = (
                {} if issue else {c.ref: branch_y(z_models[c.part], hz, c.distance) for c in active}
            )
            rails.append(Rail(p, caps, original, branches, issue, hz))
        missing = sites - {p.site for p in group} if setting.enabled else set()
        issue = "누락 SITE " + ", ".join(sorted(missing)) if missing else ""
        if preview and len(group) < 2:
            issue = "비교할 SITE 부족"
        channel = Channel(name, tuple(rails), goals, issue, setting.enabled, preview)
        channels.append(channel)
    pending = [ch for ch in channels if ch.needs_search]
    if engine and engine.limit > 1 and engine.pool and len(pending) > 1:
        # Reuse the file reader workers. Small projects avoid the Windows spawn cost.
        jobs = [engine.submit(_suggest, ch, models, allow_larger) for ch in pending]
        for ch, job in zip(pending, jobs):
            ch.set_removed(job.result())
            ch.suggested = ch.removed
    else:
        for ch in pending:
            recommend(ch, models, allow_larger)
    return channels
