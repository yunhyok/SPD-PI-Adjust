"""Two-terminal passive models embedded in Sigrity .PartialCkt records."""

import math
import re
from dataclasses import dataclass

import numpy as np
from threadpoolctl import threadpool_limits

_NUMBER = r"(?:\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?"
_SCALE = {"": 1, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}
_NOMINAL = re.compile(rf"(?<![\w.])({_NUMBER})\s*\[?\s*([munpfµμ]?)F\b", re.IGNORECASE)


def number(value: str, kind: str) -> float:
    # SPICE 'M' means milli. 'MEG' means mega.
    m = re.fullmatch(rf"\+?({_NUMBER})(meg|[gkmunpfµμ]?)(ohms?|[fh])?", value, re.IGNORECASE)
    if not m or (m[3] and not m[3].upper().startswith({"R": "O", "L": "H", "C": "F"}[kind])):
        raise ValueError(f"지원하지 않는 {kind} 값 {value}")
    scale = m[2].casefold().replace("μ", "u")
    x = float(m[1]) * _SCALE[scale]
    if not math.isfinite(x) or x <= 0:
        raise ValueError("RLC 소자 값은 양수여야 합니다.")
    return x


def format_cap(c: float | None) -> str:
    if c is None:
        return "미확인"
    for size, label in ((1e-3, "mF"), (1e-6, "µF"), (1e-9, "nF"), (1e-12, "pF")):
        if c >= size * 0.999999 or size == 1e-12:
            return f"{c / size:.5g} {label}"


@dataclass(frozen=True)
class Model:
    nominal: float
    elements: tuple[tuple[str, int, int, float], ...]
    nodes: int

    def impedance(self, hz: np.ndarray) -> np.ndarray:
        """Inject 1 A at terminal 1. Terminal 2 is the reference node."""
        hz = np.asarray(hz, float)
        if hz.ndim != 1 or not np.all(np.isfinite(hz) & (hz > 0)):
            raise ValueError("모델 주파수는 양수여야 합니다.")
        result = np.empty(len(hz), complex)
        with threadpool_limits(limits=1, user_api="blas"), np.errstate(all="raise"):
            for i in range(0, len(hz), 256):
                jw = 2j * np.pi * hz[i : i + 256]
                y = np.zeros((len(jw), self.nodes, self.nodes), complex)
                for kind, a, b, x in self.elements:
                    g = 1 / x if kind == "R" else (jw * x if kind == "C" else 1 / (jw * x))
                    if a >= 0:
                        y[:, a, a] += g
                    if b >= 0:
                        y[:, b, b] += g
                    if a >= 0 and b >= 0:
                        y[:, a, b] -= g
                        y[:, b, a] -= g
                current = np.zeros((len(jw), self.nodes, 1), complex)
                current[:, 0] = 1
                result[i : i + len(jw)] = np.linalg.solve(y, current)[:, 0, 0]
        if not np.all(np.isfinite(result)) or np.any(result.real < -1e-8):
            raise ValueError("모델의 임피던스 계산 실패")
        return result


def parse_model(text: str) -> Model:
    header = re.search(r"(?im)^[ \t]*\.PartialCkt\s+\S+[ \t]+ExtNode[ \t]*=[ \t]*(.*)$", text)
    pins = header[1].lower().split() if header else []
    if len(pins) != 2 or pins[0] == pins[1]:
        raise ValueError("두 단자 ExtNode 필요")
    indices = {pins[0]: 0, pins[1]: -1}
    elements = []
    nominal = None
    names = set()
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("*"):
            if re.search(r"description|property|nominal\s+capacitance|^\*\s*C\s*=", line, re.IGNORECASE):
                m = _NOMINAL.search(line)
                if m:
                    nominal = float(m[1]) * _SCALE[m[2].casefold().replace("μ", "u")]
            continue
        if not line or line.lower().startswith((".partialckt ", ".partialckt\t", ".endpartialckt")):
            continue
        fields = re.split(r"[$;]", line)[0].split()
        kind = line[0].upper()
        if kind not in "RLC" or len(fields) != 4:
            raise ValueError(f"지원하지 않는 모델 구문 {line[:35]}")
        name, a, b, value = fields
        if name.lower() in names or a.lower() == b.lower():
            raise ValueError("중복 소자 또는 단락")
        names.add(name.lower())
        for pin in [a.lower(), b.lower()]:
            if pin not in indices:
                indices[pin] = len(indices) - 1
        elements.append((kind, indices[a.lower()], indices[b.lower()], number(value, kind)))
        if len(indices) > 129 or len(elements) > 1024:
            raise ValueError("모델 크기 한도 초과")
    caps = [x for kind, _, _, x in elements if kind == "C"]
    if not caps:
        raise ValueError("커패시터 소자 없음")
    if nominal is None and len(caps) == 1:
        nominal = caps[0]
    if nominal is None or not math.isfinite(nominal) or nominal <= 0:
        raise ValueError("공칭 용량 주석 없음")
    return Model(nominal, tuple(elements), len(indices) - 1)
