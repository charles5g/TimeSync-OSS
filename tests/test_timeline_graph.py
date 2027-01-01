import tempfile
import unittest
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import numpy as np

from engine import joint_clock, landmark_pairs, timeline_graph
from engine.manual_sync import RATE, TICKS_PER_SAMPLE
from engine.timeline_refine import Refined, refine_overlap
from export.manual_timeline import TICKS, sync_export
from test_manual_timeline import base, fake, row, t


def proposal(a, b, offset):
    return dict(referenceId=a, itemId=b, relativeStartTicks=t(offset),
                verifiedItemRanges=[[t(1), t(28)]], score=.85, validWindows=8)


class TimelineGraphTests(unittest.TestCase):
    def test_refinement_reads_timeline_trims_and_updates_coarse_lag(self):
        from scipy.io.wavfile import write

        rng = np.random.default_rng(93)
        source = rng.normal(0, .1, 43*RATE).astype('float32')
        with tempfile.TemporaryDirectory() as tmp:
            a, b = (Path(tmp)/name for name in ('a.wav', 'b.wav'))
            write(a, RATE, source)
            write(b, RATE, source[5*RATE:])
            result = refine_overlap(dict(path=a, trim_seconds=3., span=36*25),
                                    dict(path=b, trim_seconds=1., span=30*25),
                                    int(t(3.04)), 25)
        self.assertIsNotNone(result)
        self.assertLessEqual(abs(result.ticks-3*TICKS), TICKS_PER_SAMPLE)
        self.assertGreaterEqual(len(result.support), 3)
        self.assertTrue(all(lo >= 0 and hi <= 30*TICKS+1 for lo, hi in result.support))

    def test_fullspan_reference_order_limit_and_trim_coordinates(self):
        rows = [dict(id=key, kind='video', span=seconds*25, info={'audio': True},
                     path=Path('/tmp')/f'{key}.mp4', seed={'id': key, 'inPoint': t(trim)})
                for key, seconds, trim in [('a', 90, 7), ('b', 110, 4), ('c', 80, 1), ('d', 70, 0)]]
        match = dict(proposal('a', 'b', 10), waveformEvidence=dict(
            mode='project_window_ncc', coarseWindows=5, competingWindows=2))
        support = ((0, 4*TICKS), (10*TICKS, 14*TICKS), (20*TICKS, 24*TICKS))
        with patch.object(timeline_graph.manual_sync, 'MAX_ITEMS', 2), \
                patch.object(timeline_graph, 'refine_overlap',
                             return_value=Refined(7*TICKS+42, support, .2, 4)) as refine, \
                patch.object(timeline_graph.manual_sync, 'plan_sync', side_effect=[
                    {'execution': {'matches': [match]}}, {'execution': {'matches': []}},
                    {'execution': {'matches': []}},
                ]) as run:
            edge, = timeline_graph._fullspan(rows, 25, 'a', {})
        self.assertEqual(['a', 'b', 'c'], [call.args[0]['referenceId'] for call in run.call_args_list])
        for call in run.call_args_list:
            self.assertEqual(call.args[0]['source']['scope'], 'project')
            self.assertEqual(len(call.args[0]['source']['items']), 2)
        refine.assert_called_once_with(rows[0], rows[1], 7*TICKS, 25, project_windows=())
        self.assertEqual((edge.offset_ticks, edge.support_ticks), (7*TICKS+42, support))
        self.assertEqual(edge.method, 'fullspan-refined')
        self.assertTrue(edge.repeat_checked)

    def test_negative_project_lag_refines_from_earlier_source(self):
        a, b = (dict(id=key, seed={'inPoint': t(trim)}) for key, trim in [('a', 7), ('b', 4)])
        match = dict(proposal('a', 'b', -2), waveformEvidence=dict(
            mode='project_window_ncc', coarseWindows=5, competingWindows=2,
            refinedWindows=[(-2, .4, 12, 4)]))
        offsets = {}
        with patch.object(timeline_graph, 'refine_overlap',
                          return_value=Refined(5*TICKS+42, ((TICKS, 4*TICKS),), .2, 4)) as refine:
            edge = timeline_graph.refine_project_match(match, {'a': a, 'b': b}, 25, offsets,
                                                       timeline=True)
        refine.assert_called_once_with(b, a, 5*TICKS, 25, project_windows=((2, .4, 10, 4),))
        self.assertEqual((edge.a, edge.b, edge.offset_ticks), ('a', 'b', -5*TICKS-42))
        self.assertEqual(edge.support_ticks, ((6*TICKS+42, 9*TICKS+42),))
        self.assertEqual(offsets, {('a', 'b'): -5*TICKS})

    def test_rejected_project_refinement_retries_the_other_direction_once(self):
        a, b = {'id': 'a'}, {'id': 'b'}
        reverse = Refined(-5*TICKS, ((6*TICKS, 10*TICKS),), .4, 2)
        with patch.object(timeline_graph, 'refine_overlap', side_effect=[None, reverse]) as refine:
            refined = timeline_graph._refine_timeline_pair(a, b, 5*TICKS, 25, [(5, .4, 3, 4)])
        self.assertEqual(refine.call_count, 2)
        self.assertEqual(refine.call_args.args, (b, a, -5*TICKS, 25))
        self.assertEqual(refine.call_args.kwargs, {'project_windows': ((-5, .4, 8, 4),)})
        self.assertEqual(refined, Refined(5*TICKS, ((TICKS, 5*TICKS),), .4, 2))

    def test_weak_fullspan_triangle_uses_graph_and_reports_dropped_observations(self):
        rows = [dict(id=key, name=key, kind='video', camera=key, span=100*25, identity=key)
                for key in 'abcd']
        proposals = [proposal('a', 'b', 1), proposal('a', 'c', 3), proposal('b', 'c', 2),
                     dict(proposal('a', 'd', 4), verifiedItemRanges=[])]
        edges = [timeline_graph.audio_edge(dict(match, validWindows=4, score=.2), 'fullspan-refined')
                 for match in proposals]
        diagnostics = {}
        with patch.object(timeline_graph, '_fullspan', return_value=[
                    replace(edge, repeat_checked=True) for edge in edges]), \
                patch.object(landmark_pairs, 'nominate', return_value=[]), \
                patch.object(timeline_graph.local_pairs, 'nearby_camera_pairs', return_value=[]):
            result = timeline_graph.solve(rows, 25, diagnostics)
        self.assertEqual([edge.grade for edge in result.used], ['corroborated']*3)
        self.assertEqual([edge['grade'] for edge in diagnostics['rawAudioEdges']],
                         ['corroborated']*3+['dropped'])
        self.assertEqual(diagnostics['rawAudioEdges'][-1]['reason'], 'refinement_rejected')
        self.assertEqual(diagnostics['rawAudioEdges'][0]['triangleErrors'][0]['errorFrames'], 0.)

    def test_landmark_maps_both_nonzero_windows_once(self):
        rows = [dict(id=key, kind='video', camera=key, info={'audio': True},
                     path=Path(key), span=110*25, trim_seconds=trim)
                for key, trim in [('a#source', 7), ('b', 3)]]
        rows[0]['span'] = 160*25

        def reader(r, start, duration):
            self.assertEqual(start, r['trim_seconds'])
            self.assertEqual(start, (7 if r['origin_id']=='a#source' else 3)+r['window_offset'])
            active_window = 100 if r['origin_id']=='a#source' else 50
            return np.full(8*RATE, r['window_offset']==active_window, dtype=np.float32)

        def features(x):
            return [((42, j, 0), j*100) for j in range(7)] if x[0] else []

        with patch.object(landmark_pairs, 'landmarks', side_effect=features), \
                patch.object(landmark_pairs, 'verify', return_value=(-800, [(0, 4*RATE)], .8, 5)):
            match, = landmark_pairs.nominate(rows, 25, reader)
        edge = timeline_graph.audio_edge(match, 'landmark')
        self.assertEqual((edge.a, edge.b), ('a#source', 'b'))
        self.assertEqual(edge.offset_ticks, 50*TICKS-800*TICKS_PER_SAMPLE)
        self.assertEqual(edge.support_ticks, ((50*TICKS, 54*TICKS),))
        self.assertFalse(edge.repeat_checked)

    def test_graph_chain_and_unmatched_trimmed_linked_stereo(self):
        plan = base([
            row('a', 'video', 0, 'camera-a/a.mp4', st=20, en=55, ip=2, op=37),
            row('a-audio', 'audio', 0, 'camera-a/a.mp4', st=20, en=55, ip=2, op=37),
            row('b', 'video', 1, 'camera-b/b.mp4', st=10, en=45, op=35),
            row('c', 'video', 2, 'camera-c/c.mp4', st=30, en=65, op=35),
            row('unknown', 'video', 0, 'camera-d/d.mp4', st=2, en=8, ip=4, op=10),
        ])
        matches = [proposal('a', 'b', 1), proposal('b', 'c', 2)]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(landmark_pairs, 'nominate', return_value=matches), \
                patch.object(joint_clock, 'globally_unique', return_value=True), \
                patch.object(timeline_graph.local_pairs, 'nearby_camera_pairs', return_value=[]):
            output = Path(tmp)/'sync.xml'
            report = sync_export(plan, output, probe=lambda p: dict(fake(p), seconds=Fraction(40)))
            xml = ElementTree.parse(output)
        self.assertEqual(report['overlaps'], 2)
        placement = {p['itemId']: p for p in report['placements']}
        self.assertEqual({key: p['startFrame'] for key, p in placement.items()},
                         {'unknown': 50, 'a': 250, 'a-audio': 250, 'b': 275, 'c': 325})
        unknown, = [c for c in xml.findall('.//clipitem') if c.findtext('name') == 'd.mp4']
        self.assertEqual(unknown.findtext('labels/label2'), 'Mango')
        self.assertEqual((unknown.findtext('in'), unknown.findtext('out')), ('100', '250'))
        members = [c for c in xml.findall('.//clipitem') if c.findtext('name') == 'a.mp4']
        self.assertEqual(len(members), 3)
        self.assertTrue(all(len(c.findall('link')) == 3 for c in members))

    def test_remote_repeated_chorus_does_not_produce_a_graph_edge(self):
        from scipy.io.wavfile import write

        rng = np.random.default_rng(117)
        reference = rng.normal(0, .1, 115*RATE).astype('float32')
        chorus = reference[5*RATE:33*RATE].copy()
        reference[65*RATE:93*RATE] = chorus
        samples = dict(a=reference, b=chorus)
        rows = [dict(id=key, identity=key, kind='video', camera=key, name=key,
                     span=len(pcm)//RATE*25, trim_seconds=0)
                for key, pcm in samples.items()]
        # A local verifier within the first occurrence cannot see the second.
        self.assertIsNotNone(landmark_pairs.verify(reference[:50*RATE], chorus, 5.))

        def read(r, start, length):
            return samples[r['id']][round(start*RATE):round((start+length)*RATE)]

        def check(*args):
            return gate(*args, reader=read)

        gate = joint_clock.globally_unique
        match = proposal('a', 'b', 5)
        diagnostics = {}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict('os.environ', {'TIMESYNC_WAVEFORM_CACHE': str(Path(tmp)/'pcm.sqlite')}), \
                patch.object(landmark_pairs, 'nominate', return_value=[match]), \
                patch.object(joint_clock, 'globally_unique', side_effect=check) as audit, \
                patch.object(timeline_graph.local_pairs, 'nearby_camera_pairs', return_value=[]):
            for r in rows:
                key = r['id']
                path = Path(tmp)/f'{key}.wav'
                write(path, RATE, samples[key])
                r.update(path=path, info={'audio': True},
                         seed={'id': key, 'kind': 'video', 'inPoint': t(0)})
            result = timeline_graph.solve(rows, 25, diagnostics)
        audit.assert_called_once()
        self.assertEqual(result.used, ())
        self.assertEqual(diagnostics['repeatGateRejected'], 1)
        self.assertEqual([edge['method'] for edge in diagnostics['rawAudioEdges']], ['landmark'])
