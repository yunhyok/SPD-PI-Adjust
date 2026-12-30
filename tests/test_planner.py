import hashlib
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from pi_adjust import __version__
from pi_adjust.matching import choose, match_ports, selection_issue
from pi_adjust.planner import (
    Channel,
    ChannelSetting,
    Rail,
    Target,
    covers,
    deviation,
    recommend,
    sample,
    snap,
)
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


@pytest.fixture
def unit_project(tmp_path):
    spd = tmp_path / "units.spd"
    spd.write_text(
        """Node1!!7::U0_PWR_A X = 0mm Y = 0mm Layer = Signal$TOP
Node2!!7::U1_PWR_A X = 1mm Y = 0mm Layer = Signal$TOP
Node3!!8::U0_PWR_A X = 3mm Y = 4mm Layer = Signal$BOTTOM
Node4!!1::GND X = 1mm Y = 1mm Layer = Signal$BOTTOM
Node5!!1::U0_SIGNAL X = 1mm Y = 1mm Layer = Signal$TOP
.Connect U0 CHIP
7 $Package.Node1!!7::U0_PWR_A
1 $Package.Node5!!1::U0_SIGNAL
.EndC
.Connect U1 CHIP
7 $Package.Node2!!7::U1_PWR_A
.EndC
.Connect LGA SOCKET
8 $Package.Node3!!8::U0_PWR_A
.EndC
.Connect C1 CAP
1 $Package.Node3!!8::U0_PWR_A
2 $Package.Node4!!1::GND
.EndC
.Port
Port2_U0::U0_PWR_A GenFromCktInstance="U0" GenFromCktModel="CHIP"
+ PositiveTerminal $Package.Node1!!7::U0_PWR_A
Port5_U1::U1_PWR_A GenFromCktInstance="U1" GenFromCktModel="CHIP"
+ PositiveTerminal $Package.Node2!!7::U1_PWR_A
.EndPort
""",
        encoding="ascii",
    )

    def read(labels, n=2):
        ts = tmp_path / f"unit.s{n}p"
        ts.write_text(labels + "# MHz S RI R 1\n100 0.5 0" + " 0 0" * (n * n - 1), encoding="ascii")
        return Project.read(spd, ts)

    return read


def test_sparse_unit_ids_pin_labels_and_full_matrix(unit_project):
    generated = "! Port2_U0::U0_PWR_A\n! Port5_U1::U1_PWR_A\n"
    labels = "! Port[1] =  U1-PWR_A\n! Port[2] = U0-PWR_A\n"
    p = unit_project(generated + labels)
    assert p.board.caps[0].distance == 5
    assert set(p.board.pads) == {"U0_PWR_A", "U1_PWR_A"}
    assert {part.ref for part in p.board.parts if part.kind == "dut"} == {"U0", "U1"}
    assert [q.name for q in p.ports] == ["Port5_U1::U1_PWR_A", "Port2_U0::U0_PWR_A"]
    assert [q.site for q in p.ports if q.dut] == ["1", "0"]
    assert not p.network.warnings
    p.calculate(p.ports, (Target(100, 5),), False)
    (ch,) = p.channels
    assert ch.name == "PWR_A" and ch.initial[0] == pytest.approx(50)
    np.testing.assert_array_equal(ch.before[:, 0], [1, 3])
    pins = unit_project(labels + "! Port 1 = U1-7   U1_PWR_A\n! Port 2 = U0-7 U0_PWR_A\n")
    assert [q.net for q in pins.ports if q.dut] == ["U1_PWR_A", "U0_PWR_A"]
    assert all("핀" in r.basis for r in pins.rows)
    full = unit_project(generated + "! Port7_LGA::U0_PWR_A\n" + labels + "! Port[3] = L0-PWR_A\n", 3)
    assert [r.side for r in full.rows] == ["DUT", "DUT", "LGA"]
    assert [q.index for q in choose(full.rows, "LGA") if q.dut] == [2]
    p.compare(full.network, full.ports)
    np.testing.assert_array_equal(p.measured["PWR_A"][0], ch.before)


