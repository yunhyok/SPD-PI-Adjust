"""Estimate changes at DUT ports, anchored to the supplied PowerSI sweep."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np

from .compute import Engine
from .spd import Board, Cap
from .spice import Model, parse_model
from .touchstone import Network, Port


@dataclass(frozen=True)
class Target:
    mhz: float
    percent: float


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


def sample(network: Network, hz: np.ndarray) -> np.ndarray:
    hz = snap(network.hz, hz)
    if not covers(network.hz, hz):
        raise ValueError(
            f"Touchstone 범위를 벗어난 목표입니다. "
            f"측정 범위 {network.hz[0] / 1e6:g} ~ {network.hz[-1] / 1e6:g} MHz"
        )
    return np.array([np.interp(hz, network.hz, z) for z in network.z.T])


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
        self.order = {c.ref: i for i, c in enumerate(ordered)}
        self.step = self.spread * (0.00064 * np.sqrt(self.hz / 1e8) + 2j * np.pi * self.hz * 4e-12)
        self.pos = np.array([c.distance for c in ordered])
        self.admittance = np.array([self.branches[c.ref] for c in ordered])
        # Cache every nearest-first cut. Arbitrary edits reuse the unchanged tail.
        self.tail = np.empty_like(self.admittance)
        self.tail[-1] = 1 / self.admittance[-1]
        for j in range(len(ordered) - 2, -1, -1):
            far = self.tail[j + 1] + self.step * (self.pos[j + 1] - self.pos[j])
            self.tail[j] = 1 / (self.admittance[j] + 1 / far)

    def estimate(self, removed):
        if not removed:
            return self.original
        cut = {self.order[ref] for ref in removed}
        last = max(cut)
        with np.errstate(all="ignore"):
            if len(cut) == last + 1:
                z = self.tail[last + 1] + self.step * (self.pos[last + 1] - self.pos[0])
            else:
                end = last + 1
                z = self.tail[end] if end < len(self.tail) else None
                for j in range(last, -1, -1):
                    if j in cut:
                        continue
                    y = self.admittance[j]
                    if z is not None:
                        y = y + 1 / (z + self.step * (self.pos[end] - self.pos[j]))
                    z = 1 / y
                    end = j
                z = z + self.step * (self.pos[end] - self.pos[0])
            return self.original + (z - self.tail[0])


@dataclass
class Channel:
    name: str
    rails: tuple[Rail, ...]
    limits: np.ndarray
    reason: str = ""

    def __post_init__(self):
        self.before = np.abs([r.original for r in self.rails])
        self.initial = deviation(self.before)
        self.refs = {c.ref for r in self.rails for c in r.caps}
        self.eligible = {
            c.ref
            for r in self.rails
            for c in r.caps
            if c.adjustable and c.ref in r.branches and r.count > 1 and not self.reason
        }
        self.suggested = frozenset()
        self.set_removed(set())

    def set_removed(self, refs):
        if not set(refs) <= self.eligible:
            raise ValueError("이 채널에서 제거할 수 없는 부품입니다.")
        after = []
        for rail in self.rails:
            selected = rail.branches.keys() & refs
            if selected and len(selected) >= len(rail.branches):
                raise ValueError("NET마다 활성 Decap을 1개 이상 남겨야 합니다.")
            after.append(rail.estimate(selected))
        values = np.abs(after)
        result = deviation(values)
        self.removed = frozenset(refs)
        self.after = values
        self.predicted = result

    @property
    def met(self):
        return not self.reason and bool(np.all(self.predicted <= self.limits))

    @property
    def increased_peak(self):
        return bool(np.any(self.after.max(axis=0) > self.before.max(axis=0) * (1 + 1e-10)))


def _search(channel, models, include_larger):
    """Walk nearest-first lists, trying the next part on each site.

    Re-evaluate all targets on every move. Prefer a less uneven result among
    similarly effective steps. Keep the best feasible prefix if a limit is tight.
    """
    peak = channel.before.max(axis=0)
    if np.any(peak <= 0):
        return set()
    limits = channel.limits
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
    current = channel.before.copy()
    selected = set()
    removed = [set() for _ in channel.rails]
    best = set()

    def violation(d):
        residual = np.maximum(0, (d - limits) / scale)
        return residual.max(), residual.sum()

    best_score = violation(channel.initial)
    while True:
        candidates = []
        for i, rank, queue in lists:
            if not queue or counts[i] <= 1:
                continue
            rail = channel.rails[i]
            c = queue[-1]
            value = abs(rail.estimate(removed[i] | {c.ref}))
            if (
                not np.isfinite(value).all()
                or np.any(value > peak * (1 + 1e-10))
                or not np.any(value > current[i])
            ):
                continue
            trial = current.copy()
            trial[i] = value
            dev = deviation(trial)
            if np.any((channel.initial <= limits) & (dev > limits)):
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
            candidates.append((score, i, queue, trial, dev))
        if not candidates:
            break
        _, i, queue, current, dev = min(candidates, key=lambda v: v[0])
        ref = queue.pop().ref
        selected.add(ref)
        removed[i].add(ref)
        counts[i] -= 1
        score = violation(dev)
        if score < best_score or (not score[0] and np.all(dev <= aim)):
            best, best_score = selected.copy(), score
        if np.all(dev <= aim):
            break
    return best


def recommend(channel: Channel, models, allow_larger=False):
    channel.set_removed(set())
    if channel.met or not channel.eligible:
        channel.suggested = frozenset()
        return
    refs = _search(channel, models, False)
    channel.set_removed(refs)
    if allow_larger and not channel.met:
        alternative = _search(channel, models, True)
        previous = np.maximum(0, channel.predicted - channel.limits)
        channel.set_removed(alternative)
        improved = np.maximum(0, channel.predicted - channel.limits)
        if (improved.max(), improved.sum(), len(alternative)) >= (
            previous.max(),
            previous.sum(),
            len(refs),
        ):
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
) -> list[Channel]:
    if not 1 <= len(targets) <= 3 or len({t.mhz for t in targets}) != len(targets):
        raise ValueError("서로 다른 주파수 1~3개를 지정하세요.")
    if any(
        not math.isfinite(t.mhz) or t.mhz <= 0 or not math.isfinite(t.percent) or t.percent < 0
        for t in targets
    ):
        raise ValueError("주파수는 양수, 목표 편차는 0 이상으로 입력하세요.")
    hz = snap(network.hz, [t.mhz * 1e6 for t in targets])
    limits = np.array([t.percent for t in targets])
    base = sample(network, hz)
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
        sites.add(p.site)
        groups[p.channel].append(p)
    if not groups or len(sites) < 2:
        raise ValueError("비교할 DUT SITE가 2개 이상 필요합니다. 포트 연결을 확인하세요.")
    by_net = defaultdict(list)
    for c in board.caps:
        by_net[c.net].append(c)
    z_models = {}
    for part, model in models.items():
        try:
            z_models[part] = model.impedance(hz)
        except (ValueError, FloatingPointError, np.linalg.LinAlgError):
            continue
    channels = []
    for name, group in groups.items():
        rails = []
        for p in sorted(group, key=lambda x: (len(x.site), x.site)):
            caps = tuple(by_net[p.net])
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
            rails.append(Rail(p, caps, base[p.index], branches, issue, hz))
        missing = sites - {p.site for p in group}
        issue = "누락 SITE " + ", ".join(sorted(missing)) if missing else ""
        channel = Channel(name, tuple(rails), limits, issue)
        channels.append(channel)
    pending = [ch for ch in channels if not ch.met and ch.eligible]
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
