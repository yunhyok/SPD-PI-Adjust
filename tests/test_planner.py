import hashlib
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from pi_adjust import __version__
from pi_adjust.matching import choose, match_ports, selection_issue
from pi_adjust.planner import Channel, Rail, Target, covers, deviation, recommend, sample, snap
from pi_adjust.project import Project, report
from pi_adjust.spd import export_spd, parse_spd
from pi_adjust.spice import format_cap, number, parse_model
from pi_adjust.touchstone import Port

DEMO = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def project():
    p = Project.read(DEMO / "demo.spd", DEMO / "demo.s12p")
    p.calculate(p.ports, (Target(100, 5),), False)
    return p


def test_customer_formula_and_zero():
    assert deviation([1, 1, 1, 2]) == pytest.approx(60)
    assert deviation([1, 2, 2, 2]) == pytest.approx(100 / 7)
    np.testing.assert_allclose(deviation([[2, 1], [4, 1]]), [100 / 3, 0])
    with pytest.raises(ValueError):
        deviation([0, 0])
    with pytest.raises(ValueError):
        deviation([np.inf, 1])


def test_model_complex_parallel_and_series():
    text = """.PartialCkt X ExtNode = p n
* Property : C = 1.00e-01[uF]
C1 p a 100nF
R1 p a 1MEG
R2 a b 20M
L2 b n 2.0e-10
.EndPartialCkt"""
    model = parse_model(text)
    assert model.nominal == pytest.approx(100e-9, abs=1e-20)
    hz = np.geomspace(1e4, 1e9, 600)
    jw = 2j * np.pi * hz
    expected = 1 / (jw * 100e-9 + 1e-6) + 0.02 + jw * 2e-10
    np.testing.assert_allclose(model.impedance(hz), expected, rtol=1e-10)
    assert number("1F", "C") == 1e-15
    assert number("1kOhm", "R") == 1000
    assert format_cap(1e-6) == "1 µF"
    for bad in ("X1 p n FILE", "C1 p n -3p", "C1 p n {x}", "C1 p n 1u\nC2 p n 2u"):
        with pytest.raises(ValueError):
            parse_model(".PartialCkt X ExtNode = p n\n" + bad + "\n.EndPartialCkt")


def test_duplicate_and_unknown_port_matching(project):
    board, net = project.board, project.network
    assert len(board.terminals) == 12
    assert [q.index for q in project.ports if q.dut] == list(range(8))
    assert [q.index for q in choose(project.rows, "LGA") if q.dut] == list(range(8, 12))
    assert not selection_issue(project.rows, project.ports)
    duplicate = replace(net, ports=net.ports + (replace(net.ports[0], index=12),))
    assert not any(p.dut for p in choose(match_ports(board, duplicate)) if p.net == "VCORE/0")
    conflict = replace(net.ports[0], name="Port1_SITE3::VCORE/0")
    mismatch = replace(net.ports[1], net="WRONG/0")
    ambiguous = replace(net.ports[2], name="VCORE/1")
    rows = match_ports(board, replace(net, ports=(conflict, mismatch, ambiguous)))
    assert not any(p.dut for p in choose(rows))


def test_reordered_dual_side_labels_and_conflicts(tmp_path):
    ts = tmp_path / "dual.s4p"
    ts.write_text(
        "! Port 1 = LGA_VCORE/0\n"
        "! Port2_SITE0::VCORE/0\n! Port 2 = SITE0-44 VCORE/0\n"
        "! Port3_SITE1::VCORE/1\n! Port 3 = LGA-15 VCORE/1\n"
        "! Port4_SITE1::VCORE/1\n! Port 4 = SITE1-01 VIO/1\n"
        "# MHz S RI R 1\n100" + " 0 0" * 16 + "\n",
        encoding="ascii",
    )
    p = Project.read(DEMO / "demo.spd", ts)
    assert [r.side for r in p.rows] == ["LGA", "DUT", "", ""]
    assert [q.index for q in p.ports if q.dut] == [1]
    assert [q.index for q in choose(p.rows, "LGA") if q.dut] == [0]
    assert p.ports[0].channel == "VCORE"
    assert p.ports[1].aliases == ("SITE0-44 VCORE/0",)
    assert all("충돌" in r.basis for r in p.rows[2:])


