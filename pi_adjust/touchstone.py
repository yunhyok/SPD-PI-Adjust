"""Touchstone S parameters → open-circuit driving-point impedances."""

from __future__ import annotations

import mmap
import os
import re
import warnings
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath

import numpy as np
from threadpoolctl import threadpool_limits

from .compute import Engine, Inverter

BLOCK_BYTES = 12 * 1024**2


@dataclass(frozen=True)
class Port:
    index: int
    name: str
    net: str = ""
    site: str = ""
    channel: str = ""
    dut: bool = True
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Network:
    path: Path
    ports: tuple[Port, ...]
    hz: np.ndarray
    z: np.ndarray
    warnings: tuple[str, ...] = ()
    source_spd: str | None = None
    processing: str = ""


class TouchstoneError(ValueError):
    """Invalid or unsupported input, suitable for display in the UI."""


def _numeric_block(path, start, stop):
    with path.open("rb") as stream:
        stream.seek(start)
        data = stream.read(stop - start)
    if len(data) != stop - start or b"\0" in data:
        raise TouchstoneError("Touchstone 데이터 길이 또는 문자 확인 필요")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            values = np.fromstring(data.replace(b"D", b"E").replace(b"d", b"e"), sep=" ")
    except (ValueError, Warning) as exc:
        raise TouchstoneError(f"Touchstone 바이트 {start}~{stop} 숫자 형식 확인 필요") from exc
    if not np.isfinite(values).all():
        raise TouchstoneError("NaN 또는 무한대 값이 있습니다.")
    return os.getpid(), values


def _plain_ranges(path, header_lines):
    # Only split plain numeric tails. Inline comments and v2 sections use the full reader.
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        for _ in range(header_lines):
            data.readline()
        start = data.tell()
        if any(data.find(token, start) >= 0 for token in (b"!", b"[", b"#", b"\0")):
            return []
        ranges = []
        while start < len(data):
            end = data.find(b"\n", start + BLOCK_BYTES)
            stop = end + 1 if end >= 0 else len(data)
            ranges.append((start, stop))
            start = stop
        return ranges


def _port(index: int, name: str) -> Port:
    net = ""
    if "::" in name:
        net = name.rsplit("::", 1)[1].strip()
    else:
        candidate = name.split()[-1] if name.split() else ""
        if re.search(r"^U\d+_.|/\d+$|[_:. -](?:SITE|S)[_-]?\d+$|\[\d+\]$", candidate, re.IGNORECASE) or (
            len(name.split()) > 1 and re.match(r"(?:SITE[_-]?\d+|DUT|LGA)", name, re.IGNORECASE)
        ):
            net = candidate
    suffix = re.search(r"(?:/(\d+)|[_:. -](?:SITE|S)[_-]?(\d+)|\[(\d+)\])$", net, re.IGNORECASE)
    site_match = re.search(r"(?:^|[_\W])SITE[_-]?(\d+)", name, re.IGNORECASE)
    site = next((v for v in suffix.groups() if v is not None), "") if suffix else ""
    if not site and site_match:
        site = site_match[1]
    channel = net[: suffix.start()] if suffix else net
    if not suffix and (unit := re.fullmatch(r"U(\d+)_(.+)", net, re.IGNORECASE)):
        site, channel = unit.groups()
    return Port(index, name, net, site, channel, "LGA" not in name.upper())


def _merge_generated(names, generated, n, notices):
    # PowerSI keeps physical IDs when only a subset is solved. Port[i] indexes the matrix.
    if any(i >= n for i, _ in generated):
        by_alias = {}
        for _, name in generated:
            match = re.fullmatch(r"Port\d+_(U(\d+)|LGA)::U(\d+)_(\S+)", name)
            if match and match[2] in (None, match[3]):
                by_alias[f"{match[1][0]}{match[3]}-{match[4]}"] = name
        matched = [
            (i, by_alias[label]) for i, labels in names.items() for label in labels if label in by_alias
        ]
        if (
            len({i for i, _ in generated}) != n
            or len(generated) != n
            or len(matched) != n
            or {i for i, _ in matched} != set(range(n))
            or len({name for _, name in matched}) != n
        ):
            notices.append(
                "범위 밖 물리 포트 번호와 행렬 별칭을 대조할 수 없어 물리 포트 주석을 제외했습니다."
            )
            return
        generated = matched
    for index, name in reversed(generated):
        labels = names.setdefault(index, [])
        if name not in labels:
            labels.insert(0, name)


