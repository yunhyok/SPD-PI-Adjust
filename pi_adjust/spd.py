"""Read Sigrity connections and disable decaps without rewriting the layout."""

from __future__ import annotations

import hashlib
import math
import mmap
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .placement import Part, continued, logical, node_pad, read_parts


@dataclass(frozen=True, slots=True)
class Cap:
    ref: str
    part: str
    net: str
    layer: str
    x: float
    y: float
    gx: float | None
    gy: float | None
    distance: float | None
    active: bool
    adjustable: bool


@dataclass(frozen=True, slots=True)
class Terminal:
    name: str
    net: str
    side: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Edit:
    start: int
    end: int
    before: bytes
    after: bytes


@dataclass(frozen=True, slots=True)
class Board:
    path: Path
    caps: tuple[Cap, ...]
    pads: dict[str, tuple[tuple[float, float], ...]]
    models: dict[str, str]
    warnings: tuple[str, ...]
    grounds: frozenset[str]
    _signature: tuple[int, int, int, int] = field(repr=False)
    _digest: bytes = field(repr=False)
    _edits: dict[str, _Edit] = field(repr=False)
    terminals: tuple[Terminal, ...] = ()
    # Display only: every connected part with its pads and body, and what could not be drawn.
    parts: tuple[Part, ...] = field(default=(), repr=False)
    layout_notes: tuple[str, ...] = ()
    unselected: frozenset[str] = field(default_factory=frozenset, repr=False)


_NUMBER = rb"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_COORD = re.compile(rb"\b([XY])[ \t]*=[ \t]*(" + _NUMBER + rb")([a-zA-Z]+)?\b")
_LAYER = re.compile(rb"\bLayer[ \t]*=[ \t]*(\S+)", re.IGNORECASE)
_NODE = re.compile(rb"(?m)^(Node[^ \t\r\n:]+)(?:::(\S+))?[ \t]+X[ \t]*=", re.IGNORECASE)
_PIN = re.compile(rb"(?m)^[ \t]*(?![+*.])([^ \t\r\n]+)[ \t]+(\$?[^ \t\r\n]+)[ \t]*\r?$")
_GROUND = re.compile(r"^(?:[ADP]?GND|VSS|GROUND)(?:$|[_/\d])", re.IGNORECASE)
_CAP = re.compile(r"^C\d|^(?:CAP|CAPACITOR)(?:$|[_\d-])", re.IGNORECASE)
_GENERATOR = re.compile(rb'\bGenFromCkt(Model|Instance)[ \t]*=[ \t]*(?:"([^"]*)"|(\S+))', re.IGNORECASE)
_ATTR = re.compile(
    rb""""(?:[^"\\\r\n]|\\.)*"|'(?:[^'\\\r\n]|\\.)*'|(?P<quote>["'])|(?<!\S)Usage[ \t]*=[ \t]*(?P<value>\S+)""",
    re.IGNORECASE,
)
_UNIT = {
    b"mm": 1.0,
    b"um": 0.001,
    b"nm": 0.000001,
    b"m": 1000.0,
    b"cm": 10.0,
    b"mil": 0.0254,
    b"in": 25.4,
    b"inch": 25.4,
}
_CHUNK = 4 * 1024 * 1024


def _text(value: bytes) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return value.decode("cp949", errors="surrogateescape")


