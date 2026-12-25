"""Parts, pads and bodies around the decaps, for the layout view only (millimetres).

Nothing here feeds the analysis or the exported SPD.  A record that cannot be
read is counted and left out instead of stopping the load.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import NamedTuple

MAX_PADS = 400_000
MAX_RECORD_BYTES = 256 * 1024
MAX_VERTICES = 4096

_NUMBER = rb"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_LENGTH = re.compile(rb"(" + _NUMBER + rb")([a-zA-Z]*)")
_UNITS = {
    b"mm": 1.0,
    b"cm": 10.0,
    b"m": 1000.0,
    b"um": 0.001,
    b"u": 0.001,
    b"nm": 0.000001,
    b"mil": 0.0254,
    b"in": 25.4,
    b"inch": 25.4,
}
_FIELD = re.compile(rb"(\w+)[ \t]*=[ \t]*(\"[^\"]*\"|\S+)")
_PADSTACK = re.compile(rb"\bPadStack[ \t]*=[ \t]*(\S+)", re.IGNORECASE)
_ROTATION = re.compile(rb"\bAbsoluteRotation[ \t]*=[ \t]*(" + _NUMBER + rb")", re.IGNORECASE)
_OUTLINE = re.compile(rb"\bOutline[ \t]*=[ \t]*(.*)")
_NEXT_FIELD = re.compile(rb"[ \t]+\w+[ \t]*=")
_OFFSET = re.compile(rb"\boffset[xy][ \t]*=", re.IGNORECASE)
_AIR = {b"topair": "Top", b"bottomair": "Bottom"}


class Pad(NamedTuple):  # a tuple: boards carry hundreds of thousands of these
    x: float  # the pin, which is where the net connects; the land may sit off it
    y: float
    side: str  # "Top", "Bottom", or "" when the layer is not a known surface
    net: str
    points: tuple[tuple[float, float], ...] = ()  # board coordinates; empty for circles and bare pins
    diameter: float = 0.0  # circles only; 0 with no points means the pad shape is unknown
    dx: float = 0.0  # from the pin to the centre of the land
    dy: float = 0.0


@dataclass(frozen=True, slots=True)
class Part:
    ref: str
    model: str
    kind: str  # "cap", "dut", "lga" or "part"
    side: str
    outline: tuple[tuple[float, float], ...]  # body in board coordinates; empty when not placed
    pads: tuple[Pad, ...]


def _text(value: bytes) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return value.decode("cp949", errors="surrogateescape")


def surface(layer: str) -> str:
    """Board face of a layer that is named like one, as the producer writes TOP and BOTTOM."""
    return {"TOP": "Top", "BOTTOM": "Bottom"}.get(layer.upper().rsplit("$", 1)[-1], "")


def _length(token: bytes) -> float:
    match = _LENGTH.fullmatch(token)
    if match is None:
        raise ValueError("Not a length")
    value = float(match[1])
    unit = match[2].lower()
    # A bare zero is the same in every unit; any other bare number would be a guess.
    if unit not in _UNITS and (unit or value):
        raise ValueError("Missing or unsupported length unit")
    value *= _UNITS.get(unit, 1.0)
    if not math.isfinite(value):
        raise ValueError("Non-finite length")
    return value


def _starts(data, tag: bytes):
    """Offsets of the lines that begin with ``tag``. Plain searches stay fast on large layouts."""
    if data[: len(tag)] == tag:
        yield 0
    needle = b"\n" + tag
    at = data.find(needle)
    while at >= 0:
        yield at + 1
        at = data.find(needle, at + len(needle))


def continued(data, end: int) -> bool:
    """Whether the line after the one ending at ``end`` continues it with a leading ``+``."""
    return data[end + 1 : end + 65].lstrip(b" \t").startswith(b"+")


def logical(data, start: int) -> bytes | None:
    """One line joined with its ``+`` continuation lines; ``None`` when it is too long to trust."""
    pieces: list[bytes] = []
    size = 0
    while True:
        end = data.find(b"\n", start)
        if end < 0:
            end = len(data)
        size += end - start
        if size > MAX_RECORD_BYTES:
            return None
        line = data[start:end].strip()
        pieces.append(line[1:] if pieces else line)
        if not continued(data, end):
            return b" ".join(pieces)
        start = end + 1


def node_pad(record: bytes) -> tuple[str, float]:
    """Padstack name and rotation in degrees written on a node line."""
    stack = _PADSTACK.search(record)
    turn = _ROTATION.search(record)
    rotation = float(turn[1]) if turn else 0.0
    return (_text(stack[1]) if stack else ""), (rotation if math.isfinite(rotation) else 0.0)


def _fields(record: bytes) -> dict[bytes, bytes]:
    return {key.lower(): value.strip(b'"') for key, value in _FIELD.findall(record)}


def _placements(data, counts):
    """``.Component`` lines: where each part sits and which layers face which air."""
    placed: dict[str, tuple[float | None, float | None, float, str]] = {}
    layers: dict[str, str] = {}
    for start in _starts(data, b".Component"):
        record = logical(data, start)
        if record is None:
            counts["unread"] += 1
            continue
        tokens = record.split()
        if tokens[0] != b".Component" or len(tokens) < 4:
            continue
        fields = _fields(record)
        layer = _text(fields.get(b"startlayer", b""))
        air = _AIR.get(fields.get(b"attachlayer", b"").lower(), "")
        side = air or surface(layer)
        if layer and air:
            # Two parts that disagree about one layer leave that layer undecided.
            layers[layer] = air if layers.get(layer, air) == air else ""
        ref = _text(tokens[1])
        if ref in placed:
            counts["unread"] += 1
            continue
        try:
            rotation = float(fields.get(b"rotation", b"0"))
            if not math.isfinite(rotation):
                raise ValueError("Non-finite rotation")
            if tokens[2:4] == [b'""', b'""']:
                placed[ref] = (None, None, rotation, side)
            else:
                placed[ref] = (_length(tokens[2]), _length(tokens[3]), rotation, side)
        except ValueError:
            counts["unread"] += 1
    return placed, layers


def _bodies(data, counts):
    """``.Part`` outlines by model name, in the part's own coordinates."""
    bodies: dict[str, tuple[tuple[float, float], ...]] = {}
    for start in _starts(data, b".Part"):
        record = logical(data, start)
        if record is None:
            counts["unread"] += 1
            continue
        tokens = record.split()
        outline = _OUTLINE.search(record)
        if tokens[0] != b".Part" or len(tokens) < 2 or outline is None:
            continue
        try:
            values = [_length(token) for token in _NEXT_FIELD.split(outline[1], maxsplit=1)[0].split()]
        except ValueError:
            counts["unread"] += 1
            continue
        if len(values) == 2 and min(values) > 0:
            w, h = values[0] / 2, values[1] / 2
            bodies[_text(tokens[1])] = ((-w, -h), (w, -h), (w, h), (-w, h))
        elif 6 <= len(values) <= 2 * MAX_VERTICES and len(values) % 2 == 0:
            bodies[_text(tokens[1])] = tuple(zip(values[::2], values[1::2]))
        else:
            counts["unread"] += 1
    return bodies