def read_network(path: Path, engine: Engine | None = None) -> Network:
    """Read RI/MA/DB S data; Zii assumes every other port is open.

    Numeric data and matrix inversions are bounded batches, including for large
    multiport files. Full coupling is retained; Sii alone is insufficient.
    """
    path = Path(path)
    extension = re.search(r"\.s(\d+)p$", path.name, re.IGNORECASE)
    n = int(extension[1]) if extension else 0
    unit, representation, resistance = "GHZ", "MA", 50.0
    matrix, order = "FULL", "21_12"
    references: list[float] | None = None
    declared_count = None
    names: dict[int, list[str]] = {}
    generated_ports = []
    source_spd = None
    notices: list[str] = []
    numeric_lines: list[str] = []
    numeric_size = 0
    chunks = []
    remainder = np.empty(0, dtype=np.float64)
    frequencies, impedances = [], []
    data_started = False
    state = "network"
    v2 = False
    network_section = False
    line_number = 0
    pids = set()

    def error(message: str) -> TouchstoneError:
        return TouchstoneError(f"Touchstone {line_number}행: {message}")

    def numbers(text: str) -> np.ndarray:
        try:
            # fromstring otherwise accepts a valid prefix and ignores bad tokens.
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                values = np.fromstring(text.replace("D", "E").replace("d", "e"), sep=" ")
        except (ValueError, Warning) as exc:
            raise error("숫자 형식이 올바르지 않습니다.") from exc
        if not np.isfinite(values).all():
            raise error("NaN 또는 무한대 값이 있습니다.")
        return values

    def flush() -> None:
        nonlocal numeric_size
        if not numeric_lines:
            return
        values = numbers(" ".join(numeric_lines))
        numeric_lines.clear()
        numeric_size = 0
        consume(values)

    def consume(values=None) -> None:
        nonlocal remainder, data_started
        if n < 1:
            raise error("포트 수를 확인할 수 없습니다. .sNp 확장자 또는 [Number of Ports]가 필요합니다.")
        data_started = True
        # A 256-port text block may contain only four frequencies. Fill a GPU batch.
        if values is not None and 128 <= n <= 256 and backend.engine.gpu != "cpu" and frequencies:
            chunks.append(values)
            if sum(chunk.nbytes for chunk in chunks) < 24 * 1024**2:
                return
        if chunks:
            values = np.concatenate(chunks)
            chunks.clear()
        if remainder.size:
            values = np.concatenate((remainder, values))
        pairs = n * n if matrix == "FULL" else n * (n + 1) // 2
        width = 1 + 2 * pairs
        count = values.size // width
        remainder = values[count * width :].copy()
        if not count:
            return
        records = values[: count * width].reshape(count, width)
        hz = records[:, 0] * {"HZ": 1, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}[unit]
        if not np.isfinite(hz).all() or (hz < 0).any():
            raise error("주파수는 0 이상의 유한한 값이어야 합니다.")
        refs = np.asarray(references if references is not None else [resistance] * n)
        if refs.size != n or not np.isfinite(refs).all() or (refs <= 0).any():
            raise error("기준 저항은 포트마다 양수 한 개씩 필요합니다.")
        eye = np.eye(n, dtype=complex)
        # BLAS thread startup dominates these small batched matrices.
        with threadpool_limits(limits=1, user_api="blas"):
            batch = min(256, max(1, 32 * 1024**2 // (16 * n * n)))
            for start in range(0, count, batch):
                block = records[start : start + batch, 1:].reshape(-1, pairs, 2)
                if representation == "RI":
                    entries = block[..., 0] + 1j * block[..., 1]
                else:
                    magnitude = block[..., 0]
                    if representation == "DB":
                        with np.errstate(over="ignore"):
                            magnitude = np.power(10.0, magnitude / 20)
                    elif (magnitude < 0).any():
                        raise error("MA 크기는 음수일 수 없습니다.")
                    entries = magnitude * np.exp(1j * np.deg2rad(block[..., 1]))
                if not np.isfinite(entries).all():
                    raise error("S 파라미터 크기가 유효 범위를 벗어났습니다.")
                if matrix == "FULL":
                    s = entries.reshape(-1, n, n)
                    if n == 2 and order == "21_12":
                        s = s.transpose(0, 2, 1)
                else:
                    indices = np.tril_indices(n) if matrix == "LOWER" else np.triu_indices(n)
                    s = np.zeros((len(block), n, n), complex)
                    s[:, indices[0], indices[1]] = entries
                    s[:, indices[1], indices[0]] = entries
                a = eye - s
                try:
                    inverse = backend.inverse(a)
                except np.linalg.LinAlgError as exc:
                    raise error("I-S 행렬이 특이하여 개방 임피던스를 계산할 수 없습니다.") from exc
                inverse_norm = np.linalg.norm(inverse, ord=np.inf, axis=(1, 2))
                condition = np.linalg.norm(a, ord=np.inf, axis=(1, 2)) * inverse_norm
                if ((condition > 1e12) | (inverse_norm > 1e12)).any() and not any(
                    "특이" in w for w in notices
                ):
                    notices.append(
                        "I-S 행렬이 특이에 가깝습니다. 일부 임피던스의 수치 오차가 클 수 있습니다."
                    )
                # (I+S)(I-S)^-1 = 2(I-S)^-1-I; diagonal R scaling is exact.
                z = (2 * np.diagonal(inverse, axis1=1, axis2=2) - 1) * refs
                if not np.isfinite(z).all():
                    raise error("계산한 임피던스에 유한하지 않은 값이 있습니다.")
                impedances.append(z)
        frequencies.append(hz.copy())

    try:
        original = path.stat()
        parallel = engine and engine.limit > 1 and original.st_size >= 2 * BLOCK_BYTES
        with (
            Inverter(engine) as backend,
            path.open("r", encoding="utf-8-sig", errors="replace") as stream,
        ):
            for line_number, line in enumerate(stream, 1):
                body, separator, comment = line.partition("!")
                if separator:
                    comment = comment.strip()
                    generated = re.match(r"Generated\s+from\s*:\s*(.+)", comment, re.IGNORECASE)
                    if generated:
                        source_spd = PureWindowsPath(generated[1].strip().strip('"')).name
                    named = re.match(r"Port\s*\[?(\d+)\]?\s*(?:=\s*(.+)|(_.+))$", comment, re.IGNORECASE)
                    if named:
                        index = int(named[1]) - 1
                        name = named[2] or ("Port" + named[1] + named[3])
                        if index < 0:
                            raise error("포트 번호는 1부터 시작해야 합니다.")
                        if named[3]:
                            generated_ports.append((index, name))
                        elif name not in names.setdefault(index, []):
                            names[index].append(name)
                body = body.strip()
                if not body:
                    continue
                if state == "information" and body.lower() != "[end information]":
                    continue
                if body.startswith("#"):
                    flush()
                    if data_started:
                        raise error("데이터 중간의 옵션 변경은 지원하지 않습니다.")
                    tokens = body[1:].upper().split()
                    defaults = ["GHZ", "S", "MA", "R", "50"]
                    tokens += defaults[len(tokens) :]
                    if (
                        len(tokens) != 5
                        or tokens[0] not in {"HZ", "KHZ", "MHZ", "GHZ"}
                        or tokens[1] != "S"
                        or tokens[2] not in {"RI", "MA", "DB"}
                        or tokens[3] != "R"
                    ):
                        raise error("Hz/kHz/MHz/GHz 단위의 S RI/MA/DB 형식만 지원합니다.")
                    unit, representation = tokens[0], tokens[2]
                    try:
                        resistance = float(tokens[4])
                    except ValueError as exc:
                        raise error("기준 저항 값이 올바르지 않습니다.") from exc
                    if not np.isfinite(resistance) or resistance <= 0:
                        raise error("기준 저항은 양수여야 합니다.")
                    continue
                if body.startswith("["):
                    flush()
                    keyword = re.fullmatch(r"\[([^]]+)\]\s*(.*)", body)
                    if not keyword:
                        raise error("대괄호 키워드 형식이 올바르지 않습니다.")
                    key, value = keyword[1].strip().lower(), keyword[2].strip()
                    if state == "end":
                        raise error("[End] 뒤에 추가 키워드가 있습니다.")
                    if key == "end":
                        state = "end"
                    elif key == "network data":
                        if network_section:
                            raise error("[Network Data]가 중복되었습니다.")
                        network_section = True
                        state = "network"
                    elif key == "noise data":
                        state = "noise"
                        notices.append("잡음 데이터는 임피던스 계산에서 제외했습니다.")
                    elif key == "begin information":
                        state = "information"
                    elif key == "end information":
                        state = "header"
                    elif data_started:
                        raise error("네트워크 데이터 뒤의 헤더 변경은 지원하지 않습니다.")
                    elif key == "version" and value in {"2.0", "2.1"}:
                        v2, state = True, "header"
                    elif key == "number of ports":
                        if not value.isdigit() or int(value) < 1 or (n and n != int(value)):
                            raise error("포트 수가 확장자와 다르거나 올바르지 않습니다.")
                        n = int(value)
                    elif key == "number of frequencies":
                        if not value.isdigit() or int(value) < 1:
                            raise error("주파수 개수가 올바르지 않습니다.")
                        declared_count = int(value)
                    elif key == "number of noise frequencies":
                        if not value.isdigit():
                            raise error("잡음 주파수 개수가 올바르지 않습니다.")
                    elif key == "reference":
                        references = numbers(value).tolist()
                        state = "reference"
                    elif key == "matrix format" and value.upper() in {"FULL", "LOWER", "UPPER"}:
                        matrix = value.upper()
                    elif key == "two-port data order" and value.upper() in {"21_12", "12_21"}:
                        order = value.upper()
                    else:
                        raise error(f"지원하지 않는 키워드 또는 값: [{keyword[1]}]")
                    continue
                if state in {"noise", "information"}:
                    continue
                if state == "reference":
                    references.extend(numbers(body).tolist())
                    continue
                if state == "end" or (v2 and state != "network"):
                    raise error("[Network Data] 밖에 숫자 데이터가 있습니다.")
                if parallel and not v2 and n and line_number < 10000:
                    parallel = False
                    ranges = _plain_ranges(path, line_number - 1)
                    if ranges:
                        # Preserve file order, even when a wrapped frequency straddles two jobs.
                        pending = deque()
                        try:
                            for start, stop in ranges:
                                pending.append(engine.submit(_numeric_block, path, start, stop))
                                if len(pending) == engine.limit:
                                    pid, values = pending.popleft().result()
                                    pids.add(pid)
                                    consume(values)
                            while pending:
                                pid, values = pending.popleft().result()
                                pids.add(pid)
                                consume(values)
                        finally:
                            for future in pending:
                                future.cancel()
                        break
                numeric_lines.append(body)
                numeric_size += len(body)
                if numeric_size >= 2 * 1024 * 1024:
                    flush()
            flush()
            if chunks:
                consume()
        final = path.stat()
        if (original.st_ino, original.st_size, original.st_mtime_ns) != (
            final.st_ino,
            final.st_size,
            final.st_mtime_ns,
        ):
            raise TouchstoneError("읽는 동안 Touchstone 파일이 변경되었습니다.")
    except OSError as exc:
        raise TouchstoneError(f"Touchstone 파일을 읽을 수 없습니다: {exc.strerror}") from exc
    if remainder.size:
        raise error("주파수별 S 파라미터 개수가 부족하거나 추가 값이 있습니다.")
    if not frequencies:
        raise error("네트워크 데이터가 없습니다.")
    hz, z = np.concatenate(frequencies), np.concatenate(impedances)
    if declared_count is not None and hz.size != declared_count:
        raise error("실제 주파수 개수가 [Number of Frequencies]와 다릅니다.")
    _merge_generated(names, generated_ports, n, notices)
    if any(i >= n for i in names):
        notices.append("범위 밖 포트 번호의 주석을 제외했습니다. 포트 연결을 확인하십시오.")
    sort = np.argsort(hz, kind="stable")
    if (np.diff(hz[sort]) == 0).any():
        raise error("중복 주파수가 있습니다. 중복 데이터를 제거한 파일을 사용하십시오.")
    if not np.array_equal(sort, np.arange(hz.size)):
        notices.append("주파수를 오름차순으로 정렬했습니다.")
        hz, z = hz[sort], z[sort]
    ports = []
    for i in range(n):
        first, *others = names.get(i, [f"Port {i + 1}"])
        ports.append(replace(_port(i, first), aliases=tuple(others)))
    processing = f"숫자 변환 {len(pids) or 1}프로세스  /  {backend.summary()}"
    return Network(path, tuple(ports), hz, z, tuple(notices), source_spd, processing)
