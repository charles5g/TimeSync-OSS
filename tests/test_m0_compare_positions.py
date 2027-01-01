from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest


spec = spec_from_file_location(
    "compare_positions", Path(__file__).resolve().parents[1] / "packaging/compare_positions.py",
)
comparison = module_from_spec(spec)
spec.loader.exec_module(comparison)


class ComparePositionsTests(unittest.TestCase):
    def setUp(self):
        self.truth = comparison.fixture_starts({
            "fps": "60000/1001", "starts_seconds": {"C0001.MP4": "25"},
        })
        self.mac = {mode: [[0, "video", 1, "C0001.MP4", "1499", "1509", "0", "10"]]
                    for mode in comparison.MODES}
        self.windows = deepcopy(self.mac)

    def move(self, platform, start, mode="build"):
        platform[mode][0][4:6] = [str(start), str(start + 10)]

    def test_fixture_truth_keeps_fractional_frame(self):
        self.assertEqual(str(self.truth["C0001.MP4"]), "1500000/1001")
        self.move(self.windows, 1498)
        result = comparison.compare(self.mac, self.windows, self.truth)
        self.assertEqual(result["build"]["shifted_rows"], 1)
        self.assertEqual(result["build"]["max_truth_error_frames"], "502/1001")

    def test_exactly_one_frame_from_truth_and_between_platforms_passes(self):
        truth = self.truth["C0001.MP4"]
        self.move(self.mac, truth)
        self.move(self.windows, truth + 1)
        self.assertEqual(comparison.compare(self.mac, self.windows, self.truth)["build"]["max_platform_frames"], "1")

    def test_more_than_one_frame_between_platforms_fails(self):
        truth = self.truth["C0001.MP4"]
        self.move(self.mac, truth - comparison.Fraction("0.6"))
        self.move(self.windows, truth + comparison.Fraction("0.6"))
        with self.assertRaisesRegex(ValueError, "platform delta=6/5"):
            comparison.compare(self.mac, self.windows, self.truth)

    def test_matching_but_equally_shifted_platforms_fail(self):
        self.move(self.mac, 1500)
        self.move(self.windows, 1500)
        with self.assertRaisesRegex(ValueError, "platform delta=0"):
            comparison.compare(self.mac, self.windows, self.truth)

    def test_missing_truth_fails_even_for_equal_rows(self):
        with self.assertRaisesRegex(ValueError, "missing fixture truth"):
            comparison.compare(self.mac, self.windows, {})

    def test_structure_and_edited_mode_remain_exact(self):
        for field, value in ((0, 9), (1, "audio"), (2, 3), (3, "B0001.MP4"),
                             (5, "1510"), (6, "1"), (7, "11")):
            with self.subTest(field=field):
                changed = deepcopy(self.windows)
                changed["build"][0][field] = value
                with self.assertRaises(ValueError):
                    comparison.compare(self.mac, changed, self.truth)
        self.move(self.windows, 1498, "chronology")
        with self.assertRaisesRegex(ValueError, "edited timeline differs"):
            comparison.compare(self.mac, self.windows, self.truth)

    def test_different_clip_counts_fail(self):
        self.windows["build"].append(self.windows["build"][0])
        with self.assertRaisesRegex(ValueError, "clip counts differ"):
            comparison.compare(self.mac, self.windows, self.truth)
