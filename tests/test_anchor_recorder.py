"""Anchor-recorder placement on synthetic audio (no real footage).

A 20 minute speech-like "recorder" is the master clock; camera clips cut from
it (different gain/filter/noise, two with +-0.01 % drift) must land within one
frame of truth, the recorder must stay whole and enabled, and nothing is muted.
"""
import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as E

import numpy as np

from engine import anchor_recorder as AR
from engine.graph_solve import AudioEdge, Pair, TICKS_PER_SECOND, solve
from export.folder_sync import build, scan
from export.manual_timeline import media_info
from export.chronology import capture_time
from tests import synth_media as S

FPS = Fraction(60000, 1001)
SELECTED = ['机位A', '机位B', '内录']


def row_for(path, kind):
    info = media_info(path)
    return dict(id=path.name, name=path.name, path=path, info=info, kind=kind, camera=str(path.parent),
                span=round(info['seconds'] * FPS), trim_seconds=0.,
                capture=capture_time(path, info) if kind == 'video' else None,
                audio={'channels': 1} if kind == 'audio' else None)


class AnchorFolderTests(unittest.TestCase):
    """A day in three parts: morning (A,B), noon (recorder + A,B,C), evening (B,C)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root, cls.truth = S.build_day(Path(cls.tmp.name) / '婚礼')
        cls.scan = scan(cls.root, selected=SELECTED + ['机位C'])
        cls.scan['plan']['onePass'] = False      # this file covers the fallback flow; test_onepass.py the default
        cls.events = []
        cls.out = cls.root / 'TimeSync-chronology-1600000000010-abcde.xml'
        cls.report = build(cls.scan['plan'], cls.out, progress=lambda *row: cls.events.append(row))
        cls.xml = E.parse(cls.out).getroot()
        cls.sequences = {s.findtext('name'): s for s in cls.xml.findall('.//project/children/sequence')}
        cls.main = cls.xml.findall('.//project/children/sequence')[0]
        cls.original = round(media_info(cls.root / '内录/ZOOM0005.WAV')['seconds'] * FPS)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def clips(self, seq, kind):
        return [(c, int(c.findtext('start')), int(c.findtext('end')))
                for c in seq.findall(f'media/{kind}/track/clipitem')]

    def starts(self, seq):
        return {c.findtext('name'): s for c, s, _ in self.clips(seq, 'video')}

    def recorder(self, seq):
        found = [x for x in self.clips(seq, 'audio') if x[0].findtext('name') == 'ZOOM0005.WAV']
        self.assertEqual(1, len(found))
        return found[0]

    def test_pluraleyes_copy_is_other_and_unchecked(self):
        other = self.scan['otherFolders']
        self.assertEqual([('内录/pluraleyes_drift_corrected', False)], [(o['name'], o['checked']) for o in other])
        self.assertFalse(any('drift_corrected' in i['path'] for i in self.scan['plan']['source']['items']))
        everything = scan(self.root)          # no folder selection at all
        self.assertTrue(all('drift_corrected' not in i['path'] for i in everything['plan']['source']['items']))
        self.assertEqual(['内录/pluraleyes_drift_corrected'], [o['name'] for o in everything['otherFolders']])

    def test_recorder_is_whole_and_continuous_in_main_and_its_section(self):
        for seq in (self.main, next(s for n, s in self.sequences.items() if n.startswith('02-'))):
            c, start, end = self.recorder(seq)
            self.assertLessEqual(abs((end - start) - self.original), 1)
            self.assertEqual(0, int(c.findtext('in')))
            self.assertLessEqual(abs(int(c.findtext('out')) - self.original), 1)
            self.assertEqual('TRUE', c.findtext('enabled'))
        self.assertEqual(self.report['anchor']['anchorFrames'], self.original)

    def test_noon_clips_within_one_frame_of_the_recorder(self):
        start = self.recorder(self.main)[1]
        videos = self.starts(self.main)
        worst = 0.
        for name, seconds in self.truth['noon'].items():
            error = (videos[name] - start) - seconds * float(FPS)
            worst = max(worst, abs(error))
            self.assertLessEqual(abs(error), 1., f'{name}: {error:.2f} frames')
        self.assertEqual(len(self.truth['noon']), self.report['anchor']['clipsPlaced'])
        print(f'\nworst noon clip error: {worst:.2f} frames')

    def test_morning_aligns_without_recorder_and_comes_before_it(self):
        videos = self.starts(self.main)
        a, b = videos['A0001.MP4'], videos['B0001.MP4']
        t = self.truth['morning']
        self.assertLessEqual(abs((b - a) - (t['B0001.MP4'] - t['A0001.MP4']) * float(FPS)), 1.)
        start = self.recorder(self.main)[1]
        lengths = {c.findtext('name'): e - s for c, s, e in self.clips(self.main, 'video')}
        self.assertLessEqual(max(a + lengths['A0001.MP4'], b + lengths['B0001.MP4']), start)

    def test_evening_aligns_and_comes_after_the_recorder(self):
        videos = self.starts(self.main)
        t = self.truth['evening']
        b, c = videos['B0201.MP4'], videos['C0201.MP4']
        self.assertLessEqual(abs((c - b) - (t['C0201.MP4'] - t['B0201.MP4']) * float(FPS)), 1.)
        _, _, end = self.recorder(self.main)
        self.assertGreaterEqual(min(b, c), end - 1)

    def test_chapter_sequences_still_exist(self):
        self.assertEqual(3, len(self.report['chapters']))
        self.assertEqual(['01-', '02-', '03-'], sorted(n[:3] for n in self.sequences if n[:2].isdigit()))
        recorders = [n for n, s in self.sequences.items() if any(
            c.findtext('name') == 'ZOOM0005.WAV' for c, _, _ in self.clips(s, 'audio'))]
        self.assertEqual(2, len(recorders), recorders)      # main + its own section only

    def test_no_audio_is_hidden_or_muted(self):
        for seq in self.sequences.values():
            for kind in ('audio', 'video'):
                self.assertEqual({'TRUE'}, {c.findtext('enabled') for c, _, _ in self.clips(seq, kind)})

    def test_audio_step_progress_is_real_and_monotonic(self):
        audio = [e for e in self.events if e[0] == 'audio']
        self.assertGreater(len(audio), 6)
        done = [e[3] for e in audio]
        self.assertEqual(sorted(done), done)
        self.assertTrue(all(e[4] > 0 and e[3] <= e[4] for e in audio))
        self.assertEqual(audio[-1][3], audio[-1][4])
        self.assertIn('B0101.MP4', {e[5] for e in audio})   # names the file being processed

    def test_drift_is_local_per_clip(self):
        placed = {p['name']: p for p in self.report['anchor']['placed']}
        for name in ('A0102.MP4', 'B0101.MP4'):
            self.assertAlmostEqual(100, abs(placed[name]['driftPpm']), delta=40, msg=name)
        self.assertLess(abs(placed['A0101.MP4']['driftPpm']), 30)

    def test_recorder_edges_join_the_shared_graph_with_triangle_support(self):
        sections = self.report['candidate_diagnostics']['graphSections']
        self.assertEqual(3, len(sections))
        self.assertGreater(self.report['anchor']['cameraPairsTried'], 0)
        self.assertIn('corroborated', sections[1]['grades'])
        self.assertTrue(any(e['grade'] for e in sections[0]['edges']))      # morning pair kept by the old evidence flow

    def test_report_is_json(self):
        json.dumps(self.report['anchor'])


class WindowedSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root, cls.truth = S.build(Path(cls.tmp.name) / 'p')
        cls.anchor = row_for(cls.root / '内录/ZOOM0005.WAV', 'audio')
        cls.clip = row_for(cls.root / '机位A/A0002.MP4', 'video')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def locate(self, prediction, learned=True):
        """prediction=None: no clock at all. learned: this card's offset is already known."""
        locator = AR.AnchorLocator(self.anchor, FPS)
        if prediction is not None:
            locator.predict = lambda clip: prediction
            if learned:
                locator.deltas[locator.group(self.clip)] = [self.clip['capture'] - prediction] * 3   # 3 agreeing samples
        result = locator.locate(self.clip)
        return result, locator.stats

    def test_learned_clock_searches_30_seconds_and_decodes_far_less_than_full(self):
        truth = self.truth['A0002.MP4']
        windowed, w = self.locate(truth + 4.)       # learned offset is a few seconds off
        full, f = self.locate(None)
        for result, mode in ((windowed, 'windowed'), (full, 'full')):
            self.assertEqual(('placed', mode), (result.status, result.mode))
            self.assertAlmostEqual(truth, result.offset_ticks / TICKS_PER_SECOND, delta=.01)
        self.assertEqual(0, w.escalations)
        ratio = w.recorder_seconds_decoded / f.recorder_seconds_decoded
        print(f'\nrecorder audio decoded: +-30 s window {w.recorder_seconds_decoded:.0f}s vs full '
              f'{f.recorder_seconds_decoded:.0f}s ({ratio:.0%}); a 69 min recording would be '
              f'{w.recorder_seconds_decoded / (69 * 60):.1%}')
        self.assertLess(ratio, .15)
        self.assertGreaterEqual(f.recorder_seconds_decoded, 1190)

    def test_unlearned_clock_uses_the_20_minute_window(self):
        truth = self.truth['A0002.MP4']
        result, stats = self.locate(truth + 90., learned=False)
        self.assertEqual(('placed', 'windowed'), (result.status, result.mode))
        self.assertEqual((0, 0), (stats.escalations, stats.full_searches))
        self.assertGreater(stats.recorder_seconds_decoded, 600)        # wide window

    def test_clock_jump_is_found_by_widening_and_relearned(self):
        truth = self.truth['A0002.MP4']
        locator = AR.AnchorLocator(self.anchor, FPS)
        locator.predict = lambda clip: truth + 600.                 # learned clock now 10 min off
        locator.deltas[locator.group(self.clip)] = [self.clip['capture'] - (truth + 600.)] * 3
        result = locator.locate(self.clip)
        self.assertEqual('placed', result.status)
        self.assertEqual((1, 1, 0), (locator.stats.escalations, locator.stats.clock_jumps, locator.stats.full_searches))
        self.assertEqual(1, locator.epoch[self.clip['camera']])      # new clock segment

    def test_far_wrong_prediction_falls_back_to_full_search_and_counts_it(self):
        truth = self.truth['A0002.MP4']
        result, stats = self.locate(truth + 1500.)
        self.assertEqual(('placed', 'full'), (result.status, result.mode))
        self.assertEqual(1, stats.full_fallbacks)

    def test_repeated_chorus_is_never_placed(self):
        phrase = S.speechlike(30, 5)
        looped = np.tile(phrase, 40)                 # 20 min of the same 30 s phrase
        root = Path(self.tmp.name) / 'loop'
        (root / 'cam').mkdir(parents=True)
        S.write_wav(root / 'REC.WAV', looped)
        S.make_mp4(root / 'cam/C0001.MP4', S.degrade(phrase, 1, gain=.4), creation=S.EPOCH)
        anchor = row_for(root / 'REC.WAV', 'audio')
        clip = row_for(root / 'cam/C0001.MP4', 'video')
        for prediction in (None, 300.):
            locator = AR.AnchorLocator(anchor, FPS)
            if prediction is not None:
                locator.predict = lambda c, p=prediction: p
            self.assertNotEqual('placed', locator.locate(clip).status, prediction)