def test_manual_ports_and_missing_site(project):
    ports = list(project.ports)
    ports[0] = replace(ports[0], dut=False)
    ports[8] = replace(ports[8], dut=True)
    project.calculate(ports, project.targets, False)
    channel = next(c for c in project.channels if c.name == "VCORE")
    assert channel.rails[0].port.index == 8
    ports[0] = replace(ports[0], dut=True)
    with pytest.raises(ValueError, match="중복"):
        project.calculate(ports, project.targets, False)
    ports[0] = replace(ports[0], dut=False)
    ports[8] = replace(ports[8], dut=False)
    project.calculate(ports, project.targets, False)
    channel = next(c for c in project.channels if c.name == "VCORE")
    assert "누락" in channel.reason
    assert not channel.met and not channel.eligible and not channel.removed


def test_three_targets_interpolation_and_bounds(project):
    ts = project.network
    mini = replace(ts, hz=np.array([1e6, 3e6]), z=np.array([[1 + 1j], [1 - 1j]]))
    assert sample(mini, [2e6])[0, 0] == 1
    targets = (Target(50, 7), Target(100, 5), Target(195.1, 6))
    project.calculate(project.ports, targets, True)
    for ch in project.channels:
        assert ch.after.shape == (4, 3)
        assert not ch.increased_peak
        assert np.all(ch.predicted[ch.initial <= ch.limits] <= ch.limits[ch.initial <= ch.limits])
    assert any("보간" in w for w in project.issues())
    for bad in [
        (),
        targets + (Target(188, 4),),
        (Target(100, -1),),
        (Target(0, 5),),
        (Target(100, 1), Target(100, 7)),
        (Target(1e4, 5),),
        (Target(10, float("nan")),),
    ]:
        with pytest.raises(ValueError):
            project.calculate(project.ports, bad, False)
    assert project.targets == targets


def test_targets_on_samples_despite_unit_rounding(project):
    hz = np.array([0.0082, 0.0157, 0.1]) * 1e9  # as converted from a GHz file
    assert hz[0] > 8.2 * 1e6 and hz[1] < 15.7 * 1e6
    np.testing.assert_array_equal(snap(hz, [8.2 * 1e6, 15.7 * 1e6, 5e7]), [hz[0], hz[1], 5e7])
    np.testing.assert_array_equal(snap([0.0, 1e6], [0.0, 1e-3]), [0.0, 1e-3])
    assert covers(hz, [8.2 * 1e6, 100 * 1e6])
    assert not covers(hz, [8.1 * 1e6]) and not covers(hz, [100.001 * 1e6])
    mini = replace(project.network, hz=hz, z=np.array([[1 + 1j], [3], [1 - 1j]]))
    assert sample(mini, [8.2 * 1e6])[0, 0] == 1 + 1j
    assert sample(mini, [15.7 * 1e6])[0, 0] == 3
    with pytest.raises(ValueError, match="범위"):
        sample(mini, [8.1 * 1e6])
    # One ulp away from the 100 MHz sample is still that sample, not an interpolation.
    shifted = project.network.hz.copy()
    k = int(np.searchsorted(shifted, 1e8))
    assert shifted[k] == 1e8
    shifted[k] = np.nextafter(1e8, 2e8)
    other = Project(project.board, replace(project.network, hz=shifted))
    other.calculate(other.ports, (Target(100, 5),), False)
    assert not any("보간" in w for w in other.issues())
    assert other.channels[0].initial[0] == pytest.approx(17.67328, abs=0.00001)
    assert other.removed == project.removed


def test_demo_default_and_export(project, tmp_path):
    ch, ok = project.channels
    assert ch.initial[0] == pytest.approx(17.67328, abs=0.00001)
    assert len(project.removed) == 10
    assert ch.met and ch.predicted[0] == pytest.approx(3.30521, abs=0.00001)
    assert not ok.removed
    for rail in ch.rails:
        small = sorted([c for c in rail.caps if c.part == "CAP_A"], key=lambda c: (c.distance, c.ref))
        selected = rail.branches.keys() & project.removed
        assert selected == {c.ref for c in small[: len(selected)]}
    out = tmp_path / "실험 보드.spd"
    export_spd(project.board, project.removed, out)
    new = parse_spd(out)
    assert {c.ref for c in new.caps if not c.active} == project.removed | {
        c.ref for c in project.board.caps if not c.active
    }
    assert new.models == project.board.models and new.pads == project.board.pads
    with pytest.raises(ValueError):
        ch.set_removed({"not-a-component"})
    with pytest.raises(ValueError):
        ch.set_removed(set(ch.rails[0].branches))