def test_sparse_or_conflicting_unit_labels_never_guess(unit_project):
    raw = "! Port2_U0::U0_PWR_A\n! Port5_U1::U1_PWR_A\n"
    for alias in ("", "L1-PWR_A", "U0-PWR_A", "U1-PWR_B"):
        p = unit_project(raw + f"! Port[1] = U0-PWR_A\n! Port[2] = {alias}\n")
        assert p.network.warnings and not any(q.dut for q in p.ports)
    p = unit_project("! Port 1 = U1-8 U1_PWR_A\n! Port 2 = U0-7 U0_PWR_A\n! Port[2] = L0-PWR_A\n")
    assert not any(q.dut for q in p.ports)
    assert "충돌" in p.rows[1].basis
    path = p.board.path
    path.write_text(path.read_text().replace('Instance="U0"', 'Instance="U1"'))
    p = unit_project(raw + "! Port[1] = U0-PWR_A\n! Port[2] = U1-PWR_A\n")
    assert not p.ports[0].dut and p.ports[1].dut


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


def test_channel_goals_match_independent_runs_and_survive_port_edits(project):
    core = (Target(195.1, 6), Target(100, 1), Target(50, 7))
    io = (Target(50, 0.5),)
    expected = {}
    for name, goals in (("VCORE", core), ("VIO", io)):
        project.calculate(project.ports, goals, True)
        expected[name] = next(c for c in project.channels if c.name == name)
    settings = {"VCORE": ChannelSetting(targets=core)}
    project.calculate(project.ports, io, True, settings=settings)
    for c in project.channels:
        other = expected[c.name]
        assert c.targets == other.targets and c.suggested == other.suggested
        np.testing.assert_array_equal(c.before, other.before)
        np.testing.assert_array_equal(c.after, other.after)
    assert len(project.removed) == 12
    ports = list(project.ports)
    ports[0] = replace(ports[0], dut=False)
    ports[8] = replace(ports[8], dut=True)
    project.calculate(ports, (Target(100, 9),), False)
    assert {c.name: c.targets for c in project.channels} == {"VCORE": core, "VIO": (Target(100, 9),)}


def test_excluded_channel_preserves_original_and_never_exports(project, tmp_path):
    ref = next(iter(project.removed))
    settings = {"VCORE": ChannelSetting(False, (Target(195.1, 1),))}
    project.calculate(project.ports, (Target(50, 0.5),), True, settings=settings)
    core, io = project.channels
    assert project.active_channels == [io]
    assert not (core.met or core.eligible or core.suggested or core.removed or core.needs_search)
    assert not any(r.branches for r in core.rails)
    np.testing.assert_array_equal(core.before, core.after)
    with pytest.raises(ValueError):
        core.set_removed({ref})
    assert len(project.removed) == 1 and project.removed == io.removed
    output = tmp_path / "selected.spd"
    export_spd(project.board, project.removed, output)
    active = {c.ref: c.active for c in parse_spd(output).caps}
    assert {c.ref for c in project.board.caps if c.active != active[c.ref]} == io.removed
    project.compare(project.network, project.ports + (core.rails[0].port,))
    assert set(project.measured) == {"VIO"}
    html = report(project)
    assert "PI 조정 제외 · 원본 유지　VCORE" in html
    assert "195.1 MHz" not in html and "1% 최소화" not in html and "미포함" not in html
    project.calculate(project.ports, project.targets, True, settings={})
    assert all(c.enabled and c.targets == project.targets for c in project.channels)


def test_excluded_sites_do_not_determine_active_coverage(project):
    before = project.removed
    ports = tuple(
        replace(p, site="9") if p.channel == "VIO" and p.site == "0" else p for p in project.ports
    )
    project.calculate(ports, project.targets, False, settings={"VIO": ChannelSetting(False)})
    assert project.removed == before and not project.active_channels[0].reason
    incomplete = tuple(p for p in ports if p.channel == "VIO" or p.site == "0")
    with pytest.raises(ValueError, match="SITE"):
        project.calculate(incomplete, project.targets, False)
    assert project.removed == before


