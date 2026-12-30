"""One board, a reference sweep and the current editable removal proposal."""

from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from time import perf_counter

import numpy as np

from . import __version__
from .compute import Engine
from .matching import choose, match_ports
from .planner import ChannelSetting, Target, deviation, model_library, plan, sample, snap
from .spd import Board, parse_spd
from .spice import format_cap
from .touchstone import Network, read_network


@dataclass
class Project:
    board: Board
    network: Network
    processing: str = ""

    def __post_init__(self):
        self.models, issues = model_library(self.board)
        self.unselected_count = sum(c.net in self.board.unselected for c in self.board.caps)
        self.rows = match_ports(self.board, self.network)
        self.ports = choose(self.rows)
        self.warnings = [*self.board.warnings, *self.network.warnings, *issues]
        self.settings: dict[str, ChannelSetting] = {}
        self.channels = []
        self.preview = True
        self.actual = None
        self.measured = {}
        if (
            self.network.source_spd
            and self.network.source_spd.casefold() != self.board.path.name.casefold()
        ):
            self.warnings.append("Touchstone에 기록된 원본 이름과 선택한 SPD 파일명이 다릅니다.")

    @classmethod
    def read(cls, spd, touchstone, engine: Engine | None = None):
        start = perf_counter()
        parallel = engine and engine.limit > 1 and Path(spd).stat().st_size >= 16 * 1024**2
        if parallel:
            future = engine.submit(parse_spd, spd)
            try:
                network = read_network(touchstone, engine)
                board = future.result()
            finally:
                future.cancel()
        else:
            board = parse_spd(spd)
            network = read_network(touchstone, engine)
        project = cls(board, network)
        project.processing = (
            f"{'병렬' if parallel else '순차'} 읽기 {perf_counter() - start:.2f}초  /  "
            + network.processing
        )
        return project

    def calculate(
        self, ports, targets: tuple[Target, ...], larger, engine=None, *, settings=None, preview=False
    ):
        settings = self.settings if settings is None else settings.copy()
        channels = plan(
            self.board,
            self.network,
            ports,
            targets,
            self.models,
            larger,
            engine,
            settings,
            preview=preview,
        )
        self.preview = preview
        self.settings = settings
        self.ports, self.targets, self.larger, self.channels = ports, targets, larger, channels
        self.clear_actual()

    @property
    def active_channels(self):
        return [c for c in self.channels if c.enabled]

    def clear_actual(self):
        self.actual = None
        self.measured = {}

    def compare(self, network, ports):
        if self.preview:
            raise ValueError("튜닝 실행 후 재해석 결과를 비교하세요.")
        active = self.active_channels
        nets = {r.port.net for c in active for r in c.rails}
        selected = [p for p in ports if p.dut and p.net in nets]
        lookup = {p.net: p.index for p in selected}
        if len(lookup) != len(selected):
            raise ValueError("재해석 결과에 중복된 NET이 있습니다. 포트 연결을 확인하세요.")
        measured = {}
        for c in active:
            indices = [lookup[r.port.net] for r in c.rails if r.port.net in lookup]
            if not indices:
                continue
            if len(indices) != len(c.rails):
                raise ValueError(
                    f"{c.name} 재해석에 일부 SITE가 누락되었습니다. 포트 연결을 확인하세요."
                )
            try:
                values = abs(sample(network, [t.mhz * 1e6 for t in c.targets], indices))
                measured[c.name] = (values, deviation(values))
            except ValueError as exc:
                raise ValueError(f"{c.name} · {exc}") from exc
        if not measured:
            raise ValueError("재해석 결과에 일치하는 조정 채널이 없습니다. 포트 연결을 확인하세요.")
        self.actual = network, lookup
        self.measured = measured

    @property
    def missing_net_count(self):
        expected = {t.net for t in self.board.terminals if t.side == "DUT"}
        return len(expected - self.board.unselected - {p.net for p in self.ports})

    @property
    def removed(self):
        return set().union(*(ch.removed for ch in self.active_channels))

    @property
    def removal_warnings(self):
        return [w for c in self.active_channels for w in c.removal_warnings]

    @property
    def comparison_warnings(self):
        warnings = []
        for c in self.active_channels:
            if c.reason or c.name not in self.measured:
                continue
            for t, predicted, actual in zip(c.targets, c.predicted, self.measured[c.name][1]):
                if t.accepts(predicted) != t.accepts(actual):
                    change = (
                        "예상 충족 → 재해석 미달" if t.accepts(predicted) else "예상 미달 → 재해석 충족"
                    )
                    warnings.append(
                        f"{c.name} · {t.mhz:.10g} MHz · {change} ({t.display(predicted)}% → {t.display(actual)}%)"
                    )
        return warnings

    def issues(self):
        problems = self.warnings + self.comparison_warnings + self.removal_warnings
        active = self.active_channels
        if missing := self.missing_net_count:
            problems.append(f"SPD의 선택된 DUT NET 중 {missing}개가 Touchstone에 연결되지 않았습니다.")
        if self.actual:
            problems.extend(f"재해석 · {w}" for w in self.actual[0].warnings)
            skipped = [c.name for c in active if c.name not in self.measured]
            if skipped:
                problems.append("재해석 비교에서 제외된 채널 · " + ", ".join(skipped))
        for c in active:
            if c.reason:
                problems.append(f"{c.name} · {c.reason}")
            for r in c.rails:
                if r.port.net in self.board.unselected:
                    problems.append(f"{r.port.net} · SPD에서 미선택된 NET · Touchstone 해석 조건 확인")
                if r.reason:
                    problems.append(f"{r.port.net} · {r.reason}")
            if c.increased_peak:
                problems.append(f"{c.name} · 수동 변경으로 예상 최댓값 증가")
        sweeps = [("", self.network.hz, active)]
        if self.actual:
            sweeps.append(("재해석 ", self.actual[0].hz, [c for c in active if c.name in self.measured]))
        for prefix, samples, channels in sweeps:
            mhz = sorted({t.mhz for c in channels for t in c.targets})
            exact = np.isin(snap(samples, [f * 1e6 for f in mhz]), samples)
            for f, hit in zip(mhz, exact):
                if not hit:
                    problems.append(f"{prefix}{f:.10g} MHz · 복소 Z를 인접 샘플 사이에서 선형 보간")
        return problems


