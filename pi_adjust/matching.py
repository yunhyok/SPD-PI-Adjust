"""Match Touchstone ports by electrical net; port order is not a NET identifier."""

import re
from collections import Counter
from dataclasses import dataclass, replace

from .spd import Board
from .touchstone import Network, Port, _port


@dataclass(frozen=True)
class Match:
    port: Port
    side: str
    basis: str
    known: bool


def net_names(board: Board):
    return set(board.pads) | {c.net for c in board.caps} | {t.net for t in board.terminals}


def match_ports(board: Board, network: Network) -> tuple[Match, ...]:
    nets = net_names(board)
    terminals = {name: t for t in board.terminals for name in (t.name, *t.aliases)}
    rows = []
    for p in network.ports:
        # PowerSI may supply both a generated port name and a numbered label.
        labels = [p, *(_port(p.index, name) for name in p.aliases)]
        candidates, directions, sites = set(), set(), set()
        matched = ""
        unresolved = False
        for label in labels:
            pin = re.fullmatch(r"(U\d+-\S+)\s+(U\d+_\S+)", label.name)
            terminal = terminals.get(" ".join(pin.groups()) if pin else label.name)
            if terminal:
                matched = "SPD 부품 핀·NET 일치" if pin else "SPD 단자명·NET 일치"
                candidates.add(terminal.net)
                if terminal.side:
                    directions.add(terminal.side)
                else:
                    unresolved = True
            elif pin:
                unresolved = True
            net = label.net
            if not net and label.name in nets:
                net = label.name
            if net not in nets and "::" not in label.name:
                stripped = re.sub(
                    r"^(?:Port\d+[_-])?(?:LGA\d*|DUT\d*|SITE[_-]?\d+)[_:. -]+",
                    "",
                    label.name,
                    flags=re.IGNORECASE,
                )
                if stripped in nets:
                    net = stripped
            if net:
                candidates.add(net)
            prefix = label.name.split("::")[0] if "::" in label.name else label.name.removesuffix(net)
            if re.search(r"(?:^|[\W_])LGA(?:\d|[\W_]|$)", prefix, re.IGNORECASE):
                directions.add("LGA")
            if re.search(r"(?:^|[\W_])(?:SITE[_-]?\d+|DUT\d*)(?:[\W_]|$)", prefix, re.IGNORECASE):
                directions.add("DUT")
            declared = re.search(r"(?:^|[\W_])SITE[_-]?(\d+)(?:[\W_]|$)", prefix, re.IGNORECASE)
            if declared:
                sites.add(declared[1])
            if unit := re.fullmatch(r"Port\d+_U(\d+)", prefix):
                sites.add(unit[1])
            if label.site:
                sites.add(label.site)
        net = next(iter(candidates)) if len(candidates) == 1 else ""
        parsed = _port(p.index, f"Port::{net}")
        if parsed.site:
            sites.add(parsed.site)
        side = next(iter(directions)) if len(directions) == 1 else ""
        alias_conflict = False
        if side and re.fullmatch(r"U\d+_.+", net):
            expected = ("U" if side == "DUT" else "L") + net[1:].replace("_", "-", 1)
            alias_conflict = any(
                re.fullmatch(r"[UL]\d+-\S+", label.name) and label.name != expected for label in labels
            )
        if len(candidates) > 1 or len(directions) > 1 or alias_conflict:
            side, basis = "", "단자·포트 표기 충돌"
        elif len({s.lstrip("0") or "0" for s in sites}) > 1:
            side, basis = "", "포트 SITE와 NET 번호 충돌"
        elif net not in nets:
            basis = "SPD NET 미일치"
        elif unresolved or not side:
            side, basis = "", "NET 일치 · 방향 확인 필요"
        elif matched:
            basis = matched
        else:
            basis = "포트 방향·SPD NET 일치"
        port = replace(
            p,
            net=net,
            site=parsed.site or p.site or min(sites, default=""),
            channel=parsed.channel,
            dut=False,
        )
        rows.append(Match(port, side, basis, net in nets))
    return tuple(rows)


def choose(rows: tuple[Match, ...], side: str = "DUT") -> tuple[Port, ...]:
    """Select at most one unambiguous port per NET; never mix the two sides."""
    counts = Counter(r.port.net for r in rows if r.known and r.side == side)
    return tuple(
        replace(
            r.port,
            dut=r.known
            and r.side == side
            and counts[r.port.net] == 1
            and bool(r.port.channel and r.port.site),
        )
        for r in rows
    )


def selection_issue(rows, ports):
    selected = [p for p in ports if p.dut]
    if len({p.site for p in selected}) < 2:
        return "비교할 SITE가 부족합니다. 각 NET의 측정 포트를 선택하세요."
    if len({p.net for p in selected}) != len(selected):
        return "한 NET에 측정 포트를 한 개만 선택하세요."
    if len({(p.channel, p.site) for p in selected}) != len(selected):
        return "동일 채널과 SITE가 중복됩니다. 한 행만 선택하세요."
    if any(not p.net or not p.channel or not p.site for p in selected):
        return "선택한 모든 행의 NET, 채널, SITE가 필요합니다."
    if any(
        not p.dut and r.side != "LGA" and p.net not in {q.net for q in selected}
        for r, p in zip(rows, ports)
    ):
        return "자동으로 선택하지 못한 포트가 있습니다. NET과 측정 방향을 확인하세요."
    return ""