def _signature(stat: os.stat_result) -> tuple[int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _blocks(data: mmap.mmap, tag: bytes, end: bytes):
    """Keep searches in the small circuit tail on large layout files."""
    prefix = b"." + tag.lower()
    first = 0
    while data[first : first + len(prefix)].lower() != prefix or data[
        first + len(prefix) : first + len(prefix) + 1
    ] not in (b"", b" ", b"\t", b"\r", b"\n"):
        following = data.find(b"\n.", first)
        if following < 0:
            return
        first = following + 1
    headers = re.compile(rb"(?mi)^\." + tag + rb"(?=[ \t\r\n]|$)[ \t]*([^\r\n]*)\r?$")
    ending = re.compile(rb"(?mi)^\." + end + rb"[ \t]*\r?$")
    previous_end = first
    for header in headers.finditer(data, first):
        if header.start() < previous_end:
            raise ValueError("SPD 블록이 중첩되어 있습니다.")
        finish = ending.search(data, header.end())
        if finish is None:
            raise ValueError(f"SPD .{_text(tag)} 블록의 끝이 없습니다.")
        following = headers.search(data, header.end(), finish.start())
        if following:
            raise ValueError(f"SPD .{_text(tag)} 블록의 끝이 없습니다.")
        stop = finish.end()
        if data[stop : stop + 1] == b"\n":
            stop += 1
        yield header, data[header.end() : finish.start()], stop
        previous_end = stop


def _node_key(token: bytes) -> bytes:
    return token.split(b"::", 1)[0].rsplit(b".", 1)[-1]


def _usage(header: bytes, body: bytes, offset: int) -> tuple[bool, bool, _Edit | None]:
    # Only the workflow's verified Automatic / Enabled / Disabled states are writable.
    attrs = header.split(None, 3)
    start = len(header) if len(attrs) < 4 else header.find(attrs[3])
    lines = [(header[start:], offset + start)]
    position = offset + len(header)
    for line in body.splitlines(keepends=True):
        if line.lstrip().startswith(b"+"):
            # Keep the byte position even when identical continuation lines repeat.
            prefix = len(line) - len(line.lstrip(b" \t+"))
            lines.append((line[prefix:], position + prefix))
        position += len(line)
    fields = []
    for line, base in lines:
        for match in _ATTR.finditer(line):
            if match["quote"]:
                return False, False, None
            if match["value"]:
                if line[: match.start()].rstrip().endswith(b"=") or line[
                    match.end() :
                ].lstrip().startswith(b"="):
                    return False, False, None
                fields.append((match, base))
        if re.search(rb"\bUsage\b", _ATTR.sub(b"", line), re.IGNORECASE):
            return False, False, None
    if len(fields) > 1:
        return False, False, None
    if fields:
        match, base = fields[0]
        token = match["value"]
        if token not in (b"0b1000", b"0b111000"):
            return False, False, None
        return (
            token == b"0b1000",
            True,
            _Edit(base + match.start("value"), base + match.end("value"), token, b"0b111000"),
        )
    end = len(header.rstrip(b" \t\r\n"))
    return True, True, _Edit(offset + end, offset + end, b"", b" Usage = 0b111000")


def _coordinates(line: bytes) -> tuple[float, float, str] | None:
    coordinates = {}
    for match in _COORD.finditer(line):
        unit = (match[3] or b"").lower()
        if unit not in _UNIT or match[1] in coordinates:
            return None
        coordinates[match[1]] = float(match[2]) * _UNIT[unit]
    layer = _LAYER.search(line)
    if len(coordinates) != 2 or not all(math.isfinite(v) for v in coordinates.values()):
        return None
    return coordinates[b"X"], coordinates[b"Y"], _text(layer[1]) if layer else "Unknown"


def _terminal_side(header: bytes, positives: set[bytes], dut: set[bytes], lga: set[bytes]) -> str:
    labels = [a or b for _, a, b in _GENERATOR.findall(header)]
    sides = {
        "LGA" if b"LGA" in label.upper() else "DUT"
        for label in labels
        if b"LGA" in label.upper()
        or b"DUT" in label.upper()
        or re.search(rb"SITE\d", label, re.IGNORECASE)
    }
    if positives & dut:
        sides.add("DUT")
    if positives & lga:
        sides.add("LGA")
    if sides:
        return next(iter(sides)) if len(sides) == 1 else ""
    name = header.split(None, 1)[0].split(b"::", 1)[0].upper()
    if b"LGA" in name:
        return "LGA"
    return "DUT" if b"DUT" in name or re.search(rb"SITE\d", name) else ""


def parse_spd(path: Path) -> Board:
    """Parse decaps and same-net DUT pads. Coordinates and distances are millimetres."""
    path = Path(path).resolve(strict=True)
    notices: Counter[str] = Counter()
    models: dict[str, str] = {}
    candidates = []
    wanted: set[bytes] = set()
    dut_nodes: set[bytes] = set()
    lga_nodes: set[bytes] = set()
    positive_nodes: set[bytes] = set()
    negative_nodes: set[bytes] = set()
    expected_nets: dict[bytes, set[str]] = defaultdict(set)
    port_records: list[tuple[bytes, set[bytes]]] = []
    connects: list[tuple[str, str, str, tuple[bytes, ...]]] = []
    units = {}
    pin_nodes: set[bytes] = set()
    located: dict[bytes, tuple[str, float, float, str, str, float]] = {}
    with path.open("rb") as source:
        signature = _signature(os.fstat(source.fileno()))
        if not signature[2]:
            raise ValueError("빈 SPD 파일입니다.")
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data:
            digest = hashlib.sha256(data).digest()
            # PowerSI can exclude an entire NET independently of .Connect Usage.
            unselected = frozenset(
                _text(net)
                for _, body, _ in _blocks(data, b"NetList", b"EndNetList")
                for net in re.findall(rb"(?im)^[ \t]*([^\s:]+)::Unselected(?=\|\||\s|$)", body)
            )
            for header, body, stop in _blocks(data, b"PartialCkt", b"EndPartialCkt"):
                fields = header[1].split()
                if not fields:
                    raise ValueError("SPD 모델 이름이 없습니다.")
                part = _text(fields[0])
                if part in models:
                    raise ValueError("SPD 모델 이름이 중복되어 있습니다.")
                models[part] = _text(data[header.start() : stop])
            references: set[str] = set()
            for header, body, _ in _blocks(data, b"Connect", b"EndC"):
                fields = header[1].split()
                if len(fields) < 2:
                    raise ValueError("SPD 부품 연결 헤더가 잘못되었습니다.")
                ref, part = map(_text, fields[:2])
                if ref in references:
                    raise ValueError("SPD RefDes가 중복되어 있습니다.")
                references.add(ref)
                pins = [(pin[1], _node_key(pin[2])) for pin in _PIN.finditer(body)]
                is_dut = (
                    part.upper() == "DUT" or re.fullmatch(r"SITE\d+", ref, re.IGNORECASE)
                ) and "LGA" not in part.upper()
                is_cap = _CAP.match(ref) or _CAP.match(part)
                is_lga = not is_dut and ("LGA" in ref.upper() or "LGA" in part.upper())
                kind = "cap" if is_cap else "dut" if is_dut else "lga" if is_lga else "part"
                if kind in ("part", "dut") and re.fullmatch(r"U\d+", ref):
                    units[ref] = (len(connects), {key: _text(pin) for pin, key in pins})
                connects.append((ref, part, kind, tuple(key for _, key in pins)))
                pin_nodes.update(key for _, key in pins)
                if is_dut or is_cap or ref in units:
                    for pin in _PIN.finditer(body):
                        if b"::" in pin[2]:
                            expected_nets[_node_key(pin[2])].add(_text(pin[2].split(b"::", 1)[1]))
                if is_dut:
                    dut_nodes.update(key for _, key in pins)
                elif is_lga:
                    lga_nodes.update(key for _, key in pins)
                if not is_cap:
                    continue
                if len(pins) != 2 or len({pin for pin, _ in pins}) != 2 or pins[0][1] == pins[1][1]:
                    notices["2단자 연결이 아닌 커패시터 제외"] += 1
                    continue
                active, safe, edit = _usage(data[header.start() : header.end()], body, header.start())
                if not safe:
                    notices["알 수 없거나 중복된 Usage 상태: 조정 제외"] += 1
                candidates.append((ref, part, pins[0][1], pins[1][1], active, safe, edit))
                wanted.update(key for _, key in pins)
            for _, body, _ in _blocks(data, b"Port", b"EndPort"):
                terminal = None
                current_positive: set[bytes] | None = None
                for line in body.splitlines():
                    stripped = line.lstrip(b" \t+")
                    if not stripped or stripped.startswith(b"*"):
                        continue
                    if not line.lstrip().startswith(b"+"):
                        current_positive = set()
                        port_records.append((stripped, current_positive))
                        terminal = None
                    if stripped.startswith(b"PositiveTerminal"):
                        terminal = current_positive
                        stripped = stripped[len(b"PositiveTerminal") :]
                    elif stripped.startswith(b"NegativeTerminal"):
                        terminal = negative_nodes
                        stripped = stripped[len(b"NegativeTerminal") :]
                    if terminal is not None:
                        for token in stripped.split():
                            if b".Node" in token or token.startswith(b"Node"):
                                terminal.add(_node_key(token))
                                if b"::" in token:
                                    expected_nets[_node_key(token)].add(_text(token.split(b"::", 1)[1]))
            for header, positives in port_records:
                if _terminal_side(header, positives, dut_nodes, lga_nodes) != "LGA":
                    positive_nodes.update(positives)
                wanted.update(positives)
            wanted.update(dut_nodes | positive_nodes | negative_nodes)
            nodes: dict[bytes, tuple[str, float, float, str]] = {}
            seen_nodes: set[bytes] = set()
            # The producer labels its node region; the fallback supports small hand-made files.
            start = data.find(b"* Node description lines")
            stop = data.find(b"\n* ", start + 1) if start >= 0 else -1
            for match in _NODE.finditer(data, max(start, 0), stop if stop >= 0 else len(data)):
                key = match[1]
                drawn = key in pin_nodes and key not in located
                if key not in wanted and not drawn:
                    continue
                end = data.find(b"\n", match.end())
                if end < 0:
                    end = len(data)
                line = data[match.start() : end]
                xyz = _coordinates(line)
                if drawn and xyz is not None:
                    if continued(data, end):
                        line = logical(data, match.start()) or line
                    located[key] = (_text(match[2] or b""), *xyz, *node_pad(line))
                if key not in wanted:
                    continue
                if key in seen_nodes:
                    raise ValueError("SPD 노드가 중복되어 있습니다.")
                seen_nodes.add(key)
                if xyz is not None and match[2]:
                    net = _text(match[2])
                    if expected_nets[key] and expected_nets[key] != {net}:
                        notices["연결과 물리 노드의 NET이 일치하지 않음"] += 1
                        continue
                    nodes[key] = (net, *xyz)
            # A U designator alone may be any IC. Confirm its port against the actual pins.
            pin_aliases = {}
            for header, positives in port_records:
                name = _text(header.split(None, 1)[0])
                unit = re.fullmatch(r"Port\d+_(U\d+)::(\1_.+)", name)
                if not unit or unit[1] not in units or not positives:
                    continue
                index, pins = units[unit[1]]
                ref, part, _, keys = connects[index]
                fields = {k.lower(): _text(a or b) for k, a, b in _GENERATOR.findall(header)}
                if (
                    fields.get(b"instance") == ref
                    and fields.get(b"model", part) == part
                    and positives <= pins.keys()
                    and all(k in nodes and nodes[k][0] == unit[2] for k in positives)
                    and not positives & lga_nodes
                ):
                    connects[index] = (ref, part, "dut", keys)
                    dut_nodes.update(positives)
                    pin_aliases[name] = tuple(f"{ref}-{pins[k]} {unit[2]}" for k in sorted(positives))
            try:
                parts, layout_notes = read_parts(data, connects, located)
            except Exception as error:  # noqa: BLE001 - the drawing aid must never block the analysis
                parts = ()
                layout_notes = (
                    f"주변 부품 정보를 읽지 못해 표시하지 않습니다 ({type(error).__name__}).",
                )
            if (
                hashlib.sha256(data).digest() != digest
                or _signature(os.fstat(source.fileno())) != signature
                or _signature(path.stat()) != signature
            ):
                raise ValueError("읽는 동안 원본 SPD가 변경되었습니다.")
    grounds = {node[0] for node in nodes.values() if _GROUND.match(node[0])}
    grounds.update(nodes[key][0] for key in negative_nodes if key in nodes)
    pads: dict[str, set[tuple[float, float]]] = defaultdict(set)
    for key in dut_nodes:
        if key in nodes:
            net, x, y, _ = nodes[key]
            if net not in grounds:
                pads[net].add((x, y))
    dut_nets = set(pads)
    for key in positive_nodes:
        if key in nodes:
            net, x, y, _ = nodes[key]
            if net not in grounds and net not in dut_nets:
                pads[net].add((x, y))
    pad_arrays = {net: np.asarray(tuple(points), dtype=float) for net, points in pads.items()}
    caps = []
    edits = {}
    for ref, part, a, b, active, safe, edit in candidates:
        if a not in nodes or b not in nodes:
            notices["좌표·단위·NET을 확인할 수 없는 커패시터 제외"] += 1
            continue
        first, second = nodes[a], nodes[b]
        if (first[0] in grounds) == (second[0] in grounds):
            notices["전원–GND 2단자 연결이 아닌 커패시터 제외"] += 1
            continue
        power, ground = (second, first) if first[0] in grounds else (first, second)
        net, x, y, layer = power
        points = pad_arrays.get(net)
        distance = (
            None if points is None else float(np.sqrt(np.min(np.sum((points - (x, y)) ** 2, axis=1))))
        )
        caps.append(Cap(ref, part, net, layer, x, y, ground[1], ground[2], distance, active, safe))
        if safe and edit is not None:
            edits[ref] = edit
    if not caps:
        notices["조정 가능한 전원–GND 커패시터를 찾지 못함"] += 1
    if any(cap.distance is None for cap in caps):
        notices["같은 NET의 DUT 패드가 없어 거리를 계산하지 못한 커패시터"] = sum(
            cap.distance is None for cap in caps
        )
    terminals = []
    seen_ports = set()
    for header, positives in port_records:
        name = _text(header.split(None, 1)[0])
        if name in seen_ports:
            raise ValueError("SPD 포트 이름이 중복되어 있습니다.")
        seen_ports.add(name)
        nets = {nodes[key][0] for key in positives if key in nodes}
        if positives and positives <= nodes.keys() and len(nets) == 1:
            side = _terminal_side(header, positives, dut_nodes, lga_nodes)
            terminals.append(Terminal(name, next(iter(nets)), side, pin_aliases.get(name, ())))
        else:
            notices["양극 노드의 단일 NET을 확인할 수 없는 포트 제외"] += 1
    warnings = tuple(f"{message}: {count}개" for message, count in notices.items())
    return Board(
        path,
        tuple(caps),
        {net: tuple(sorted(points)) for net, points in pads.items()},
        models,
        warnings,
        frozenset(grounds),
        signature,
        digest,
        edits,
        tuple(terminals),
        parts,
        layout_notes,
        unselected,
    )


def export_spd(board: Board, disabled: set[str], destination: Path) -> None:
    """Create a new SPD, changing only Usage of the selected, active decaps."""
    destination = Path(destination).absolute()
    if destination.resolve() == board.path or destination.exists() or destination.is_symlink():
        raise ValueError("원본 또는 이미 존재하는 경로에는 저장할 수 없습니다.")
    if len(disabled) != len(set(disabled)):
        raise ValueError("선택한 RefDes가 중복되어 있습니다.")
    caps = {cap.ref: cap for cap in board.caps}
    for ref in disabled:
        if (
            ref not in caps
            or not caps[ref].active
            or not caps[ref].adjustable
            or ref not in board._edits
        ):
            raise ValueError("선택한 부품에 안전하게 비활성화할 수 없는 상태가 있습니다.")
    changes = sorted((board._edits[ref] for ref in disabled), key=lambda edit: edit.start)
    created = False
    try:
        with board.path.open("rb") as source:
            if _signature(os.fstat(source.fileno())) != board._signature:
                raise ValueError("불러온 뒤 원본 SPD가 변경되었습니다.")
            with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data:
                if hashlib.sha256(data).digest() != board._digest:
                    raise ValueError("불러온 뒤 원본 SPD가 변경되었습니다.")
                for edit in changes:
                    if data[edit.start : edit.end] != edit.before:
                        raise ValueError("원본 SPD의 변경 위치가 일치하지 않습니다.")
                expected = hashlib.sha256()
                with destination.open("xb") as target:
                    created = True
                    position = 0
                    for edit in changes + [_Edit(len(data), len(data), b"", b"")]:
                        while position < edit.start:
                            chunk = data[position : min(position + _CHUNK, edit.start)]
                            target.write(chunk)
                            expected.update(chunk)
                            position += len(chunk)
                        target.write(edit.after)
                        expected.update(edit.after)
                        position = edit.end
                    target.flush()
                    os.fsync(target.fileno())
                if (
                    hashlib.sha256(data).digest() != board._digest
                    or _signature(os.fstat(source.fileno())) != board._signature
                    or _signature(board.path.stat()) != board._signature
                ):
                    raise ValueError("저장 중 원본 SPD가 변경되었습니다.")
        with destination.open("rb") as written:
            actual = hashlib.file_digest(written, "sha256").digest()
        if actual != expected.digest():
            raise ValueError("저장한 SPD의 바이트 검증에 실패했습니다.")
    except BaseException:
        if created:
            destination.unlink(missing_ok=True)
        raise
