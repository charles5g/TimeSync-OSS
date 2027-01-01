"""Seed first, then clock-learned extra evidence (synthetic day, no real footage).

The 16D flow is the seed. On top of it: camera clock offsets learned from its
blue pairs and the recorder, then still-orange clips compared only with clips
overlapping within +-30 s at their corrected time. Cameras' clocks are off by
0, +496, +901 and -120 s; timecodes are record-run counters; a 30 minute
recorder covers the middle; some takes share only a few seconds of sound.
"""
import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as E

import numpy as np

from engine import time_first as TF
from engine.anchor_recorder import ClipResult
from export.chronology import capture_time
from export.folder_sync import build, scan
from export.manual_timeline import media_info
from tests import synth_media as S

FPS = Fraction(60000, 1001)
SELECTED = ['机位A', '机位B', '机位C', '机位D', '内录']


def video_row(path):
    info = media_info(path)
    return dict(id=path.name, name=path.name, path=path, info=info, kind='video', camera=str(path.parent),
                span=round(info['seconds'] * FPS), trim_seconds=0., capture=capture_time(path, info),
                timecode=info.get('timecode'))


class TimeFirstDayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(S.local_timezone("Asia/Shanghai"))
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root, cls.truth = S.build_long_day(Path(cls.tmp.name) / '一天')
        cls.scan = scan(cls.root, selected=SELECTED)
        cls.scan['plan']['onePass'] = False      # this file covers the fallback flow; test_onepass.py the default
        cls.events = []
        cls.out = cls.root / 'TimeSync-chronology-1600000000010-abcde.xml'
        started = time.monotonic()
        cls.report = build(cls.scan['plan'], cls.out, progress=lambda *row: cls.events.append(row))
        cls.build_seconds = time.monotonic() - started
        seed_out = cls.root / 'TimeSync-chronology-1600000000010-fghij.xml'
        started = time.monotonic()
        cls.seed = build(dict(cls.scan['plan'], timeFirst=False), seed_out)
        cls.seed_seconds = time.monotonic() - started
        plain_out = cls.root / 'TimeSync-chronology-1600000000010-klmno.xml'
        cls.plain = build(dict(cls.scan['plan'], anchorRecorder=False), plain_out)
        cls.plain_xml = E.parse(plain_out).getroot()
        cls.xml = E.parse(cls.out).getroot()
        cls.sequences = cls.xml.findall('.//project/children/sequence')
        cls.main = cls.sequences[0]
        cls.tf = cls.report['time_first']
        cls.rows = [video_row(p) for p in sorted(cls.root.glob('机位*/*.MP4'))]

    def clips(self, seq, kind):
        return [(c, int(c.findtext('start')), int(c.findtext('end')))
                for c in seq.findall(f'media/{kind}/track/clipitem')]

    def starts(self):
        return {c.findtext('name'): (s, e) for c, s, e in self.clips(self.main, 'video')}

    def recorder(self):
        found = [x for x in self.clips(self.main, 'audio') if x[0].findtext('name') == 'ZOOM0005.WAV']
        self.assertEqual(1, len(found))
        return found[0]

    def test_every_overlapping_pair_is_within_one_frame(self):
        starts = self.starts()
        self.assertEqual(set(self.truth), set(starts))
        checked, worst = 0, 0.
        length = {r['name']: float(r['span'] / FPS) for r in self.rows}
        names = sorted(self.truth)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                ta, tb = self.truth[a], self.truth[b]
                if ta['scene'] != tb['scene'] or a[0] == b[0] or ta['scene'] == 'X':
                    continue
                overlap = min(ta['start'] + length[a], tb['start'] + length[b]) - max(ta['start'], tb['start'])
                if overlap < 6:
                    continue
                error = (starts[b][0] - starts[a][0]) - (tb['start'] - ta['start']) * float(FPS)
                worst = max(worst, abs(error))
                self.assertLessEqual(abs(error), 1., f'{a} / {b}: {error:.2f} frames')
                checked += 1
        self.assertGreater(checked, 40)
        print(f'\n{checked} overlapping pairs checked, worst {worst:.2f} frames')

    def test_clips_against_the_recorder_including_short_takes(self):
        c, recorder_start, recorder_end = self.recorder()
        starts = self.starts()
        shorts = [r['name'] for r in self.rows if r['span'] / FPS < 13 and self.truth[r['name']]['scene'] == 'S2']
        self.assertGreaterEqual(len(shorts), 4)
        for name, t in self.truth.items():
            if t['scene'] == 'S2':
                error = (starts[name][0] - recorder_start) - t['start'] * float(FPS)
                self.assertLessEqual(abs(error), 1., f'{name}: {error:.2f} frames')
        original = round(media_info(self.root / '内录/ZOOM0005.WAV')['seconds'] * FPS)
        self.assertLessEqual(abs((recorder_end - recorder_start) - original), 1)
        self.assertEqual(('0', 'TRUE'), (c.findtext('in'), c.findtext('enabled')))
        self.assertEqual(0, self.report['anchor']['decoded']['fullSearches'])     # start time came from BWF

    def test_seed_is_kept_and_extra_evidence_aligns_what_it_missed(self):
        seed, now = set(self.seed['graph_aligned_paths']), set(self.report['graph_aligned_paths'])
        self.assertTrue(seed <= now, sorted(seed - now))                          # nothing the seed proved is lost
        added = sorted(Path(p).name for p in now - seed)
        # Two takes sharing 8 s, and a 13 s take overlapping only the tail of a long one.
        self.assertEqual(['A0016.MP4', 'B0016.MP4', 'B0017.MP4', 'C0015.MP4'], added)
        self.assertEqual(0, self.tf['reverted'])
        self.assertGreater(self.tf['clocks_learned'], 0)
        self.assertGreater(self.tf['orange_before'], self.tf['orange_after'])
        self.assertLessEqual(self.tf['pairs_compared'], 10)

    def test_unmatched_clip_is_laid_out_like_16d_without_false_overlaps_or_reversed_numbers(self):
        orphan = next(n for n, t in self.truth.items() if t['scene'] == 'X')
        self.assertNotIn(str(self.root / '机位A' / orphan), self.report['graph_aligned_paths'])
        starts = self.starts()
        for name, (start, end) in starts.items():
            if name != orphan:
                self.assertFalse(start < starts[orphan][1] and starts[orphan][0] < end, f'{orphan} overlaps {name}')
        for camera in 'ABCD':
            names = sorted(n for n in starts if n[0] == camera)
            ordered = [starts[n][0] for n in names]
            self.assertEqual(sorted(ordered), ordered, camera)          # file numbers never go backwards
            self.assertTrue(all(starts[a][1] <= starts[b][0] for a, b in zip(names, names[1:])), camera)

    def test_order_follows_the_day_and_sections_exist(self):
        starts = self.starts()
        _, recorder_start, recorder_end = self.recorder()
        scene = lambda name: self.truth[name]['scene']
        for name, (start, end) in starts.items():
            if scene(name) == 'S1':
                self.assertLessEqual(end, recorder_start, name)
            if scene(name) in ('S3', 'Y', 'Z'):
                self.assertGreaterEqual(start, recorder_end - 1, name)
        names = [s.findtext('name') for s in self.sequences]
        self.assertGreaterEqual(len([n for n in names if n[:2].isdigit()]), 3)

    def test_no_audio_is_hidden_or_muted(self):
        for seq in self.sequences:
            for kind in ('audio', 'video'):
                self.assertEqual({'TRUE'}, {c.findtext('enabled') for c, _, _ in self.clips(seq, kind)})

    def test_direct_pairs_have_the_same_frame_difference_with_and_without_the_recorder(self):
        names = {i['id']: i['name'] for i in self.scan['plan']['source']['items'] if i['kind'] == 'video'}
        def direct(report):
            pairs = set()
            for section in report['candidate_diagnostics']['graphSections']:
                for e in section['edges']:
                    if e['referenceId'] in names and e['itemId'] in names:
                        pairs.add((names[e['referenceId']], names[e['itemId']]))
            return pairs
        def starts(root):
            main = root.findall('.//project/children/sequence')[0]
            return {c.findtext('name'): int(c.findtext('start')) for c in main.findall('media/video/track/clipitem')}
        with_rec, without = starts(self.xml), starts(self.plain_xml)
        pairs = direct(self.report) & direct(self.plain)
        self.assertGreater(len(pairs), 20)
        same_scene = [(a, b) for a, b in pairs if self.truth[a]['scene'] == self.truth[b]['scene']]
        mismatched = [(a, b, with_rec[b] - with_rec[a], without[b] - without[a]) for a, b in same_scene
                      if with_rec[b] - with_rec[a] != without[b] - without[a]]
        # A clip pair whose frame difference cannot be rounded the same way in a whole
        # triangle (0.26 + 0.26 != 0.52) must break one pair of it; which one depends on the
        # evidence of the whole cluster, and the two runs have different clusters (the recorder
        # moves clips between sections and changes what the budgeted search covers). Everything
        # else is identical, and where it differs it is by exactly one frame.
        print(f'\n{len(same_scene)} direct pairs, {len(mismatched)} differ by a frame between runs')
        self.assertTrue(all(abs(x - y) == 1 for _, _, x, y in mismatched), mismatched)
        self.assertLessEqual(len(mismatched), .1 * len(same_scene), mismatched)

    def test_progress_is_monotonic_with_total(self):
        audio = [e for e in self.events if e[0] == 'audio']
        done = [e[3] for e in audio]
        self.assertEqual(sorted(done), done)
        self.assertTrue(all(e[4] > 0 and e[3] <= e[4] for e in audio))
        self.assertEqual(audio[-1][3], audio[-1][4])

    def test_record_run_timecodes_are_ignored_and_clock_offsets_are_learned(self):
        self.assertTrue(all(r['timecode'] for r in self.rows))
        est, group = TF.estimate_positions(self.rows, FPS)
        for r in self.rows:
            self.assertEqual(r['capture'], est[r['id']], r['name'])            # capture time, not the counter
        learner = TF.ClockLearner(self.rows, FPS)
        # Recorder evidence: every clip placed on the recorder votes for its camera's offset.
        results = {}
        for r in self.rows:
            t = self.truth[r['name']]
            if t['scene'] == 'S2':
                results[r['id']] = ClipResult(r['id'], 'placed', offset_ticks=round(t['start'] * 254016000000))
        learner.learn_from_recorder(results, None)
        group = lambda letter: next(g for g in set(learner.group.values()) if g[0].endswith('机位' + letter))
        for letter, skew in (('B', 496.), ('C', 901.), ('D', -120.)):
            both = learner.graph.relative(group('A'), group(letter))        # via the recorder
            self.assertAlmostEqual(skew, both, delta=1.)

    def test_comparison_count_and_time(self):
        cameras = lambda a, b: a['camera'] != b['camera']
        all_pairs = sum(1 for i, a in enumerate(self.rows) for b in self.rows[:i] if cameras(a, b))
        print(f"\nclips {len(self.rows)}: all-pairs would compare {all_pairs}; extra step compared "
              f"{self.tf['pairs_compared']} (matched {self.tf['pairs_matched']}, "
              f"{self.tf['audio_seconds_decoded']:.0f}s audio, {self.tf['seconds']:.2f}s); "
              f"build with extra step {self.build_seconds:.1f}s vs seed only {self.seed_seconds:.1f}s")
        self.assertLessEqual(self.tf['pairs_compared'] * 100, all_pairs)

    def test_repeated_chorus_is_never_paired_but_a_unique_stretch_is(self):
        stats = TF.SupplementStats()
        cache = TF.PcmCache(stats)
        by = {r['name']: r for r in self.rows}
        wrong = TF.compare(cache, stats, by['C0015.MP4'], by['B0016.MP4'], -6.0, 30., FPS)
        self.assertIsNotNone(wrong)                                           # unique sound: paired
        self.assertAlmostEqual(-6.0, wrong[1], places=2)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            looped = np.tile(S.speechlike(30, 5), 12)
            for cam, start, length in (('A', 10, 90), ('B', 40, 80)):
                (root / cam).mkdir()
                S.make_mp4(root / cam / f'{cam}0001.MP4',
                           S.degrade(looped[round(start * S.RATE):round((start + length) * S.RATE)], 3, gain=.4),
                           creation=S.EPOCH)
            a, b = (video_row(p) for p in sorted(root.glob('*/*.MP4')))
            stats = TF.SupplementStats()
            for expected in (30., 0., -30.):                                  # any lag in the window
                self.assertIsNone(TF.compare(TF.PcmCache(stats), stats, a, b, expected, 30., FPS), expected)
            self.assertEqual(0, stats.pairs_matched)


