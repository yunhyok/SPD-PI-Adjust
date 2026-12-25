"""Bounded, read-only extraction of SPD signal-layer artwork (millimetres)."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np

MAX_SHAPES = 40_000
MAX_POINTS = 1_000_000
MAX_POLYGON_POINTS = 100_000
MAX_NODES = 200_000
MAX_LINE_BYTES = 256 * 1024
MAX_FILE_BYTES = 768 * 1024 * 1024
MAX_LINES = 5_000_000

_LENGTH = re.compile(rb"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(mm|cm|mil|in|um|u|m)?$")
_FIELDS = re.compile(rb"(\w+)\s*=\s*(\S+)")
_UNITS = {b"mm": 1.0, b"cm": 10.0, b"mil": 0.0254, b"in": 25.4, b"um": 0.001, b"u": 0.001, b"m": 1000.0}
_SHAPE_TAGS = {b"DoglegHole_A", b"SmallHole_A", b"ViaHole_A", b"PadShape", b"Sub-element"}


@dataclass(frozen=True, slots=True)
class Shape:
    net: str
    layer: str
    points: np.ndarray
    kind: str
    width: float = 0.0
    negative: bool = False


@dataclass(frozen=True, slots=True)
class Artwork:
    shapes: tuple[Shape, ...] = ()
    warnings: tuple[str, ...] = ()


def _length(token: bytes) -> float:
    match = _LENGTH.fullmatch(token)
    if match is None or match[2] not in _UNITS:
        raise ValueError("Missing or unsupported length unit")
    value = float(match[1]) * _UNITS[match[2]]
    if not math.isfinite(value):
        raise ValueError("Non-finite coordinate")
    return value


def _layer(token: bytes) -> str:
    return token.removeprefix(b"Signal$").removesuffix(b"pkgshape").decode("utf-8", "replace")


def read_artwork(path: Path, nets: set[str]) -> Artwork:
    """Read selected nets only; return warnings for incomplete reference geometry.

    Polygon vertices are retained exactly. Circle ``width`` is the diameter;
    traces contain two endpoints and their physical width. Pads/vias are omitted.
    Resource limits stop extraction rather than silently simplifying geometry.
    File access errors propagate to the caller.
    """
    if not nets:
        return Artwork()
    selected = {net.encode("utf-8"): net for net in nets}
    shapes: list[Shape] = []
    nodes: dict[bytes, tuple[float, float, str]] = {}
    defaults: dict[str, float] = {}
    counts: Counter[str] = Counter()
    current_layer: str | None = None
    pending: tuple[str, str, str, bool, list[float]] | None = None
    point_count = 0
    stopped = False

    def append(
        net: str, layer: str, kind: str, negative: bool, values: list[float], width: float = 0.0
    ) -> None:
        nonlocal point_count, stopped
        if not math.isfinite(width):
            counts["invalid"] += 1
            return
        size = len(values) // 2
        if len(shapes) >= MAX_SHAPES or point_count + size > MAX_POINTS:
            counts["output_limit"] += 1
            stopped = True
            return
        points = np.asarray(values, dtype=np.float64).reshape(-1, 2)
        points.flags.writeable = False
        shapes.append(Shape(net, layer, points, kind, width, negative))
        point_count += size

    def finish() -> None:
        nonlocal pending
        if pending is None:
            return
        net, layer, kind, negative, values = pending
        pending = None
        if kind == "polygon" and len(values) >= 6 and len(values) % 2 == 0:
            append(net, layer, kind, negative, values)
        elif kind == "circle" and len(values) == 3 and values[2] > 0:
            # SPD stores a circle's radius; the renderer contract uses diameter.
            append(net, layer, kind, negative, values[:2], 2 * values[2])
        else:
            counts["invalid"] += 1

    def coordinates(payload: bytes) -> None:
        nonlocal pending
        if pending is None:
            return
        values = pending[4]
        tokens = payload.split()
        # Older SPD files prefix geometry with hole/pad classification tags.
        first = 0
        while first < len(tokens) and not _LENGTH.fullmatch(tokens[first]):
            if values or tokens[first] not in _SHAPE_TAGS:
                counts["invalid"] += 1
                pending = None
                return
            first += 1
        tokens = tokens[first:]
        if len(values) + len(tokens) > MAX_POLYGON_POINTS * 2:
            counts["polygon_limit"] += 1
            pending = None
            return
        try:
            values.extend(_length(token) for token in tokens)
        except ValueError:
            counts["invalid"] += 1
            pending = None

    total_bytes = 0
    with Path(path).open("rb") as stream:
        for _ in range(MAX_LINES):
            raw = stream.readline(MAX_LINE_BYTES + 1)
            if not raw:
                break
            total_bytes += len(raw)
            if total_bytes > MAX_FILE_BYTES:
                counts["input_limit"] += 1
                pending = None
                break
            if len(raw) > MAX_LINE_BYTES:
                pending = None
                counts["long_line"] += 1
                while raw and not raw.endswith(b"\n") and total_bytes <= MAX_FILE_BYTES:
                    raw = stream.readline(MAX_LINE_BYTES + 1)
                    total_bytes += len(raw)
                if total_bytes > MAX_FILE_BYTES:
                    counts["input_limit"] += 1
                    break
                continue
            line = raw.strip()
            if line.startswith(b"+"):
                coordinates(line[1:])
                continue
            if not line or line.startswith(b"*"):
                continue
            finish()
            if stopped:
                break
            if line.startswith(b".Shape "):
                token = line.split()[1]
                current_layer = _layer(token) if token.startswith(b"Signal$") else None
            elif line.startswith(b".EndShape"):
                current_layer = None
            elif current_layer is not None:
                parts = line.split(None, 1)
                head, payload = parts[0], parts[1] if len(parts) == 2 else b""
                name, sep, net = head.rpartition(b"::")
                if not sep or not net or net[-1:] not in (b"+", b"-"):
                    continue
                net_name = selected.get(net[:-1])
                if net_name is None:
                    continue
                kind = (
                    "polygon"
                    if name.startswith(b"Polygon")
                    else "circle"
                    if name.startswith(b"Circle")
                    else ""
                )
                if not kind:
                    counts["unsupported"] += 1
                    continue
                pending = (net_name, current_layer, kind, net.endswith(b"-"), [])
                coordinates(payload)
            elif line.startswith(b"Signal$"):
                fields = dict(_FIELDS.findall(line))
                if b"Width" in fields:
                    try:
                        defaults[_layer(line.split()[0])] = _length(fields[b"Width"])
                    except ValueError:
                        pass
            elif line.startswith((b"Node", b"Trace")):
                head = line.split(None, 1)[0]
                net = head.rpartition(b"::")[2]
                net_name = selected.get(net)
                if net_name is None:
                    continue
                fields = dict(_FIELDS.findall(line))
                try:
                    if line.startswith(b"Node"):
                        if len(nodes) >= MAX_NODES:
                            counts["node_limit"] += 1
                            continue
                        layer_token = fields[b"Layer"]
                        if not layer_token.startswith(b"Signal$"):
                            continue
                        nodes[head] = (_length(fields[b"X"]), _length(fields[b"Y"]), _layer(layer_token))
                    else:
                        start = nodes[fields[b"StartingNode"]]
                        end = nodes[fields[b"EndingNode"]]
                        if start[2] != end[2] or any(
                            key in fields for key in (b"Radius", b"Arc", b"Curve")
                        ):
                            counts["unsupported"] += 1
                            continue
                        width = _length(fields[b"Width"]) if b"Width" in fields else defaults[start[2]]
                        if width <= 0:
                            raise ValueError("Invalid trace width")
                        append(net_name, start[2], "trace", False, [*start[:2], *end[:2]], width)
                        if stopped:
                            break
                except (KeyError, ValueError):
                    counts["trace" if line.startswith(b"Trace") else "invalid"] += 1
        else:
            counts["input_limit"] += 1
            pending = None
        if current_layer is not None and not stopped:
            # shortcut: incomplete shape blocks are not reconstructed; re-export a complete SPD.
            counts["incomplete"] += 1
        elif not stopped:
            finish()

    warnings = ["패드·비아 형상은 포함하지 않은 2D 참고 도면입니다."]
    messages = {
        "output_limit": "표시 도형·좌표 수 상한에 도달하여 이후 형상을 생략했습니다.",
        "input_limit": "SPD 입력 크기·행 수 상한에 도달하여 이후 형상을 생략했습니다.",
        "polygon_limit": "좌표 수 상한을 넘는 폴리곤을 생략했습니다.",
        "node_limit": "노드 수 상한 이후의 노드와 연결 배선을 생략했습니다.",
        "long_line": "지나치게 긴 SPD 행과 해당 형상을 생략했습니다.",
        "invalid": "좌표·단위가 잘못되었거나 지원되지 않는 형상을 생략했습니다.",
        "unsupported": "지원하지 않는 도형·곡선 또는 서로 다른 층의 배선을 생략했습니다.",
        "trace": "노드·배선 폭을 확인할 수 없는 배선을 생략했습니다.",
        "incomplete": "완료되지 않은 Shape 블록의 마지막 형상을 생략했습니다.",
    }
    warnings.extend(message for key, message in messages.items() if counts[key])
    if not shapes:
        warnings.append("선택한 전원망의 신호층 구리 형상을 찾지 못했습니다.")
    return Artwork(tuple(shapes), tuple(warnings))