def _table(head, rows):
    header = "".join(f"<th>{escape(c)}</th>" for c in head)
    data = "".join("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in r) + "</tr>" for r in rows)
    return f'<table cellspacing="0" cellpadding="5" border="1"><tr>{header}</tr>{data}</table>'


def report(project: Project):
    board, network = project.board, project.network
    active = project.active_channels
    excluded = [c.name for c in project.channels if not c.enabled]
    res = [
        """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>SPD PI Adjust · 제거 검토</title>
    <style>body{font-family:'Malgun Gothic',sans-serif;background:#1d2025;color:#eceef1;margin:24px;font-size:11pt}
    h1{font-size:18pt} h2{font-size:14pt;color:#99c9ff;margin-top:24px} h3{font-size:12pt}
    table{border-collapse:collapse;font-size:10pt;color:#17191d} td{background:white} th{background:#e4edf5}
    td,th{border:1px solid #151515;text-align:center;vertical-align:middle}
    b{color:#ff9898} a{color:#99c9ff} @media print{body,h2,a{color:black;background:white}b{color:#a00}}</style></head><body>
    <h1>SPD PI Adjust · Decap 제거 검토</h1>""",
        f"<p>SPD　{escape(board.path.name)}<br>원본 해석　{escape(network.path.name)}<br>",
        # Lets a reviewer confirm which input the proposal was computed from.
        f"원본 SPD SHA-256　{board._digest.hex()}<br>",
        f"추가 제거　{len(project.removed)}개　·　큰 용량 탐색　{'허용' if project.larger else '안 함'}</p>",
        "<p><b>예상치는 제거 후보 비교용입니다. 같은 조건으로 PowerSI를 다시 실행해 확인하세요.</b></p>",
        (
            "<p>편차 = (최대 |Zii| − 평균 |Zii|) ÷ 평균 |Zii| × 100. 다른 포트 개방 조건. "
            "내장 RLC 모델과 DUT PAD 직선거리를 사용한 등가 임피던스 변화 추정. "
            "평면 전류와 변경 후 상호 결합은 재해석하지 않습니다.</p>"
        ),
    ]
    if project.preview:
        res.append(
            "<p><b>튜닝 전 · 원본 PI 및 설정만 표시합니다. 제거 후보를 계산하지 않았습니다.</b></p>"
        )
    if excluded:
        res.append(f"<p>PI 조정 제외 · 원본 유지　{escape(', '.join(excluded))}</p>")
    if project.unselected_count:
        res.append(
            f"<p>SPD Decap {len(board.caps):,}개 중 미선택 NET 소속 {project.unselected_count:,}개. "
            "PowerSI의 NET 미선택(.NetList Unselected)과 부품 비활성(.Connect Usage)은 별도 상태입니다.</p>"
        )
    if project.actual:
        res.append(f"<p>사용자가 연결한 재해석 파일　{escape(project.actual[0].path.name)}</p>")
        if len(project.measured) < len(active):
            res.append(
                f"<p><b>조정 대상 전체 {len(active)}개 중 {len(project.measured)}개 채널만 재해석 비교. "
                "미포함 채널은 판정에서 제외합니다.</b></p>"
            )
    if project.processing:
        res.append(f"<p>입력 처리　{escape(project.processing)}</p>")
    if any(t.minimize for c in active for t in c.targets):
        res.append(
            "<p><b>1% 최소화</b>는 편차 3% 미만을 충족으로 판정하고, 그 안에서도 0%에 더 가깝게 조정합니다.</p>"
        )
    res.append(
        '<p><a href="#summary">채널별 판정</a>　<a href="#sites">SITE별 임피던스</a>　<a href="#changes">제거 부품</a></p>'
    )
    highlighted = set()
    for title, warnings in (
        ("예상과 재해석 판정이 다른 항목", project.comparison_warnings),
        ("대량 또는 모델 전량 제거 경고 · 장착 수량과 공진 변화를 확인할 것", project.removal_warnings),
    ):
        if warnings:
            res.append(f"<p><b>{title}</b></p>")
            res.append("<ul>" + "".join(f"<li>{escape(t)}</li>" for t in warnings) + "</ul>")
            highlighted.update(warnings)
    res.append('<h2><a name="summary"></a>01 / 채널별 편차 (%)</h2>')
    summaries = []
    details = []
    changes = []
    for ch in active:
        ref = project.measured.get(ch.name)
        for j, t in enumerate(ch.targets):
            status = "튜닝 전" if ch.preview else ("예상 충족" if t.accepts(ch.predicted[j]) else "미달")
            summaries.append(
                [
                    ch.name,
                    f"{t.mhz:.10g}",
                    t.label if t.minimize else f"{t.percent:.10g}",
                    "—" if ch.reason else t.display(ch.initial[j]),
                    "—" if ch.reason or ch.preview else t.display(ch.predicted[j]),
                    t.display(ref[1][j]) if ref and not ch.reason else "—",
                    len(ch.removed),
                    ch.reason or status,
                ]
            )
            if ref:
                summaries[-1].extend(
                    [
                        "—" if ch.reason else f"{ch.predicted[j] - ref[1][j]:+.3f}",
                        "보류" if ch.reason else ("충족" if t.accepts(ref[1][j]) else "미달"),
                    ]
                )
            elif project.actual:
                summaries[-1].extend(["—", "미포함"])
            for i, r in enumerate(ch.rails):
                p = r.port
                details.append(
                    [
                        p.net,
                        p.site,
                        f"{p.index + 1} → {project.actual[1][p.net] + 1}" if ref else p.index + 1,
                        project.rows[p.index].side or "수동",
                        f"{t.mhz:.10g}",
                        f"{ch.before[i, j] * 1000:.4f}",
                        "—" if ch.preview else f"{ch.after[i, j] * 1000:.4f}",
                        f"{ref[0][i, j] * 1000:.4f}" if ref else "—",
                        r.count,
                        r.count - len(r.branches.keys() & ch.removed),
                    ]
                )
        for r in ch.rails:
            for c in sorted((c for c in r.caps if c.ref in ch.removed), key=lambda x: x.distance):
                changes.append(
                    [
                        c.net,
                        c.ref,
                        c.part,
                        format_cap(project.models[c.part].nominal),
                        c.layer,
                        f"{c.x:.4f}",
                        f"{c.y:.4f}",
                        f"{c.distance:.4f}",
                        "추천" if c.ref in ch.suggested else "수동",
                    ]
                )
    headers = ["채널", "MHz", "목표", "원본", "예상", "재해석", "제거", "예상 판정"]
    if project.actual:
        headers.extend(["오차 %p", "재해석 판정"])
        res.append(
            "<p>오차는 예상 편차에서 재해석 편차를 뺀 값입니다. 포트 번호는 원본 → 재해석 순입니다.</p>"
        )
    res.append(_table(headers, summaries) if summaries else "<p>조정 대상 없음</p>")
    res.append('<h2><a name="sites"></a>02 / SITE별 |Zii| (mΩ) 및 장착 수량</h2>')
    res.append(
        _table(
            ["NET", "SITE", "포트", "원본 방향", "MHz", "원본", "예상", "재해석", "기존", "잔여"],
            details,
        )
        if details
        else "<p>조정 대상 없음</p>"
    )
    res.append('<h2><a name="changes"></a>03 / 새 SPD에서 비활성화할 부품 · 좌표와 거리 (mm)</h2>')
    res.append(
        _table(["NET", "RefDes", "모델", "용량", "층", "X", "Y", "PAD 거리", "구분"], changes)
        if changes
        else "<p>추가 제거 없음</p>"
    )
    if issues := [s for s in project.issues() if s not in highlighted]:
        res.append(
            "<h2>04 / 확인 사항</h2><ul>" + "".join(f"<li>{escape(t)}</li>" for t in issues) + "</ul>"
        )
    res.append(f"<p>SPD PI Adjust v{__version__}　·　작성 {datetime.now():%Y-%m-%d %H:%M}</p>")
    res.append("</body></html>")
    return "".join(res)
