"""Board context for the layout view, in the record syntax SPD Report Generator reads."""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

import pi_adjust.spd as spd
from pi_adjust.placement import MAX_RECORD_BYTES, surface
from pi_adjust.spd import export_spd, parse_spd
from pi_adjust.views import LayoutView

ROOT = Path(__file__).parents[1]


def flat(points):
    return pytest.approx([value for point in points for value in point])


BOARD = """Title synthetic placement sample
* Node description lines
Node1!!1::VDD/0 X = 10mm Y = 20mm Layer = Signal$TOP PadStack = RECT AbsoluteRotation = 90
Node2!!2::GND X = 12mm Y = 20mm Layer = Signal$TOP PadStack = ROUND
Node3!!1::VDD/0 X = 5mm Y = 7mm Layer = Signal$BOTTOM PadStack = POLY
Node4!!2::GND X = 6mm Y = 7mm Layer = Signal$INNER PadStack = ROUND
Node5!!1::VDD/0 X = 0mm Y = 0mm Layer = Signal$TOP
+ PadStack = ROUND
Node6!!2::GND X = 0mm Y = 1mm Layer = Signal$TOP PadStack = CUSTOM
Node7!!3::SENSE X = 30mm Y = 30mm Layer = Signal$TOP PadStack = MISSING
Node8!!3::SENSE X = 32mm Y = 31mm Layer = Signal$TOP
Node9!!1::UNUSED X = 900mm Y = 900mm Layer = Signal$TOP PadStack = ROUND
* Trace description lines
.PadStackDef RECT
.PadDef Signal$TOP
Regular Box 2mm 1mm offSetX = 1mm offSetY = 0mm
Anti Box 200mm 200mm
.EndPadDef
.PadDef Signal$BOTTOM
Regular Square 1mm
.EndPadDef
.EndPadStackDef
.PadStackDef ROUND
.PadDef DefaultLibLayer
Regular Circle 0.25mm
Anti Polygon -10mm -10mm 10mm -10mm
+ 0mm 10mm
.EndPadDef
.EndPadStackDef
.PadStackDef POLY
.PadDef Signal$BOTTOM
Regular Polygon -1mm -1mm 1mm -1mm
+ 0mm 1mm
.EndPadDef
.EndPadStackDef
.PadStackDef CUSTOM
.PadDef Signal$TOP
Regular VendorShape proprietary=token
.EndPadDef
.EndPadStackDef
* Circuit description lines
.PartialCkt CAP_TEST ExtNode = 1 2
C1 1 2 1u
.EndPartialCkt
.Part CAP_TEST Outline = 1mm 0.5mm
.Part SOCKET Height = 1mm
+ Outline = -2mm 1mm -1mm 1mm -1mm 2mm 1mm 2mm Tags = synthetic
.Part BROKEN Outline = 3 2
.Connect C1 CAP_TEST
1 $Package.Node1!!1::VDD/0
2 $Package.Node2!!2::GND
.EndC
.Component C1 11mm 20mm Rotation = 90 StartLayer = Signal$TOP AttachLayer = TopAir
.Connect C2 CAP_TEST Usage = 0b111000
1 $Package.Node3!!1::VDD/0
2 $Package.Node4!!2::GND
.EndC
.Component C2 "" "" StartLayer = Signal$BOTTOM AttachLayer = BottomAir
.Connect SITE0 DUT
1 $Package.Node5!!1::VDD/0
2 $Package.Node6!!2::GND
.EndC
.Connect J1 SOCKET
1 $Package.Node7!!3::SENSE
2 $Package.Node8!!3::SENSE
3 $Package.Node404!!3::SENSE
.EndC
.Component J1 40mm 40mm StartLayer = Signal$TOP AttachLayer = TopAir
.Connect U9 BROKEN
1 $Package.Node8!!3::SENSE
.EndC
.Component U9 1 2 StartLayer = Signal$TOP AttachLayer = TopAir
.Port
Port1_SITE0::VDD/0 GenFromCktInstance="SITE0" GenFromCktModel="DUT"
+ PositiveTerminal $Package.Node5!!1::VDD/0
+ NegativeTerminal $Package.Node6!!2::GND
.EndPort
"""


@pytest.fixture
def board(tmp_path):
    path = tmp_path / "placement.spd"
    path.write_bytes(BOARD.encode())
    return parse_spd(path)