def _shape(record: bytes):
    """``(diameter, vertices, offset x, offset y)`` of one ``Regular`` pad, or ``None``."""
    tokens = _OFFSET.split(record, maxsplit=1)[0].split()
    if len(tokens) < 3:
        return None
    fields = _fields(record)
    try:
        sizes = [_length(token) for token in tokens[2:]]
        ox = _length(fields.get(b"offsetx", b"0"))
        oy = _length(fields.get(b"offsety", b"0"))
    except ValueError:
        return None
    kind = tokens[1]
    if kind == b"Circle" and len(sizes) == 1 and sizes[0] > 0:
        # The SPD stores a circle's radius.
        return 2 * sizes[0], (), ox, oy
    if kind in (b"Square", b"Box") and len(sizes) == (1 if kind == b"Square" else 2) and min(sizes) > 0:
        w, h = sizes[0] / 2, sizes[-1] / 2
        return 0.0, ((-w, -h), (w, -h), (w, h), (-w, h)), ox, oy
    if kind == b"Polygon" and 6 <= len(sizes) <= 2 * MAX_VERTICES and len(sizes) % 2 == 0:
        return 0.0, tuple(zip(sizes[::2], sizes[1::2])), ox, oy
    return None


def _padstacks(data, counts):
    """Regular pad shape of each padstack by layer; anti-pads and thermals are not copper pads."""
    stacks: dict[str, dict[str, tuple]] = {}
    for start in _starts(data, b".PadStackDef"):
        end = data.find(b"\n.EndPadStackDef", start)
        if end < 0 or end - start > 8 * MAX_RECORD_BYTES:
            counts["unread"] += 1
            continue
        lines = data[start:end].splitlines()
        head = lines[0].split()
        if head[0] != b".PadStackDef" or len(head) < 2:
            continue
        shapes = stacks.setdefault(_text(head[1]), {})
        layer = ""
        regular: list[bytes] = []
        collecting = False
        for raw in [*lines[1:], b".EndPadDef"]:
            line = raw.strip()
            if line.startswith(b"+"):
                if collecting:
                    regular.append(line[1:])
                continue
            collecting = line.startswith(b"Regular")
            if collecting:
                regular = [line]
            elif line.startswith((b".PadDef", b".EndPadDef")):
                if regular and layer:
                    shape = _shape(b" ".join(regular))
                    if shape is None:
                        counts["shape"] += 1
                    else:
                        shapes[layer] = shape
                regular = []
                names = line.split()
                layer = _text(names[1]) if line.startswith(b".PadDef") and len(names) > 1 else ""
    return stacks