def test_zero_mean_on_excluded_channel_does_not_block_other_channels(project):
    project.network.z[:, [p.index for p in project.ports if p.channel == "VIO"]] = 0
    project.calculate(project.ports, project.targets, False, preview=True)
    assert project.preview and "평균" in project.channels[1].reason
    assert not project.removed and not any(c.met or c.needs_search for c in project.channels)
    with pytest.raises(ValueError, match="VIO.*평균"):
        project.calculate(project.ports, project.targets, False)
    assert project.preview and not project.removed
    project.calculate(project.ports, project.targets, False, settings={"VIO": ChannelSetting(False)})
    assert len(project.removed) == 10 and "평균" in project.channels[1].reason
    with pytest.raises(ValueError, match="VIO.*평균"):
        project.calculate(project.ports, project.targets, False, settings={})
    assert not project.channels[1].enabled


def test_partial_reanalysis_only_samples_matching_goals_and_errors_are_atomic(project):
    core = (Target(195.1, 1), Target(100, 9))
    settings = {"VCORE": ChannelSetting(targets=core)}
    project.calculate(project.ports, (Target(50, 4),), False, settings=settings)
    io = tuple(q for q in project.ports if q.channel == "VIO" and q.dut)
    ts = project.network
    narrow = replace(ts, hz=np.array([50e6]), z=sample(ts, [50e6]).T)
    project.compare(narrow, io)
    assert set(project.measured) == {"VIO"}
    assert not any("재해석 195.1" in w for w in project.issues())
    with pytest.raises(ValueError, match="VCORE.*범위"):
        project.compare(narrow, project.ports)
    for bad in ((), (Target(100, 5), Target(100, 1)), (Target(2000, 5),)):
        with pytest.raises(ValueError, match="VCORE"):
            project.calculate(
                project.ports, project.targets, True, settings={"VCORE": ChannelSetting(targets=bad)}
            )
    assert project.settings == settings and project.actual[0] is narrow
    project.compare(ts, project.ports)
    for c in project.channels:
        np.testing.assert_allclose(project.measured[c.name][0], c.before)
    project.channels[0].predicted[0] = 2.99
    project.measured["VCORE"][1][0] = 3
    assert any("VCORE · 195.1 MHz · 예상 충족 → 재해석 미달" in w for w in project.comparison_warnings)
    assert "<td>VCORE</td><td>100</td><td>9</td>" in report(project)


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


def test_gap_to_main_bank_includes_other_models_but_not_far_outlier(project):
    rail = _rail(project, 0, 1j, 0.1j, 5)
    near, *others = rail.caps
    bank = tuple(replace(c, distance=10 + c.distance) for c in others)
    isolated = replace(near, part="CAP_B")
    split = replace(rail, caps=(isolated, *bank))
    assert split.spread == 2
    assert abs(split.estimate({near.ref})) > abs(split.estimate({bank[-1].ref}))
    assert replace(rail, caps=(*bank, replace(isolated, distance=30))).spread == 0
    assert replace(rail, caps=(replace(isolated, distance=4.2), *bank)).spread == pytest.approx(1)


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
    ch = Channel("supply", (rail, fixed), (Target(100, 1),))
    assert ch.met and ch.needs_search
    recommend(ch, project.models)
    assert len(ch.removed) == count - 1
    assert ch.predicted[0] == pytest.approx(0)
    assert ch.met and not ch.increased_peak
    for limit in (3, 5):
        ordinary = Channel("supply", (rail, fixed), (Target(100, limit),))
        recommend(ordinary, project.models)
        assert not ordinary.removed
    equal = Channel("supply", (replace(rail, original=fixed.original), fixed), (Target(100, 1),))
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
    ch = Channel("supply", (rail, fixed), (Target(100, 1),))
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
    ch = Channel("supply", (a, b, fixed), (Target(100, 1), Target(50, 3), Target(200, 3)))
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
    ch = Channel("supply", (rail, fixed), (Target(100, 1),))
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


def test_missing_dut_nets_exclude_unselected_spd_nets(project):
    board = replace(project.board, unselected=frozenset({"VIO/0"}))
    subset = tuple(q for q in project.network.ports if q.net.startswith("VCORE/"))
    p = Project(board, replace(project.network, ports=subset))
    p.calculate(p.ports, project.targets, False)
    assert p.missing_net_count == 3
    assert "DUT NET 중 3개" in report(p)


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
    ch = Channel("supply", (r, other), (Target(100, 5),))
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