def test_parts_pads_bodies_and_faces(board):
    parts = {part.ref: part for part in board.parts}
    assert [(p.ref, p.kind, p.side) for p in board.parts] == [
        ("C1", "cap", "Top"),
        ("C2", "cap", "Bottom"),
        ("SITE0", "dut", "Top"),
        ("J1", "part", "Top"),
        ("U9", "part", "Top"),
    ]
    # A padstack with both faces shows on both; the offset turns with the pin.
    top, bottom, round_ = parts["C1"].pads
    assert (top.x, top.y, top.side) == (10, 20, "Top") and (top.dx, top.dy) == pytest.approx((0, 1))
    assert flat(top.points) == [10.5, 20, 10.5, 22, 9.5, 22, 9.5, 20]
    assert (bottom.x, bottom.y, bottom.side, bottom.dx, bottom.dy) == (10, 20, "Bottom", 0, 0)
    assert (round_.x, round_.y, round_.side, round_.diameter, round_.points) == (12, 20, "Top", 0.5, ())
    assert flat(parts["C1"].outline) == [11.25, 19.5, 11.25, 20.5, 10.75, 20.5, 10.75, 19.5]
    # No coordinates on the placement line: the face is still known, a body is not drawn.
    poly, inner = parts["C2"].pads
    assert parts["C2"].outline == () and poly.side == "Bottom" and len(poly.points) == 3
    assert (inner.side, inner.diameter) == ("", 0.5)
    # A continued node line, and a shape this reader does not know: the pin stays as a dot.
    lib, custom = parts["SITE0"].pads
    assert lib.diameter == 0.5 and (custom.diameter, custom.points) == (0.0, ())
    assert parts["J1"].outline == ((38, 41), (39, 41), (39, 42), (41, 42))
    assert len(parts["J1"].pads) == 2 and parts["J1"].pads[1].net == "SENSE"
    assert parts["U9"].outline == ()
    assert board.layout_notes == (
        "패드 형상 정의가 없어 점으로 표시한 핀: 4개",
        "좌표를 확인할 수 없어 표시하지 않은 핀: 1개",
        "지원하지 않는 형상이어서 그리지 않은 패드 정의: 1개",
        "읽을 수 없어 건너뛴 부품 배치·외형·패드스택 기록: 2개",
    )


def test_layer_faces_follow_attach_layer_and_names(tmp_path):
    assert (surface("Signal$TOP"), surface("signal$bottom"), surface("Signal$L2")) == ("Top", "Bottom", "")
    text = BOARD.replace("Signal$TOP", "Signal$L1").replace("Signal$BOTTOM", "Signal$L8")
    path = tmp_path / "named.spd"
    path.write_bytes(text.encode())
    sides = {part.ref: part.side for part in parse_spd(path).parts}
    assert sides == {"C1": "Top", "C2": "Bottom", "SITE0": "Top", "J1": "Top", "U9": "Top"}
    # Without any placement record nothing says which layer is a face.
    bare = "\n".join(line for line in text.split("\n") if not line.startswith(".Component"))
    path.write_bytes(bare.encode())
    assert {part.side for part in parse_spd(path).parts} == {""}


def test_context_never_changes_the_analysis_or_the_export(board, tmp_path, monkeypatch):
    plain = "\n".join(
        line.split(" PadStack")[0]
        for line in BOARD.split("\n")
        if not line.startswith((".Component", ".Part", "+ PadStack"))
    )
    path = tmp_path / "plain.spd"
    path.write_bytes(plain.encode())
    without = parse_spd(path)
    assert without.caps == board.caps and without.pads == board.pads
    assert without.terminals == board.terminals and without.warnings == board.warnings
    assert len(without.parts) == len(board.parts) and not any(part.outline for part in without.parts)
    target = tmp_path / "out.spd"
    export_spd(board, {"C1"}, target)
    before, after = board.path.read_bytes(), target.read_bytes()
    assert after == before.replace(b".Connect C1 CAP_TEST", b".Connect C1 CAP_TEST Usage = 0b111000")

    def broken(*_):
        raise RuntimeError("unexpected record")

    monkeypatch.setattr(spd, "read_parts", broken)
    failed = parse_spd(board.path)
    assert failed.caps == board.caps and failed.parts == ()
    assert failed.layout_notes == ("주변 부품 정보를 읽지 못해 표시하지 않습니다 (RuntimeError).",)