def test_ladder_manual_holes_against_direct_reduction(project):
    rail = project.channels[0].rails[0]
    assert rail.spread > 0
    ordered = sorted(rail.caps, key=lambda c: (c.distance, c.ref))

    def solve(cut):
        remaining = [c for c in ordered if c.ref not in cut]
        c = remaining.pop()
        z = 1 / rail.branches[c.ref]
        for near in remaining[::-1]:
            z = 1 / (rail.branches[near.ref] + 1 / (z + rail.step * (c.distance - near.distance)))
            c = near
        return z + rail.step * (c.distance - ordered[0].distance)

    cache = {}
    for indices in [[0, 1, 2], [1], [2, 3, 9], [0, 1, 6, 7], [8, 9], [0, 8, 9], [0, 1, 8, 9]]:
        refs = {ordered[i].ref for i in indices}
        np.testing.assert_allclose(rail.estimate(refs), rail.original + solve(refs) - solve(set()))
        np.testing.assert_allclose(rail.estimate(refs, cache), rail.estimate(refs))
    assert len(cache) == 4


def test_distributed_bank_uses_frequency_specific_reference(project):
    rail = project.channels[0].rails[0]
    inputs = np.array([1e8, 1e8])
    branches = {ref: np.repeat(y, 2) for ref, y in rail.branches.items()}
    low = abs(rail.tail[0, 0]) / 2
    r = replace(rail, original=np.array([low, 10.0]), branches=branches, hz=inputs)
    np.testing.assert_allclose(r.step, rail.step[0] * np.array([0.04, 1.0]))
    np.testing.assert_array_equal(r.estimate(set()), r.original)
    assert abs(r.tail[0, 0]) < abs(r.tail[0, 1])


def _rail(project, index, original, impedance, count=2):
    template = project.channels[0].rails[0].caps[0]
    caps = tuple(replace(template, ref=f"C{i}/{index}", distance=i / count) for i in range(count))
    original = np.atleast_1d(original)
    y = np.atleast_1d(1 / np.asarray(impedance))
    return Rail(
        Port(index, str(index)),
        caps,
        original,
        {c.ref: y for c in caps},
        "",
        np.ones(len(original)) * 1e8,
    )


@pytest.mark.parametrize("start,branch,count", [(97.8j, 3.3j, 3), (99j, 2j, 2)])
def test_minimize_continues_inside_one_and_three_percent(project, start, branch, count):
    rail = _rail(project, 0, start, branch, count)
    fixed = _rail(project, 1, 100j, 1j, 0)
    ch = Channel("supply", (rail, fixed), np.array([1]))
    assert ch.met and ch.needs_search
    recommend(ch, project.models)
    assert len(ch.removed) == count - 1
    assert ch.predicted[0] == pytest.approx(0)
    assert ch.met and not ch.increased_peak
    for limit in (3, 5):
        ordinary = Channel("supply", (rail, fixed), np.array([limit]))
        recommend(ordinary, project.models)
        assert not ordinary.removed
    equal = Channel("supply", (replace(rail, original=fixed.original), fixed), np.array([1]))
    recommend(equal, project.models)
    assert not equal.removed


def test_minimize_can_use_larger_inside_three_percent(project):
    rail = _rail(project, 0, 97j, 4.5j)
    small, big = rail.caps
    rail = replace(
        rail,
        caps=(small, replace(big, part="CAP_B")),
        branches={small.ref: np.array([-2j / 9]), big.ref: np.array([-4j / 9])},
    )
    fixed = _rail(project, 1, 100j, 1j, 0)
    ch = Channel("supply", (rail, fixed), np.array([1]))
    recommend(ch, project.models)
    assert ch.met and ch.removed == {small.ref} and 1 < ch.predicted[0] < 3
    recommend(ch, project.models, True)
    assert ch.removed == {big.ref} and ch.predicted[0] == pytest.approx(0)
    assert any("CAP_B 전량 제거" in s for s in ch.removal_warnings)


