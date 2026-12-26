import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pi_adjust.spd import export_spd, parse_spd


def synthetic_spd() -> bytes:
    return b"""Title synthetic board
* Node description lines
Node1!!1::VDD/0 X = 3mm Y = 4mm Layer = Signal$TOP
Node2!!2::GND X = 0mm Y = 0mm Layer = Signal$TOP
Node3!!1::VDD/0 X = 0mm Y = 0mm Layer = Signal$TOP
Node4!!1::VDD/1 X = 3mm Y = 4mm Layer = Signal$TOP
Node5!!1::VDD/0 X = 3mm Y = 4mm Layer = Signal$BOTTOM
Node6!!1::VDD/2 X = 3000um Y = 4000um Layer = Signal$TOP
Node7!!1::VDD/2 X = 1mm Y = 1mm Layer = Signal$TOP
Node8!!1::VDD/2 X = 3mm Y = 3mm Layer = Signal$TOP
* Circuit description lines
.PartialCkt CAP_TEST ExtNode = 1 2
* model comment
C1 1 2 1u
.EndPartialCkt
.Connect C1 CAP_TEST Checked = 1
1 $Package.Node1!!1::VDD/0
2 $Package.Node2!!2::GND
.EndC
.Connect C2 CAP_TEST Usage = 0b1000 Checked = 1
1 $Package.Node2!!2::GND
2 $Package.Node4!!1::VDD/1
.EndC
.Connect C3 CAP_TEST Usage = 0b111000 Checked = 1
1 $Package.Node1!!1::VDD/0
2 $Package.Node2!!2::GND
.EndC
.Connect C4 CAP_TEST Checked = 1
+ Usage = 0b1000
1 $Package.Node6!!1::VDD/2
2 $Package.Node2!!2::GND
.EndC
.Connect SITE0 DUT Usage = 0b1000
1 $Package.Node3!!1::VDD/0
.EndC
.Connect LGA LGA_ALL Usage = 0b1000
1 $Package.Node5!!1::VDD/0
.EndC
.Port
Port1::VDD/2
+ PositiveTerminal $Package.Node7!!1::VDD/2 $Package.Node8!!1::VDD/2
+ NegativeTerminal $Package.Node2!!2::GND
Port2::VDD/0 GenFromCktInstance="LGA" GenFromCktModel="LGA_ALL"
+ PositiveTerminal $Package.Node5!!1::VDD/0
+ NegativeTerminal $Package.Node2!!2::GND
.EndPort
* trailing binary comment: \xff\xfe
""".replace(b"\n", b"\r\n")


class SPDTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "input.spd"
        self.source.write_bytes(synthetic_spd())

    def test_models_polarity_same_net_distance_and_lga_exclusion(self):
        board = parse_spd(self.source)
        caps = {cap.ref: cap for cap in board.caps}
        self.assertEqual(set(caps), {"C1", "C2", "C3", "C4"})
        self.assertEqual(caps["C1"].distance, 5.0)
        self.assertIsNone(caps["C2"].distance)
        self.assertEqual((caps["C2"].x, caps["C2"].y), (3, 4))
        self.assertEqual((caps["C2"].gx, caps["C2"].gy), (0, 0))
        self.assertEqual(caps["C4"].distance, 1.0)
        self.assertEqual(board.pads["VDD/0"], ((0, 0),))
        self.assertEqual(len(board.pads["VDD/2"]), 2)
        self.assertFalse(caps["C3"].active)
        self.assertTrue(caps["C4"].active)
        self.assertTrue(all(cap.adjustable for cap in caps.values()))
        self.assertEqual(board.grounds, {"GND"})
        self.assertEqual(
            board.models["CAP_TEST"],
            ".PartialCkt CAP_TEST ExtNode = 1 2\r\n* model comment\r\nC1 1 2 1u\r\n.EndPartialCkt\r\n",
        )

    def test_unselected_net_is_independent_of_component_usage(self):
        data = synthetic_spd() + (
            b".NetList\n\t::Unselected\n\tVDD/0 Color = RED\n"
            b"\tVDD/1::Unselected Color = BLUE\n\tVDD/2::UnselectedOther\n"
            b"\tSIG::Unselected||DropShape\n.EndNetList\n"
        )
        self.source.write_bytes(data)
        board = parse_spd(self.source)
        self.assertEqual(board.unselected, {"VDD/1", "SIG"})
        self.assertTrue(next(c for c in board.caps if c.net == "VDD/1").active)
        out = self.root / "copy.spd"
        export_spd(board, {"C1"}, out)
        self.assertEqual(out.read_bytes().split(b".NetList")[1], data.split(b".NetList")[1])

    def test_export_only_changes_usage_bytes_including_continuation(self):
        original = self.source.read_bytes()
        board = parse_spd(self.source)
        destination = self.root / "output.spd"
        export_spd(board, {"C1", "C2", "C4"}, destination)
        expected = original.replace(
            b".Connect C1 CAP_TEST Checked = 1", b".Connect C1 CAP_TEST Checked = 1 Usage = 0b111000"
        )
        expected = expected.replace(b"C2 CAP_TEST Usage = 0b1000", b"C2 CAP_TEST Usage = 0b111000")
        expected = expected.replace(b"+ Usage = 0b1000", b"+ Usage = 0b111000")
        self.assertEqual(destination.read_bytes(), expected)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertTrue(all(not cap.active for cap in parse_spd(destination).caps))

    def test_unknown_malformed_and_duplicate_usage_are_not_adjustable(self):
        for attrs in [
            b"Usage = 0b1",
            b"Usage =",
            b"Usage = 0b1000 Usage = 0b111000",
            b'Usage = "0b1000"',
            b'Comment = "unterminated Usage = 0b1000',
            b"Usage = 0b1000 Usage",
            b"Usage = 0b1000 = bad",
            b"Other = Usage = 0b1000",
        ]:
            with self.subTest(attrs=attrs):
                self.source.write_bytes(
                    synthetic_spd().replace(
                        b".Connect C1 CAP_TEST Checked = 1", b".Connect C1 CAP_TEST " + attrs
                    )
                )
                board = parse_spd(self.source)
                cap = next(cap for cap in board.caps if cap.ref == "C1")
                self.assertFalse(cap.adjustable)
                with self.assertRaises(ValueError):
                    export_spd(board, {"C1"}, self.root / "blocked.spd")
                self.assertFalse((self.root / "blocked.spd").exists())

    def test_quoted_usage_text_does_not_change_automatic_state(self):
        self.source.write_bytes(
            synthetic_spd().replace(
                b"Checked = 1\r\n1 $Package.Node1",
                b'Comment = "Usage = 0b111000"\r\n1 $Package.Node1',
                1,
            )
        )
        board = parse_spd(self.source)
        self.assertTrue(board.caps[0].active)
        self.assertTrue(board.caps[0].adjustable)

    def test_duplicate_refs_models_and_nodes_are_rejected(self):
        cases = [
            synthetic_spd().replace(b".Connect C2", b".Connect C1"),
            synthetic_spd() + b".PartialCkt CAP_TEST ExtNode = 1 2\r\n.EndPartialCkt\r\n",
            synthetic_spd().replace(
                b"* Circuit description",
                b"Node1!!1::VDD/0 X = 1mm Y = 1mm Layer = TOP\r\n* Circuit description",
            ),
        ]
        for content in cases:
            with self.subTest(content=hashlib.sha256(content).hexdigest()):
                self.source.write_bytes(content)
                with self.assertRaises(ValueError):
                    parse_spd(self.source)

    def test_source_and_existing_destination_are_never_overwritten(self):
        board = parse_spd(self.source)
        original = self.source.read_bytes()
        destination = self.root / "existing.spd"
        destination.write_bytes(b"keep")
        for path in [destination, self.source]:
            with self.assertRaises(ValueError):
                export_spd(board, {"C1"}, path)
        self.assertEqual(destination.read_bytes(), b"keep")
        self.assertEqual(self.source.read_bytes(), original)

    def test_source_same_size_and_timestamp_modification_is_detected(self):
        board = parse_spd(self.source)
        stat = self.source.stat()
        self.source.write_bytes(self.source.read_bytes().replace(b"model comment", b"MODEL COMMENT"))
        os.utime(self.source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        destination = self.root / "output.spd"
        with self.assertRaises(ValueError):
            export_spd(board, {"C1"}, destination)
        self.assertFalse(destination.exists())

    def test_export_rejects_inactive_unknown_and_removes_failed_output(self):
        board = parse_spd(self.source)
        for selected in [{"C3"}, {"not_a_ref"}, ["C1", "C1"]]:
            with self.assertRaises(ValueError):
                export_spd(board, selected, self.root / "blocked.spd")
        destination = self.root / "failed.spd"
        with (
            patch("pi_adjust.spd.hashlib.file_digest", return_value=hashlib.sha256(b"incorrect")),
            self.assertRaises(ValueError),
        ):
            export_spd(board, {"C1"}, destination)
        self.assertFalse(destination.exists())

    def test_source_change_during_export_removes_partial_output(self):
        board = parse_spd(self.source)
        destination = self.root / "changed.spd"

        def change_source(_):
            with self.source.open("r+b") as source:
                source.seek(0)
                source.write(b"OTHER")

        with patch("pi_adjust.spd.os.fsync", side_effect=change_source), self.assertRaises(ValueError):
            export_spd(board, {"C1"}, destination)
        self.assertFalse(destination.exists())

    def test_empty_selection_copies_all_bytes_and_no_coordinate_unit_is_assumed(self):
        board = parse_spd(self.source)
        destination = self.root / "copy.spd"
        export_spd(board, set(), destination)
        self.assertEqual(destination.read_bytes(), self.source.read_bytes())
        self.source.write_bytes(synthetic_spd().replace(b"X = 3mm Y = 4mm", b"X = 3 Y = 4", 1))
        self.assertNotIn("C1", {cap.ref for cap in parse_spd(self.source).caps})

    def test_net_mismatch_non_ground_and_missing_coordinates_are_excluded(self):
        for old, new in [
            (b"Node1!!1::VDD/0 X", b"Node1!!1::OTHER X"),
            (b"Node2!!2::GND X", b"Node2!!2::SIGNAL X"),
            (b"X = 3mm Y = 4mm", b"X = 3unknown Y = 4mm"),
        ]:
            with self.subTest(new=new):
                self.source.write_bytes(synthetic_spd().replace(old, new, 1))
                board = parse_spd(self.source)
                self.assertNotIn("C1", {cap.ref for cap in board.caps})
                self.assertTrue(board.warnings)

    def test_non_two_terminal_and_unterminated_connections(self):
        self.source.write_bytes(
            synthetic_spd().replace(
                b"1 $Package.Node1!!1::VDD/0\r\n2",
                b"3 $Package.Node3!!1::VDD/0\r\n1 $Package.Node1!!1::VDD/0\r\n2",
                1,
            )
        )
        self.assertNotIn("C1", {cap.ref for cap in parse_spd(self.source).caps})
        self.source.write_bytes(synthetic_spd().replace(b".EndC\r\n", b"", 1))
        with self.assertRaises(ValueError):
            parse_spd(self.source)

    def test_terminals_keep_names_and_infer_dut_lga_or_unknown(self):
        entries = b"""PortActual::VDD/0
+ PositiveTerminal $Package.Node3!!1::VDD/0
PortName_SITE8_1::VDD/2
+ PositiveTerminal $Package.Node6!!1::VDD/2
PortMeta::VDD/2 GenFromCktModel="DUT"
+ PositiveTerminal $Package.Node6!!1::VDD/2
PortActualLGA::VDD/0
+ PositiveTerminal $Package.Node5!!1::VDD/0
PortAmbiguous::VDD/0
+ PositiveTerminal $Package.Node3!!1::VDD/0 $Package.Node5!!1::VDD/0
PortMultiNet
+ PositiveTerminal $Package.Node3!!1::VDD/0 $Package.Node4!!1::VDD/1
PortMissing
+ PositiveTerminal $Package.Node3!!1::VDD/0 $Package.Node999!!1::VDD/0
""".replace(b"\n", b"\r\n")
        self.source.write_bytes(synthetic_spd().replace(b".EndPort", entries + b".EndPort"))
        board = parse_spd(self.source)
        terminals = {terminal.name: terminal for terminal in board.terminals}
        self.assertEqual(terminals["PortActual::VDD/0"].side, "DUT")
        self.assertEqual(terminals["PortName_SITE8_1::VDD/2"].side, "DUT")
        self.assertEqual(terminals["PortMeta::VDD/2"].side, "DUT")
        self.assertEqual(terminals["PortActualLGA::VDD/0"].side, "LGA")
        self.assertEqual(terminals["PortAmbiguous::VDD/0"].side, "")
        self.assertEqual(terminals["Port1::VDD/2"].side, "")
        self.assertEqual(terminals["Port2::VDD/0"].side, "LGA")
        self.assertEqual(terminals["PortMeta::VDD/2"].net, "VDD/2")
        self.assertNotIn("PortMultiNet", terminals)
        self.assertNotIn("PortMissing", terminals)

    def test_port_directive_requires_a_boundary_and_names_are_unique(self):
        extra = b".PortConfiguration\r\nDoNotRead\r\n+ PositiveTerminal $Package.Node3!!1::VDD/0\r\n"
        self.source.write_bytes(synthetic_spd() + extra)
        self.assertEqual(len(parse_spd(self.source).terminals), 2)
        duplicate = b"Port1::VDD/2\r\n+ PositiveTerminal $Package.Node7!!1::VDD/2\r\n"
        self.source.write_bytes(synthetic_spd().replace(b".EndPort", duplicate + b".EndPort"))
        with self.assertRaises(ValueError):
            parse_spd(self.source)

    def test_directive_casing_does_not_hide_an_earlier_connection(self):
        content = synthetic_spd().replace(b".Connect C1", b".cOnNeCt C1")
        content = content.replace(b".PartialCkt", b".partialckt").replace(
            b".EndPartialCkt", b".endpartialckt"
        )
        self.source.write_bytes(content.replace(b".Port\r", b".port\r"))
        board = parse_spd(self.source)
        self.assertEqual(len(board.caps), 4)
        self.assertEqual(len(board.terminals), 2)


if __name__ == "__main__":
    unittest.main()