def test_oversized_and_malformed_records_are_skipped(tmp_path):
    text = BOARD.replace(
        ".Part CAP_TEST Outline = 1mm 0.5mm",
        ".Part CAP_TEST Outline = 1mm 0.5mm " + "x" * (MAX_RECORD_BYTES + 1),
    ).replace(".Component J1 40mm 40mm", ".Component J1 40mm nan")
    path = tmp_path / "odd.spd"
    path.write_bytes(text.encode() + b".PadStackDef OPEN\n.PadDef Signal$TOP\nRegular Circle 1mm\n")
    parts = {part.ref: part for part in parse_spd(path).parts}
    assert parts["C1"].outline == () and parts["J1"].outline == ()
    assert len(parts["C1"].pads) == 3


def test_through_pin_and_unknown_faces_stay_in_view(board):
    app = QApplication.instance() or QApplication([])
    rail = SimpleNamespace(port=SimpleNamespace(site="0", net="VDD/0"), caps=list(board.caps))
    view = LayoutView()
    view.resize(600, 400)
    view.set_data(board, SimpleNamespace(rails=[rail], removed=set()))
    # C1's first pin has a pad on both faces; C2 sits on the bottom face.
    assert view.landed[10.0, 20.0] == {"Top", "Bottom"} and view.facing == {"C1": "Top", "C2": "Bottom"}
    c1, c2 = board.caps
    assert view.shows_cap(c1) and view.shows_cap(c2)
    view.set_face("Top")
    assert view.shows_cap(c1) and not view.shows_cap(c2) and not view.grab().isNull()
    view.focus_ref("C2")
    assert view.side == "Bottom" and view.shows_cap(c2) and not view.shows_cap(c1)
    view.set_face("Bottom", True)
    assert not view.grab().isNull()
    app.processEvents()


def test_demo_board_and_layout_view():
    app = QApplication.instance() or QApplication([])
    board = parse_spd(ROOT / "examples/demo.spd")
    kinds = [part.kind for part in board.parts]
    assert (kinds.count("cap"), kinds.count("dut"), kinds.count("lga"), kinds.count("part")) == (80, 4, 1, 1)
    assert board.layout_notes == () and all(part.outline for part in board.parts)
    rails = [
        SimpleNamespace(port=SimpleNamespace(site=str(i), net=f"VCORE/{i}"), caps=[c for c in board.caps if c.net == f"VCORE/{i}"])
        for i in range(4)
    ]
    channel = SimpleNamespace(rails=rails, removed=set())
    view = LayoutView()
    view.resize(900, 500)
    view.set_data(board, channel)
    assert view.has_faces and len(view.caps) == 40
    # The whole board is framed, not just the decaps of the channel.
    assert view.bounds.contains(view.extent) and view.extent.width() == pytest.approx(24)
    lga = next(part for part in board.parts if part.kind == "lga")
    between = QPointF(0.2, 5.0)  # inside the land grid, clear of every smaller part
    point = view.transform().map(between)
    assert view.part_at(point) is lga
    assert all(view.landed[pad.x(), pad.y()] == {"Top"} for pad, _ in view.pads) and len(view.pads) == 4
    cap = view.caps[0][0]
    body = view.bodies[cap.ref][0].boundingRect().center()
    assert view.hit(view.transform().map(body)) is cap
    other = next(part for part in board.parts if part.kind == "cap" and part.ref not in view.shown)
    assert view.part_at(view.transform().map(QPointF(*other.outline[0]) + QPointF(0.1, 0.1))) is other
    view.set_face("Bottom", True)
    assert view.mirror and view.part_at(view.transform().map(between)) is lga
    assert view.transform().map(QPointF(5, 0)).x() < view.transform().map(QPointF(-5, 0)).x()
    assert view.hit(view.transform().map(QPointF(cap.x, cap.y))) is None
    faces = []
    view.faced.connect(faces.append)
    view.focus_ref(cap.ref, True)
    assert faces == ["Top"] and view.side == "Top" and not view.mirror
    assert view.hit(view.transform().map(QPointF(cap.x, cap.y))) is cap
    view.set_face("")
    whole = view.bounds
    view.set_data(board, channel, "0")
    assert view.bounds.width() < whole.width() / 2 and len(view.caps) == 10
    view.set_context(False)
    assert view.part_at(point) is None and not view.grab().isNull()
    view.set_context(True)
    view.fit(False)
    assert view.bounds == whole and not view.grab().isNull()
    app.processEvents()