class SupplementBudgetTests(unittest.TestCase):
    """Which partners are tried, in what order, and when the step stops (no media needed)."""

    def setup_rows(self, count=6):
        rows = []
        for cam in 'ABCDE':
            for i in range(count):
                rows.append(dict(id=f'{cam}{i}', name=f'{cam}{i:04d}.MP4', camera=cam, kind='video',
                                 path=Path(f'/x/{cam}/{cam}{i:04d}.MP4'), info={'audio': {'channels': 2}},
                                 capture=1000. * i + (7 if cam == 'B' else 0), timecode=None,
                                 span=round(40 * 25), trim_seconds=0., zone_offset=0))
        learner = TF.ClockLearner(rows, Fraction(25))
        groups = sorted(set(learner.group.values()))
        for g in groups[1:]:
            learner.graph.set(groups[0], g, 0.)
        return rows, learner

    def run_supplement(self, rows, learner, **options):
        calls = []
        real = TF.compare
        TF.compare = lambda cache, stats, a, b, expected, window, fps: calls.append((a['id'], b['id'], expected)) or None
        try:
            stats = TF.SupplementStats()
            TF.supplement(rows, type('S', (), dict(used=[], positions={}))(), Fraction(25), learner, stats,
                          cache=object(), **options)
        finally:
            TF.compare = real
        return calls, stats

    def test_at_most_three_partners_per_clip_and_none_without_a_learned_clock(self):
        rows, learner = self.setup_rows()
        calls, stats = self.run_supplement(rows, learner)
        per_clip = {}
        for a, b, _ in calls:
            per_clip[b] = per_clip.get(b, 0) + 1
        self.assertTrue(per_clip and max(per_clip.values()) <= 3, per_clip)
        # Clocks not related to anything learned are never compared.
        rows2, lonely = self.setup_rows()
        lonely.graph = TF.ClockGraph()
        calls2, stats2 = self.run_supplement(rows2, lonely)
        self.assertEqual([], calls2)
        self.assertGreater(stats2.skipped_unlearned, 0)

    def test_longest_expected_overlap_first_then_smallest_time_difference(self):
        rows, learner = self.setup_rows(1)
        # Make C0 overlap B0 by 40 s but A0 by only 30 s (clock offset), D0 not at all in range.
        a = next(g for g in set(learner.group.values()) if g[0] == 'A')
        c = next(g for g in set(learner.group.values()) if g[0] == 'C')
        learner.graph.set(a, c, 10.)
        calls, _ = self.run_supplement(rows, learner, max_partners=5)
        for_b0 = [x for x in calls if x[1] == 'B0']
        overlaps = [min(40., e + 40.) - max(0., e) for _, _, e in for_b0]
        self.assertEqual(sorted(overlaps, reverse=True), overlaps)

    def test_budget_is_shared_and_stops_the_step(self):
        rows, learner = self.setup_rows()
        calls, stats = self.run_supplement(rows, learner, budget_seconds=0)
        self.assertEqual([], calls)
        self.assertGreater(stats.budget_exhausted, 0)
        learner.spent = 30.                                             # earlier sections used it all up
        calls, stats = self.run_supplement(rows, learner, budget_seconds=30.)
        self.assertEqual([], calls)