class GraphAudioEndpointTests(unittest.TestCase):
    FPS = 25
    FRAME = TICKS_PER_SECOND // 25

    def rows(self):
        video = lambda i: dict(id=i, kind='video', camera=i, name=i + '.MP4', span=1700)
        return [dict(id='rec', kind='audio', camera='rec', name='ZOOM.WAV', span=20000),
                video('a'), video('b')]

    def edge(self, a, b, frames, method='anchor-refined', windows=6, ncc=.6, residual=1.):
        return AudioEdge(a, b, Fraction(frames) * self.FRAME, ((0, 60 * TICKS_PER_SECOND),),
                         ncc, windows, method, True, residual)

    def test_recorder_triangle_corroborates_and_positions(self):
        edges = [self.edge('rec', 'a', 500), self.edge('rec', 'b', 800),
                 self.edge('a', 'b', 300, 'local', ncc=.2, windows=2)]
        result = solve(self.rows(), edges, self.FPS, anchor='rec', pack_source_order=False)
        self.assertEqual({'corroborated'}, {u.grade for u in result.used})
        base = result.positions['rec']
        self.assertEqual((500, 800), (result.positions['a'] - base, result.positions['b'] - base))

    def test_wrong_camera_edge_loses_the_vote(self):
        edges = [self.edge('rec', 'a', 500), self.edge('rec', 'b', 800),
                 self.edge('a', 'b', 400, 'local', ncc=.2, windows=2)]
        result = solve(self.rows(), edges, self.FPS, anchor='rec', pack_source_order=False)
        self.assertEqual([('a', 'b', 'inconsistent_triangle')], [(d.a, d.b, d.reason) for d in result.dropped])
        self.assertEqual(300, result.positions['b'] - result.positions['a'])

    def test_audio_to_audio_is_not_a_picture_edge(self):
        rows = [*self.rows(), dict(id='rec2', kind='audio', camera='r2', name='B.WAV', span=100)]
        result = solve(rows, [self.edge('rec', 'rec2', 5)], self.FPS, anchor='rec')
        self.assertEqual(['non_picture_edge'], [d.reason for d in result.dropped])

    def test_direct_camera_edge_beats_a_slightly_inconsistent_recorder_edge(self):
        # recorder places a at 500.45 and b at 800.55 frames (a far microphone); the
        # cameras measured 300.1 between themselves: keep the direct difference.
        edges = [self.edge('rec', 'a', Fraction(50045, 100)), self.edge('rec', 'b', Fraction(80055, 100)),
                 self.edge('a', 'b', Fraction(3001, 10), 'fullspan-refined', windows=9, ncc=.7)]
        result = solve(self.rows(), edges, self.FPS, anchor='rec', pack_source_order=False)
        self.assertEqual(300, result.positions['b'] - result.positions['a'])

    def test_unmatched_clip_is_not_floated_into_the_main_block(self):
        rows = [*self.rows(), dict(id='lone', kind='video', camera='b', name='B0002.MP4', span=500)]
        rows[2]['name'] = 'B0001.MP4'
        rows[1]['name'] = 'A0001.MP4'
        edges = [self.edge('rec', 'a', 0), self.edge('rec', 'b', 1000), self.edge('a', 'b', 1000, 'fullspan-refined', windows=9)]
        clocks = {'a': 0., 'b': 40., 'lone': 120.}
        result = solve(rows, edges, self.FPS, anchor='rec', pack_source_order=False, trusted_clocks=clocks)
        base, lone = result.positions['rec'], result.positions['lone']
        # No evidence, no overlap: it sits before or after the main block, never inside it.
        self.assertTrue(lone + 500 <= min(result.positions[k] for k in ('rec', 'a', 'b')) or lone >= base + 20000)

    def test_short_shared_stretch_needs_sixty_percent_support_not_twenty_seconds(self):
        short = AudioEdge('a', 'b', 0, ((0, 5 * TICKS_PER_SECOND),), .9, 5, 'fullspan-refined', True, 1., 7.)
        self.assertTrue(Pair('a', 'b', Fraction(0), (short,)).strong)             # 5 s >= 60 % of 7 s
        thin = AudioEdge('a', 'b', 0, ((0, 3 * TICKS_PER_SECOND),), .9, 5, 'fullspan-refined', True, 1., 7.)
        self.assertFalse(Pair('a', 'b', Fraction(0), (thin,)).strong)
        unknown = AudioEdge('a', 'b', 0, ((0, 5 * TICKS_PER_SECOND),), .9, 5, 'fullspan-refined', True, 1., None)
        self.assertFalse(Pair('a', 'b', Fraction(0), (unknown,)).strong)           # unchanged 20 s rule

    def test_weak_single_anchor_edge_is_not_enough(self):
        result = solve(self.rows(), [self.edge('rec', 'a', 500, windows=2)], self.FPS, anchor='rec')
        self.assertEqual(['insufficient_independent_evidence'], [d.reason for d in result.dropped])


if __name__ == '__main__':
    unittest.main()
