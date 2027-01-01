"""Where a finished main sequence is cut into stretches of the day."""
from fractions import Fraction
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from export.sections import MAX_SECTIONS, time_sections

FPS = Fraction(25)
DAY = 1_797_900_000.


def day(*rows):
    """rows: (id, first frame, seconds long, clock in minutes or None)"""
    clips = [(k, at, at + round(length * FPS)) for k, at, length, _ in rows]
    return clips, {k: DAY + 60 * t for k, _, _, t in rows if t is not None}


class SectionTests(unittest.TestCase):
    def cut(self, *rows, gap=30):
        clips, clocks = day(*rows)
        return [(r['startFrame'], r['endFrame'], r['clips']) for r in time_sections(clips, clocks, FPS, gap * 60)]

    def test_cut_where_every_camera_rested(self):
        self.assertEqual([(0, 1600, 2), (1600, 2100, 1)],
                         self.cut(('a', 0, 60, 0), ('b', 100, 60, .1), ('c', 1600, 20, 45)))

    def test_one_camera_still_rolling_means_no_cut(self):
        self.assertEqual([], self.cut(('a', 0, 60, 0), ('b', 100, 3000, 0), ('c', 1600, 20, 45)))

    def test_short_rest_is_no_cut(self):
        self.assertEqual([], self.cut(('a', 0, 60, 0), ('c', 1600, 20, 29)))
        self.assertEqual(2, len(self.cut(('a', 0, 60, 0), ('c', 1600, 20, 29), gap=20)))

    def test_clip_without_a_clock_stays_with_the_ones_before(self):
        self.assertEqual([(0, 2000, 2), (2000, 2500, 1)],
                         self.cut(('a', 0, 60, 0), ('x', 1500, 20, None), ('c', 2000, 20, 45)))
        self.assertEqual([], self.cut(('x', 0, 60, None), ('y', 1500, 20, None)))

    def test_a_clip_overlapping_the_rest_is_never_cut_through(self):
        self.assertEqual([], self.cut(('a', 0, 60, 0), ('x', 1000, 60, None), ('c', 2000, 20, 45)))

    def test_too_many_rests_keep_the_longest(self):
        rows = [(n, n * 100, 2, n * 40 + (500 if n == 70 else 0) * (n >= 70)) for n in range(450)]
        rows = [(n, at, s, t if n < 70 else n * 40 + 500) for n, at, s, t in rows]
        got = self.cut(*rows)
        self.assertEqual(MAX_SECTIONS, len(got))
        self.assertIn(7000, [r[0] for r in got])
        self.assertEqual(450, sum(r[2] for r in got))

    def test_rest_and_times_are_reported(self):
        clips, clocks = day(('a', 0, 60, 0), ('x', 1500, 2, None), ('c', 1600, 20, 45))
        one, two = time_sections(clips, clocks, FPS)
        self.assertEqual((None, DAY, DAY + 60, 1), tuple(one[k] for k in ('rest', 'first', 'last', 'unclocked')))
        self.assertEqual((44 * 60, DAY + 2700, DAY + 2720, 0), tuple(two[k] for k in ('rest', 'first', 'last', 'unclocked')))


if __name__ == '__main__':
    unittest.main()
