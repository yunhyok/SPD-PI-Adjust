import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from pi_adjust.artwork import read_artwork


class ArtworkTests(unittest.TestCase):
    def read(self, text, nets=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.spd"
            original = text.encode("utf-8")
            path.write_bytes(original)
            result = read_artwork(path, nets if nets is not None else {"PWR/0"})
            self.assertEqual(path.read_bytes(), original)
            return result

    def test_selected_polygons_holes_circles_and_signal_layers(self):
        result = self.read("""
.Shape Signal$L3(PWR)pkgshape
Polygon1::PWR/0+ 0mm 0mm 2mm 0mm
+ 2mm 1mm 0mm 1mm
Polygon2::PWR/0- DoglegHole_A Sub-element 0.2mm 0.2mm 0.4mm 0.2mm 0.3mm 0.4mm
Circle3::PWR/0- ViaHole_A Sub-element 1mm 0.5mm 0.1mm
Polygon4::PWR/1+ 0mm 0mm 3mm 0mm 0mm 3mm
.EndShape
.Shape Dielectric$core
Polygon5::PWR/0+ 0mm 0mm 3mm 0mm 0mm 3mm
.EndShape
""")
        self.assertEqual(len(result.shapes), 3)
        polygon, hole, circle = result.shapes
        self.assertEqual((polygon.net, polygon.layer, polygon.kind), ("PWR/0", "L3(PWR)", "polygon"))
        np.testing.assert_array_equal(polygon.points, [[0, 0], [2, 0], [2, 1], [0, 1]])
        self.assertFalse(polygon.points.flags.writeable)
        self.assertTrue(hole.negative)
        self.assertEqual(circle.kind, "circle")
        self.assertEqual(circle.width, 0.2)
        self.assertEqual(circle.points.shape, (1, 2))
        self.assertEqual(len(result.warnings), 1)

    def test_straight_traces_explicit_and_default_width(self):
        result = self.read("""
Signal$TOP Width = 40u Material = COPPER
Node1::PWR/0 X = 1mm Y = 2mm Layer = Signal$TOP
Node2::PWR/0 X = 3mm Y = 4mm Layer = Signal$TOP
Node3::PWR/0 X = 3mm Y = 4mm Layer = Signal$BOTTOM
Node4::PWR/1 X = 3mm Y = 4mm Layer = Signal$TOP
Trace1::PWR/0 StartingNode = Node1::PWR/0 EndingNode = Node2::PWR/0 Width = 2mil
Trace2::PWR/0 StartingNode = Node2::PWR/0 EndingNode = Node1::PWR/0
Trace3::PWR/0 StartingNode = Node1::PWR/0 EndingNode = Node3::PWR/0 Width = 0.1mm
Trace4::PWR/1 StartingNode = Node4::PWR/1 EndingNode = Node4::PWR/1 Width = 0.1mm
""")
        self.assertEqual(len(result.shapes), 2)
        first, second = result.shapes
        self.assertEqual((first.kind, first.layer), ("trace", "TOP"))
        self.assertAlmostEqual(first.width, 0.0508)
        self.assertAlmostEqual(second.width, 0.04)
        np.testing.assert_array_equal(first.points, [[1, 2], [3, 4]])
        self.assertTrue(any("서로 다른 층" in warning for warning in result.warnings))

    def test_older_shape_classification_tags(self):
        for tag in ("SmallHole_A Sub-element", "PadShape", "DoglegHole_A Sub-element"):
            with self.subTest(tag=tag):
                result = self.read(
                    f".Shape Signal$TOPpkgshape\nCircle1::PWR/0- {tag} 1mm 2mm 0.1mm\n.EndShape\n"
                )
                self.assertEqual(len(result.shapes), 1)
                self.assertEqual(len(result.warnings), 1)

    def test_bad_geometry_is_skipped_without_corrupting_next_shape(self):
        result = self.read("""
.Shape Signal$TOPpkgshape
Polygon1::PWR/0+ 0mm 0mm 1mm 0mm 1mm
Polygon2::PWR/0+ 0mm 0mm 1mm 0mm
+ invalid 1mm
Circle3::PWR/0+ 0mm 0mm -1mm
Polygon4::PWR/0+ 0mm 0mm 1e999mm 0mm 0mm 1mm
Polygon5::PWR/0+ 0 0 1 0 0 1
Box6::PWR/0+ 0mm 0mm 1mm 1mm
Polygon7::PWR/0+ 0cm 0cm 1000um 0mm 0mm 0.001m
.EndShape
""")
        self.assertEqual(len(result.shapes), 1)
        np.testing.assert_array_equal(result.shapes[0].points, [[0, 0], [1, 0], [0, 1]])
        self.assertTrue(any("좌표·단위" in warning for warning in result.warnings))
        self.assertTrue(any("지원하지 않는 도형" in warning for warning in result.warnings))

    def test_shape_and_point_budgets_warn(self):
        text = (
            ".Shape Signal$TOPpkgshape\n"
            + "Polygon1::PWR/0+ 0mm 0mm 1mm 0mm 0mm 1mm\n" * 3
            + ".EndShape\n"
        )
        for limit in ({"MAX_SHAPES": 1}, {"MAX_POINTS": 3}):
            with self.subTest(limit=limit), patch.multiple("pi_adjust.artwork", **limit):
                result = self.read(text)
                self.assertEqual(len(result.shapes), 1)
                self.assertTrue(any("표시 도형·좌표 수 상한" in warning for warning in result.warnings))

    def test_polygon_node_and_line_limits(self):
        with patch("pi_adjust.artwork.MAX_POLYGON_POINTS", 3):
            result = self.read(
                ".Shape Signal$TOPpkgshape\nPolygon1::PWR/0+ 0mm 0mm 1mm 0mm 1mm 1mm\n+ 0mm 1mm\n.EndShape\n"
            )
            self.assertFalse(result.shapes)
            self.assertTrue(any("폴리곤" in warning for warning in result.warnings))
        with patch("pi_adjust.artwork.MAX_NODES", 1):
            result = self.read(
                "Node1::PWR/0 X = 0mm Y = 0mm Layer = Signal$TOP\nNode2::PWR/0 X = 1mm Y = 1mm Layer = Signal$TOP\nTrace1::PWR/0 StartingNode = Node1::PWR/0 EndingNode = Node2::PWR/0 Width = 1mm\n"
            )
            self.assertTrue(any("노드 수 상한" in warning for warning in result.warnings))
        with patch("pi_adjust.artwork.MAX_LINE_BYTES", 64):
            result = self.read(
                ".Shape Signal$TOPpkgshape\nPolygon1::PWR/0+ " + "0mm " * 100 + "\n.EndShape\n"
            )
            self.assertFalse(result.shapes)
            self.assertTrue(any("긴 SPD 행" in warning for warning in result.warnings))

    def test_incomplete_block_and_input_limits_do_not_emit_partial_polygon(self):
        text = (
            ".Shape Signal$TOPpkgshape\nPolygon1::PWR/0+ 0mm 0mm 1mm 0mm 0mm 1mm\n+ 1mm 1mm\n.EndShape\n"
        )
        for limit in ({"MAX_LINES": 2}, {"MAX_FILE_BYTES": 70}):
            with self.subTest(limit=limit), patch.multiple("pi_adjust.artwork", **limit):
                result = self.read(text)
                self.assertFalse(result.shapes)
                self.assertTrue(any("입력 크기" in warning for warning in result.warnings))
        result = self.read(text.replace(".EndShape", ""))
        self.assertFalse(result.shapes)
        self.assertTrue(any("완료되지 않은" in warning for warning in result.warnings))

    def test_no_selection_does_not_open_file_and_missing_input_propagates(self):
        self.assertFalse(read_artwork(Path("missing.spd"), set()).shapes)
        with self.assertRaises(FileNotFoundError):
            read_artwork(Path("missing.spd"), {"PWR/0"})


if __name__ == "__main__":
    unittest.main()
