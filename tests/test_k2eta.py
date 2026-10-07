"""Run: python -m unittest discover tests"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import k2eta  # noqa: E402

# This printer's gcode_arcs (Creality's chord-tolerance variant; see STATUS.md).
ARCS = {"resolution": 0.012, "max_mm_per_arc_segment": 1.0, "min_mm_per_arc_segment": 0.1}


def expand(lines, arcs=ARCS):
    """expand_arcs with a chosen arcs.json, so the test does not depend on the local file."""
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as f:
        json.dump(arcs, f)
        path = Path(f.name)
    try:
        with mock.patch.object(k2eta, "ARCS", path):
            return k2eta.expand_arcs(lines)
    finally:
        path.unlink()


def points(line):
    """{letter: value} of every word in a G-code line."""
    return {k.decode(): float(v) for k, v in k2eta.WORD.findall(line)}


class RetractionsTest(unittest.TestCase):
    def test_counts_only_retractions(self):
        lines = [b"G1 E-0.8 F2400", b"G1 E0.8 F2400", b"G1 X10 Y10 F3000",
                 b"G1 E-2 ; wipe", b"; G1 E-5"]
        self.assertEqual(k2eta.retractions(lines), 2)


class PausesTest(unittest.TestCase):
    def test_finds_all_forms(self):
        lines = [b"PAUSE", b"M600", b"m0", b"M400 U1", b"G1 X1 ; M600", b"G1 X2"]
        self.assertEqual(k2eta.pauses(lines), [0, 1, 2, 3])


class LayerLinesTest(unittest.TestCase):
    def test_creality_style(self):
        lines = [b";LAYER_CHANGE:0", b"G1 X1", b";LAYER_CHANGE:1"]
        self.assertEqual(k2eta.layer_lines(lines), [0, 2])


class FilamentChangesTest(unittest.TestCase):
    def test_windows_keyed_by_unloaded_slot(self):
        lines = [
            b"T0",                        # initial load
            b"; CP TOOLCHANGE START",     # change 1: slot 0 out...
            b"T2",                        # ...slot 2 in
            b"M8200 O1",
            b"; CP TOOLCHANGE START",     # change 2: slot 2 out
            b"T0",
            b"M8200 O2",
        ]
        self.assertEqual(k2eta.filament_changes(lines), [(1, 3, 0), (4, 6, 2)])

    def test_same_slot_and_missing_t_are_skipped(self):
        self.assertEqual(k2eta.filament_changes(
            [b"; CP TOOLCHANGE START", b"M8200 O1",          # no T seen yet
             b"T1", b"; CP TOOLCHANGE START", b"T1", b"M8200 O1"]),  # T1 -> T1
            [])


class ExpandArcsTest(unittest.TestCase):
    START = b"G1 X10 Y0 F1500"
    QUARTER = b"G3 X0 Y10 I-10 F1500 E1"   # (10,0) -> (0,10) around (0,0), CCW

    def quarter(self, *pre):
        out = expand([*pre, self.START, self.QUARTER])
        segs = out[len(pre) + 1:]
        self.assertTrue(all(s.startswith(b"G1 X") for s in segs))
        return segs

    def test_quarter_circle_geometry(self):
        segs = self.quarter()
        last = points(segs[-1])
        self.assertAlmostEqual(last["X"], 0.0, places=3)
        self.assertAlmostEqual(last["Y"], 10.0, places=3)
        angles = []
        for seg in segs:
            w = points(seg)
            self.assertAlmostEqual(math.hypot(w["X"], w["Y"]), 10.0, places=3)  # on the circle
            self.assertIn(b"F1500", seg)                                        # feed kept
            angles.append(math.atan2(w["Y"], w["X"]))
        steps = [b - a for a, b in zip(angles, angles[1:])]
        self.assertTrue(all(s > 0 for s in steps))                              # CCW, no backtracking
        self.assertLess(max(steps), 0.3)                                        # chord <= 1 mm

    def test_absolute_e_sums_to_target(self):
        segs = self.quarter()
        self.assertAlmostEqual(points(segs[-1])["E"], 1.0, places=4)
        self.assertGreater(points(segs[0])["E"], 0.0)

    def test_relative_e_steps(self):
        segs = self.quarter(b"M83")
        es = [points(seg)["E"] for seg in segs]
        self.assertAlmostEqual(min(es), max(es), places=4)   # same step every segment
        self.assertAlmostEqual(es[0] * len(es), 1.0, places=3)

    def test_arc_without_f_keeps_none(self):
        out = expand([b"G3 X0 Y10 I-10"])
        self.assertTrue(all(b"F" not in seg for seg in out))  # modal feed, not injected

    def test_helical_z_reaches_target(self):
        out = expand([b"G3 X0 Y10 Z2 I-10 F1500"])
        zs = [points(seg)["Z"] for seg in out]
        self.assertEqual(len(zs), len(out))
        self.assertAlmostEqual(zs[-1], 2.0, places=3)

    def test_full_circle_closes_on_start(self):
        out = expand([b"G1 X5 Y0 F1500", b"G2 I5"])           # full CW loop around (10,0)
        segs = out[1:]
        self.assertGreater(len(segs), 10)
        last = points(segs[-1])
        self.assertAlmostEqual(last["X"], 5.0, places=3)
        self.assertAlmostEqual(last["Y"], 0.0, places=3)
        for seg in segs:
            w = points(seg)
            self.assertAlmostEqual(math.hypot(w["X"] - 10.0, w["Y"]), 5.0, places=3)

    def test_plain_lines_pass_through(self):
        lines = [b"G1 X1 Y2 F3000 ; comment", b"M8200 O1"]
        self.assertEqual(expand(lines), lines)

    def test_stock_klipper_arcs_untouched(self):
        lines = [b"G2 I5"]
        self.assertIs(expand(lines, arcs={}), lines)


class HiddenTimeTest(unittest.TestCase):
    PROFILE = {"change_hidden": {"0": 60.0, "2": 70.0}, "retraction_hidden": 0.05}

    def test_known_slots_and_retractions(self):
        lines = [
            b"T0",
            b"; CP TOOLCHANGE START", b"T2", b"M8200 O1",   # 60 s, away from slot 0
            b"; CP TOOLCHANGE START", b"T0", b"M8200 O2",   # 70 s, away from slot 2
            b"G1 E-0.8 F2400", b"G1 E-0.8 F2400",
        ]
        self.assertEqual(k2eta.hidden_time(lines, self.PROFILE), (2, 130.0, 0.1))

    def test_unknown_slot_uses_mean(self):
        lines = [b"T5", b"; CP TOOLCHANGE START", b"T7", b"M8200 O1"]
        self.assertEqual(k2eta.hidden_time(lines, self.PROFILE), (1, 65.0, 0.0))


if __name__ == "__main__":
    unittest.main()
