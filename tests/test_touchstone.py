import tempfile
import unittest
from pathlib import Path

import numpy as np

from pi_adjust.touchstone import TouchstoneError, read_network


class TouchstoneTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def read(self, text, ports=1, extension=None):
        path = Path(self.directory.name) / (extension or f"synthetic.s{ports}p")
        path.write_text(text, encoding="utf-8")
        return read_network(path)

    @staticmethod
    def row(hz, s, representation="RI", two_port_order=True):
        if len(s) == 2 and two_port_order:
            s = s.T
        flat = s.ravel()
        if representation == "RI":
            pairs = np.column_stack((flat.real, flat.imag))
        else:
            magnitude = np.abs(flat)
            if representation == "DB":
                magnitude = 20 * np.log10(magnitude)
            pairs = np.column_stack((magnitude, np.angle(flat, deg=True)))
        return " ".join(map(str, [hz, *pairs.ravel()])) + "\n"

    def test_full_coupling_complex_diagonal_and_dc(self):
        expected = np.array([[2 + 1j, 0.4 - 0.2j], [0.3 + 0.1j, 4 - 2j]])
        s = (expected - 50 * np.eye(2)) @ np.linalg.inv(expected + 50 * np.eye(2))
        network = self.read("# Hz S RI R 50\n" + self.row(0, s) + self.row(100, s), 2)
        np.testing.assert_array_equal(network.hz, [0, 100])
        np.testing.assert_allclose(network.z, [expected.diagonal()] * 2, atol=1e-12)
        scalar_result = 50 * (1 + np.diag(s)) / (1 - np.diag(s))
        self.assertGreater(np.max(abs(scalar_result - expected.diagonal())), 0.001)

    def test_ri_ma_db_units_normalization_and_continuation(self):
        s = np.array([[0.1 + 0.2j, 0.03 - 0.02j], [0.04 + 0.01j, 0.2 - 0.1j]])
        expected = np.diag(25 * (np.eye(2) + s) @ np.linalg.inv(np.eye(2) - s))
        for representation in ["RI", "MA", "DB"]:
            with self.subTest(representation=representation):
                row = self.row(2, s, representation).split()
                text = (
                    f"# MHz S {representation} R 25\n"
                    + " ".join(row[:4])
                    + " ! continued\n"
                    + " ".join(row[4:])
                )
                network = self.read(text, 2)
                np.testing.assert_allclose(network.z[0], expected)
                np.testing.assert_array_equal(network.hz, [2e6])

    def test_metadata_and_lga(self):
        network = self.read(
            "!Generated from: X:\\private\\example.spd\n"
            "! Port1_SITE0_2::SUPPLY_A/0\n"
            "! Port 1 = SITE0-2 SUPPLY_A/0\n"
            "! Port[2] = LGA_SUPPLY/0\n"
            "# Hz S RI R 1\n0 0 0 0 0 0 0 0 0\n",
            2,
        )
        first, second = network.ports
        self.assertEqual(
            (first.index, first.net, first.site, first.channel), (0, "SUPPLY_A/0", "0", "SUPPLY_A")
        )
        self.assertTrue(first.dut)
        self.assertFalse(second.dut)
        self.assertEqual(network.source_spd, "example.spd")

    def test_common_site_suffixes_and_unknown_metadata(self):
        for name in ["SUPPLY/3", "SUPPLY_SITE3", "SUPPLY_S3", "SUPPLY[3]"]:
            with self.subTest(name=name):
                network = self.read(f"! Port[1] = {name}\n# Hz S RI R 1\n0 0 0\n")
                self.assertEqual((network.ports[0].site, network.ports[0].channel), ("3", "SUPPLY"))
        network = self.read("# Hz S RI R 1\n0 0 0\n")
        self.assertEqual(
            (network.ports[0].net, network.ports[0].site, network.ports[0].channel), ("", "", "")
        )

    def test_v2_references_full_and_triangular(self):
        s = np.array([[0.1 + 0.02j, 0.03j], [0.03j, 0.2 - 0.01j]])
        refs = np.array([25, 75])
        expected = (2 * np.linalg.inv(np.eye(2) - s).diagonal() - 1) * refs
        for matrix in ["Full", "Lower", "Upper"]:
            header = (
                "[Version] 2.0\n# Hz S RI R 50\n[Number of Ports] 2\n"
                "[Number of Frequencies] 1\n[Reference]\n25\n75\n"
                f"[Matrix Format] {matrix}\n[Two-Port Data Order] 12_21\n[Network Data]\n"
            )
            if matrix == "Full":
                row = self.row(1, s, two_port_order=False)
            else:
                indices = np.tril_indices(2) if matrix == "Lower" else np.triu_indices(2)
                vals = s[indices]
                row = " ".join(map(str, [1, *np.column_stack((vals.real, vals.imag)).ravel()])) + "\n"
            network = self.read(header + row + "[End]\n", 2, "synthetic.ts")
            np.testing.assert_allclose(network.z[0], expected)

    def test_many_ports_batched_and_sorted(self):
        for ports in [3, 44, 56, 112]:
            with self.subTest(ports=ports):
                s = np.full((ports, ports), 0.0001 + 0.00002j)
                np.fill_diagonal(s, 0.2 + 0.03j)
                network = self.read("# kHz S RI R 1\n" + self.row(2, s) + self.row(0, s), ports)
                expected = 2 * np.linalg.inv(np.eye(ports) - s).diagonal() - 1
                np.testing.assert_allclose(network.z, [expected] * 2)
                np.testing.assert_array_equal(network.hz, [0, 2000])
                self.assertTrue(network.warnings)

    def test_malformed_fails_instead_of_partial_read(self):
        cases = [
            "# Hz S RI R 50\n1 0\n",
            "# Hz S RI R 50\n1 0 0 extra\n",
            "# Hz S RI R 50\n1 0 0x\n",
            "# Hz S RI R 50\n1 nan 0\n",
            "# Hz S RI R -1\n1 0 0\n",
            "# Hz Y RI R 50\n1 0 0\n",
            "# Hz S RI R 50\n-1 0 0\n",
            "# Hz S RI R 50\n1 0 0\n1 0 0\n",
            "# Hz S RI R 50\n1 1 0\n",
            "# Hz S MA R 50\n1 -1 0\n",
            "[Version] 2.0\n[Number of Ports] 2\n[Network Data]\n1 0 0\n",
            "[Version] 2.0\n[Mixed-Mode Order] D1,2\n",
            "[Version] 2.0\n[Number of Frequencies] 2\n[Network Data]\n1 0 0\n[End]\n",
        ]
        for text in cases:
            with self.subTest(text=text), self.assertRaises(TouchstoneError):
                self.read(text)

    def test_near_singular_warns(self):
        s = np.diag([1 - 1e-14, 0.0])
        network = self.read("# Hz S RI R 1\n" + self.row(0, s), 2)
        self.assertTrue(any("특이" in warning for warning in network.warnings))
        scalar = self.read("# Hz S RI R 1\n0 0.99999999999999 0\n")
        self.assertTrue(scalar.warnings)

    def test_chunk_boundaries_and_matrix_batches(self):
        ports = 56
        s = np.full((ports, ports), 0.0001 + 0.00002j)
        np.fill_diagonal(s, 0.2 + 0.03j)
        text = "# Hz S RI R 1\n" + "".join(self.row(i, s) for i in range(64))
        self.assertGreater(len(text), 2 * 1024 * 1024)
        network = self.read(text, ports)
        expected = 2 * np.linalg.inv(np.eye(ports) - s).diagonal() - 1
        np.testing.assert_allclose(network.z, np.broadcast_to(expected, (64, ports)))
        np.testing.assert_array_equal(network.hz, np.arange(64))

    def test_subset_metadata_and_information(self):
        network = self.read(
            "! Port45_SITE0::SUPPLY_A/0\n! Port 1 = SITE0-2 SUPPLY_A/0\n"
            "[Version] 2.0\n# Hz S RI R 1\n[Number of Ports] 1\n"
            "[Begin Information]\n[Arbitrary application text]\n[End Information]\n"
            "[Network Data]\n0 0 0\n[Noise Data]\nignored noise\n[End]\n"
        )
        self.assertEqual(network.ports[0].net, "SUPPLY_A/0")
        self.assertEqual(len(network.warnings), 2)

    def test_fortran_exponents_and_default_options(self):
        network = self.read("# Hz S RI\n0D0 0D0 0d0\n")
        np.testing.assert_array_equal(network.z, [[50 + 0j]])


if __name__ == "__main__":
    unittest.main()