def _turned(points, x, y, degrees):
    if not degrees:
        return tuple((x + dx, y + dy) for dx, dy in points)
    angle = math.radians(degrees)
    c, s = math.cos(angle), math.sin(angle)
    return tuple((x + dx * c - dy * s, y + dx * s + dy * c) for dx, dy in points)


def read_parts(data, connects, nodes) -> tuple[tuple[Part, ...], tuple[str, ...]]:
    """Build every connected part from the scanned pins.

    ``connects`` holds ``(ref, model, kind, node keys)`` per ``.Connect`` block and
    ``nodes`` maps a node key to ``(net, x, y, layer, padstack, rotation)``.
    """
    counts: Counter[str] = Counter()
    placed, layers = _placements(data, counts)
    bodies = _bodies(data, counts)
    stacks = _padstacks(data, counts)

    def face(layer: str) -> str:
        return layers.get(layer) or surface(layer)

    lands: dict[tuple[str, str], list] = {}

    def land(stack: str, layer: str) -> list:
        """Faces and shapes one pin of this padstack shows; a single shapeless entry when unknown."""
        side = face(layer)
        shapes = stacks.get(stack, {})
        if side:
            # A through pin shows on each face its padstack defines.
            chosen = [(face(name), shape) for name, shape in shapes.items() if face(name)]
            if all(other != side for other, _ in chosen) and "DefaultLibLayer" in shapes:
                chosen.append((side, shapes["DefaultLibLayer"]))
        else:
            shape = shapes.get(layer) or shapes.get("DefaultLibLayer")
            chosen = [("", shape)] if shape else []
        return chosen or [(side, None)]

    parts = []
    total = 0
    for ref, model, kind, keys in connects:
        pads = []
        for key in dict.fromkeys(keys):
            node = nodes.get(key)
            if node is None:
                counts["unplaced"] += 1
                continue
            net, x, y, layer, stack, rotation = node
            chosen = lands.get((stack, layer))
            if chosen is None:
                chosen = lands[stack, layer] = land(stack, layer)
            for side, shape in chosen:
                if total >= MAX_PADS:
                    counts["limit"] += 1
                elif shape is None:
                    counts["bare"] += 1
                    total += 1
                    pads.append(Pad(x, y, side, net))
                else:
                    total += 1
                    diameter, points, ox, oy = shape
                    if ox or oy:
                        ((cx, cy),) = _turned(((ox, oy),), x, y, rotation)
                    else:
                        cx, cy = x, y
                    turned = _turned(points, cx, cy, rotation) if points else ()
                    pads.append(Pad(x, y, side, net, turned, diameter, cx - x, cy - y))
        x, y, rotation, side = placed.get(ref, (None, None, 0.0, ""))
        if not side and pads:
            faces = Counter(pad.side for pad in pads if pad.side)
            side = faces.most_common(1)[0][0] if faces else ""
        outline = ()
        if x is not None and model in bodies:
            outline = _turned(bodies[model], x, y, rotation)
        if pads or outline:
            parts.append(Part(ref, model, kind, side, outline, tuple(pads)))
    messages = {
        "bare": "패드 형상 정의가 없어 점으로 표시한 핀",
        "unplaced": "좌표를 확인할 수 없어 표시하지 않은 핀",
        "shape": "지원하지 않는 형상이어서 그리지 않은 패드 정의",
        "unread": "읽을 수 없어 건너뛴 부품 배치·외형·패드스택 기록",
        "limit": "표시 상한을 넘어 생략한 패드",
    }
    notes = [f"{text}: {counts[key]:,}개" for key, text in messages.items() if counts[key]]
    return tuple(parts), tuple(notes)