@pytest.mark.parametrize("count", [2, 513])
def test_minimize_preserves_other_goals_with_joint_step(project, count):
    # Both exhaustive and sequential search must find the simultaneous SITE move.
    scale = 1j * count * (count - 1)
    a = _rail(project, 0, [90j, -97j, 97j], scale * np.array([10, 4, 3]), count)
    b = _rail(project, 1, [90j, 97j, -97j], scale * np.array([10, 3, 4]), count)
    fixed = _rail(project, 2, [100j] * 3, [1j] * 3, 0)
    ch = Channel("supply", (a, b, fixed), np.array([1, 3, 3]))
    for r in (a, b):
        ch.set_removed({r.caps[0].ref})
        assert max(ch.predicted[1:]) > 3
    recommend(ch, project.models)
    assert ch.met and len(ch.removed) == 2 and not ch.increased_peak
    assert ch.predicted[0] == pytest.approx(0) and max(ch.predicted[1:]) < 3


def test_minimize_boundary_including_actual_report(project):
    t = Target(100, 1)
    near = np.nextafter(3.0, 0)
    assert t.accepts(near) and not t.accepts(3.0) and not t.accepts(3.1)
    assert Target(100, 3).accepts(3) and not Target(100, 1.001).accepts(2)
    project.calculate(project.ports, (t,), False)
    project.compare(project.network, project.ports)
    c = project.channels[0]
    c.predicted[0] = 3
    assert not c.met
    c.predicted[0] = near
    assert c.met
    project.measured[c.name][1][0] = 3
    html = report(project)
    assert "1% 최소화 (&lt;3%)" in html and "&lt;3.000" in html
    assert "예상 충족 → 재해석 미달" in html
    assert "예상과 재해석 판정이 다른 항목" in html
    project.clear_actual()
    assert not project.comparison_warnings


def test_large_removal_warns_without_count_cap(project):
    rail = _rail(project, 0, 99j, 60j, 60)
    fixed = _rail(project, 1, 100j, 1j, 0)
    ch = Channel("supply", (rail, fixed), np.array([1]))
    recommend(ch, project.models)
    assert len(ch.removed) == 30 and ch.met
    assert any("대량 제거 30/60개" in w for w in ch.removal_warnings)
    ch.set_removed({c.ref for c in rail.caps[:19]})
    assert not ch.removal_warnings
    ch.set_removed({c.ref for c in rail.caps[:20]})
    assert ch.removal_warnings
    ch.set_removed(set())
    assert not ch.removal_warnings


def test_report_distinguishes_unselected_net_from_disabled_parts(project):
    board = replace(project.board, unselected=frozenset({"VCORE/0"}))
    p = Project(board, project.network)
    p.calculate(p.ports, project.targets, False)
    assert p.unselected_count == 10
    assert any("VCORE/0" in w and "미선택" in w for w in p.issues())
    assert "미선택 NET 소속 10개" in report(p)


def test_larger_allowed_only_when_small_fails(project):
    template = project.channels[0].rails[0]
    small = template.caps[0]
    big = next(c for c in template.caps if c.part == "CAP_B")
    caps = (replace(small, distance=0), replace(big, distance=1))
    # Removing the closest one would exceed the peak. The larger part meets the target.
    r = Rail(
        Port(0, "A"),
        caps,
        np.array([0.03j]),
        {small.ref: np.array([-10j]), big.ref: np.array([-1j])},
        "",
        np.array([1e8]),
    )
    other = Rail(Port(1, "B"), (), np.array([0.04j]), {}, "", np.array([1e8]))
    ch = Channel("supply", (r, other), np.array([5]))
    recommend(ch, project.models, False)
    assert not ch.met and not ch.removed
    recommend(ch, project.models, True)
    assert ch.met and ch.removed == {big.ref}


def test_compare_reordered_and_escape_report(project):
    ts = project.network
    ports = tuple(replace(q, index=i) for i, q in enumerate(reversed(project.ports)))
    other = replace(ts, ports=ports, z=ts.z[:, ::-1], path=Path("a&b.s12p"))
    project.compare(other, ports)
    for c in project.channels:
        np.testing.assert_allclose(project.measured[c.name][0], c.before)
    out = report(project)
    assert "a&amp;b.s12p" in out and "a&b.s12p" not in out
    assert "1 → 12" in out and "재해석 판정" in out and "오차 %p" in out
    assert all(ref in out for ref in project.removed)
    assert f"SPD PI Adjust v{__version__}" in out
    assert hashlib.sha256((DEMO / "demo.spd").read_bytes()).hexdigest() in out
    with pytest.raises(ValueError):
        project.compare(ts, ports[:3])
