"""Dense re-measurement of weak single edges (synthetic audio, no real footage)."""
import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path

import numpy as np

from engine import dense_retest as DR
from engine.graph_solve import AudioEdge, TICKS_PER_SECOND, solve
from engine.time_first import PcmCache, SupplementStats
from export.manual_timeline import media_info
from tests import synth_media as S

FPS = Fraction(60000, 1001)
FRAME = float(1 / FPS)


def row_for(path, camera):
    info = media_info(path)
    return dict(id=path.name, name=path.name, kind='video', camera=camera, path=path, info=info,
                span=round(info['seconds'] * FPS), trim_seconds=0., capture=None)


def weak_edge(a, b, offset_seconds, *, ncc=.10, windows=3, method='fullspan-refined'):
    seconds = 30
    return AudioEdge(a, b, round(offset_seconds * TICKS_PER_SECOND), ((0, seconds * TICKS_PER_SECOND),),
                     ncc, windows, method, True, 5., float(seconds))


class DenseRetestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        scene = S.speechlike(120, 21)
        (root / 'A').mkdir()
        (root / 'B').mkdir()
        # Pair 1: B hears all of A's overlap, 12.5 s later.
        S.make_mp4(root / 'A/A0001.MP4', S.degrade(scene[:70 * S.RATE], 1, gain=.5), creation=S.EPOCH)
        S.make_mp4(root / 'B/B0001.MP4', S.degrade(scene[round(12.5 * S.RATE):round(82.5 * S.RATE)], 2, gain=.3, noise=.08),
                   creation=S.EPOCH)
        # Pair 2: only 5 s of sound is common, everything else is unrelated.
        other_a, other_b = S.speechlike(70, 31), S.speechlike(70, 32)
        common = scene[30 * S.RATE:35 * S.RATE]
        a = other_a.copy(); a[40 * S.RATE:45 * S.RATE] = common
        b = other_b.copy(); b[20 * S.RATE:25 * S.RATE] = common      # b is 20 s earlier on the common stretch
        S.make_mp4(root / 'A/A0002.MP4', S.degrade(a, 3, gain=.5), creation=S.EPOCH)
        S.make_mp4(root / 'B/B0002.MP4', S.degrade(b, 4, gain=.4), creation=S.EPOCH)
        # Pair 3: the same 30 s phrase looped (a repeated chorus).
        loop = np.tile(S.speechlike(30, 41), 3)
        S.make_mp4(root / 'A/A0003.MP4', S.degrade(loop[:80 * S.RATE], 5, gain=.5), creation=S.EPOCH)
        S.make_mp4(root / 'B/B0003.MP4', S.degrade(loop[10 * S.RATE:90 * S.RATE], 6, gain=.4), creation=S.EPOCH)
        cls.rows = {p.name: row_for(p, p.parent.name) for p in sorted(root.glob('*/*.MP4'))}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_retest(self, a, b, claimed):
        rows = {k: self.rows[k] for k in (a, b)}
        edge = weak_edge(a, b, claimed)
        before = solve(list(rows.values()), [edge], FPS)
        self.assertEqual(['strong-single'], [u.grade for u in before.used])        # weak, alone, accepted as is
        stats, cache = DR.RetestStats(), PcmCache(SupplementStats())
        refined = DR.retest_weak_edges(before, [edge], rows, FPS, cache, stats)
        return refined, stats, solve(list(rows.values()), refined, FPS)

    def test_correct_low_ncc_three_window_edge_passes_and_lands_within_a_frame(self):
        refined, stats, after = self.run_retest('A0001.MP4', 'B0001.MP4', 12.5)
        self.assertEqual(1, stats.accepted)
        edge, = refined
        self.assertEqual('dense-retest', edge.method)
        self.assertGreaterEqual(edge.windows, DR.MIN_AGREEING)
        self.assertLessEqual(abs(edge.offset_ticks / TICKS_PER_SECOND - 12.5), FRAME)
        self.assertEqual(1, len(after.used))
        detail = stats.details[0]
        self.assertTrue(detail['accepted'] and detail['agreeing'] >= 5)
        print(f'\ndense retest (correct edge): {stats.seconds:.2f}s, {detail["agreeing"]}/{detail["valid"]} windows agree, '
              f'spread {detail["spread_ms"]:.2f} ms')

    def test_edge_measured_two_and_a_half_frames_off_is_corrected(self):
        refined, stats, after = self.run_retest('A0001.MP4', 'B0001.MP4', 12.5 + 2.5 * FRAME)
        self.assertEqual(1, stats.accepted)
        measured = refined[0].offset_ticks / TICKS_PER_SECOND
        self.assertLessEqual(abs(measured - 12.5), FRAME)                          # not the original value
        self.assertGreater(abs(measured - (12.5 + 2.5 * FRAME)), FRAME)

    def test_sound_shared_for_five_seconds_only_is_rejected_never_adopted_as_measured(self):
        for claimed in (-20 + 2.5 * FRAME, -20.0):
            refined, stats, after = self.run_retest('A0002.MP4', 'B0002.MP4', claimed)
            self.assertEqual([], refined)                                           # rejected: stays orange
            self.assertFalse(after.used)
            self.assertFalse(stats.details[0]['accepted'])
            self.assertLess(stats.details[0]['agreeing'], DR.MIN_AGREEING)
        print(f'\ndense retest (5 s of common sound): {stats.seconds:.2f}s, '
              f'{stats.details[0]["agreeing"]}/{stats.details[0]["valid"]} windows agree -> rejected')

    def test_repeated_chorus_gives_no_pair(self):
        refined, stats, after = self.run_retest('A0003.MP4', 'B0003.MP4', -10.0)
        self.assertEqual([], refined)
        self.assertFalse(after.used)

    def test_only_weak_single_edges_are_touched(self):
        rows = {k: self.rows[k] for k in ('A0001.MP4', 'B0001.MP4')}
        strong = AudioEdge('A0001.MP4', 'B0001.MP4', round(12.5 * TICKS_PER_SECOND), ((0, 40 * TICKS_PER_SECOND),),
                           .6, 9, 'fullspan-refined', True, 2., 60.)
        solution = solve(list(rows.values()), [strong], FPS)
        stats = DR.RetestStats()
        out = DR.retest_weak_edges(solution, [strong], rows, FPS, PcmCache(SupplementStats()), stats)
        self.assertEqual(0, stats.attempts)
        self.assertEqual([strong], out)

    def test_retest_shares_the_pcm_cache_and_does_not_reread(self):
        rows = {k: self.rows[k] for k in ('A0001.MP4', 'B0001.MP4')}
        edge = weak_edge('A0001.MP4', 'B0001.MP4', 12.5)
        solution = solve(list(rows.values()), [edge], FPS)
        cache = PcmCache(SupplementStats())
        DR.retest_weak_edges(solution, [edge], rows, FPS, cache, DR.RetestStats())
        reads = cache.window_reads
        DR.retest_weak_edges(solution, [edge], rows, FPS, cache, DR.RetestStats())
        self.assertEqual(reads, cache.window_reads)                                 # windows came from the cache
        self.assertGreater(cache.window_hits, 0)


if __name__ == '__main__':
    unittest.main()