class TimeFirstUnitTests(unittest.TestCase):
    def row(self, name, camera='A', capture=None, timecode=None, span=1500, trim=0., zone=0):
        return dict(id=name, name=name, camera=camera, capture=capture, timecode=timecode,
                    span=span, trim_seconds=trim, zone_offset=zone)

    def test_record_run_timecode_is_ignored(self):
        # Capture says 10:00:00 / 10:10:00 local; the camera counter restarted at zero.
        t0 = 10 * 3600.
        for codes in (('00:00:00:00', '00:00:00:00'), ('00:00:00:00', '00:00:20:00')):
            rows = [self.row('A0001.MP4', capture=t0, timecode=codes[0]),
                    self.row('A0002.MP4', capture=t0 + 600, timecode=codes[1])]
            est, _ = TF.estimate_positions(rows, Fraction(25))
            self.assertEqual(600., est['A0002.MP4'] - est['A0001.MP4'], codes)

    def test_time_of_day_timecode_that_rises_is_used_for_spacing(self):
        t0 = 10 * 3600.
        rows = [self.row('A0001.MP4', capture=t0, timecode='10:00:00:00'),
                self.row('A0002.MP4', capture=t0 + 610, timecode='10:10:00:00')]    # capture rounded to the minute
        est, _ = TF.estimate_positions(rows, Fraction(25))
        self.assertAlmostEqual(600., est['A0002.MP4'] - est['A0001.MP4'])

    def test_timecode_far_from_capture_or_going_back_is_ignored(self):
        t0 = 10 * 3600.
        far = [self.row('A0001.MP4', capture=t0, timecode='03:00:00:00'),
               self.row('A0002.MP4', capture=t0 + 600, timecode='03:10:00:00')]
        back = [self.row('A0001.MP4', capture=t0, timecode='10:20:00:00'),
                self.row('A0002.MP4', capture=t0 + 600, timecode='10:10:00:00')]
        for rows in (far, back):
            est, _ = TF.estimate_positions(rows, Fraction(25))
            self.assertEqual(600., est['A0002.MP4'] - est['A0001.MP4'])

    def test_capture_then_sequence_when_nothing_better(self):
        rows = [self.row('A0001.MP4', capture=100.), self.row('A0002.MP4'), self.row('A0003.MP4', capture=400.)]
        est, _ = TF.estimate_positions(rows, Fraction(25))
        self.assertEqual(100., est['A0001.MP4'])
        self.assertEqual(100. + 60., est['A0002.MP4'])      # chained after the previous clip's end
        self.assertEqual(400., est['A0003.MP4'])

    def test_numbering_wins_over_a_slightly_earlier_capture(self):
        rows = [self.row('A0001.MP4', capture=1000.), self.row('A0002.MP4', capture=990.)]
        est, group = TF.estimate_positions(rows, Fraction(25))
        self.assertLessEqual(est['A0001.MP4'], est['A0002.MP4'])
        self.assertEqual(group['A0001.MP4'], group['A0002.MP4'])

    def test_clock_going_back_starts_a_new_segment(self):
        rows = [self.row('A0001.MP4', capture=5000.), self.row('A0002.MP4', capture=100.)]
        _, group = TF.estimate_positions(rows, Fraction(25))
        self.assertNotEqual(group['A0001.MP4'], group['A0002.MP4'])

    def test_clock_graph_chains_offsets(self):
        graph = TF.ClockGraph()
        graph.set('ANCHOR', 'B', 440.)
        graph.set('B', 'C', 404.)
        self.assertAlmostEqual(844., graph.relative('ANCHOR', 'C'))
        self.assertAlmostEqual(-404., graph.relative('C', 'B'))
        self.assertIsNone(graph.relative('ANCHOR', 'D'))

    def learner(self, count):
        rows = []
        for cam, skew in (('A', 0.), ('B', 496.)):
            for i in range(count):
                rows.append(dict(id=f'{cam}{i}', name=f'{cam}{i:04d}.MP4', camera=cam, kind='video',
                                 info={'audio': {'channels': 2}}, capture=1000. * i + skew, timecode=None,
                                 span=1500, trim_seconds=0., zone_offset=0))
        return TF.ClockLearner(rows, Fraction(25)), rows

    def test_clock_offset_needs_three_independent_consistent_pairs(self):
        learner, _ = self.learner(4)
        ga, gb = learner.group['A0'], learner.group['B0']
        self.assertFalse(learner.add_pair('A0', 'B0', 0.))
        self.assertFalse(learner.add_pair('A1', 'B1', 0.))
        self.assertIsNone(learner.relative(ga, gb))                  # two pairs: not enough
        self.assertTrue(learner.add_pair('A2', 'B2', 0.))
        self.assertAlmostEqual(496., learner.relative(ga, gb), delta=.01)

    def test_inconsistent_or_single_pairs_are_never_learned(self):
        learner, _ = self.learner(4)
        ga, gb = learner.group['A0'], learner.group['B0']
        for i, wrong in enumerate((0., 4000., -9000., 20000.)):      # a landmark fallback with thousands of seconds off
            learner.add_pair(f'A{i}', f'B{i}', wrong)
        self.assertIsNone(learner.relative(ga, gb))
        learner2, _ = self.learner(4)
        learner2.add_pair('A0', 'B0', 4000.)
        self.assertIsNone(learner2.relative(ga, gb))

    def test_one_clip_repeated_is_not_independent(self):
        learner, _ = self.learner(4)
        ga, gb = learner.group['A0'], learner.group['B0']
        for other in ('B0', 'B1', 'B2'):
            learner.add_pair('A0', other, 0.)
        self.assertIsNone(learner.relative(ga, gb))                  # only 4 clips -> 3 pairs share A0


if __name__ == '__main__':
    unittest.main()
