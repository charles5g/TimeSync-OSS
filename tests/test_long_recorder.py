"""Regression for a continuous recorder over one hour (no long media fixtures)."""
from pathlib import Path
import unittest
from unittest.mock import patch

from engine import recorder_locator as recorder


class LongRecorderTests(unittest.TestCase):
    def sample(self, second, *, repeated=False):
        wav=dict(id='rec',kind='audio',path=Path('original.WAV'),audio={},
                 span=4200*25,trim_seconds=0,start=0)
        wav['audio']['disabled']=False
        cam=dict(id='cam',kind='video',path=Path('camera.MP4'),info={'audio':{}},
                 span=45*25,trim_seconds=0,start=0)
        cam['info']['audio']['channels']=2
        reads=[]
        available=[second, second-300] if repeated else [second]
        def read(row,start,length):
            if row['kind']=='audio':
                reads.append((start,length))
                return (start,length)
            return 'camera data'
        def match(chunk,features,pcm,cam_start):
            start,length=chunk
            past=[n for n in available if start<=n and n+45<=start+length]
            if not past:return None
            n=past[0]-start
            return dict(relativeStartTicks=str(-round(n*recorder.TICKS)),
                        verifiedItemRanges=[[str(round((n+1)*recorder.TICKS)),
                                             str(round((n+30)*recorder.TICKS))]],
                        score=.82,validWindows=5)
        with patch.object(recorder,'read_audio',side_effect=read), \
             patch.object(recorder,'index',return_value='feature data'), \
             patch.object(recorder,'match_excerpt',side_effect=match):
            matches=recorder.recorder_pairs([cam,wav],25,windowed=True)
        return matches,reads

    def test_offset_and_proof_are_absolute_after_one_hour(self):
        matches,reads=self.sample(3733)
        self.assertEqual(len(matches),1)
        self.assertEqual(int(matches[0]['relativeStartTicks']),-3733*recorder.TICKS)
        self.assertEqual(int(matches[0]['verifiedItemRanges'][0][0]),3734*recorder.TICKS)
        self.assertTrue(all(length<=720 for _,length in reads),reads)

    def test_overlap_seam_does_not_duplicate_a_match(self):
        matches,reads=self.sample(665)
        self.assertEqual(len(matches),1)
        self.assertTrue(max(length for _,length in reads)<=720)

    def test_ambiguous_distinct_recorder_positions_not_joined(self):
        matches,_=self.sample(883,repeated=True)
        self.assertEqual(matches,[])

    def test_third_recording_gets_first_pass_even_with_only_short_camera(self):
        recs=[dict(id=str(n),kind='audio',path=Path(f'{n}.WAV'),audio={'channels':2},
                   span=(540-60*n)*25,trim_seconds=0,start=0) for n in range(3)]
        cam=dict(id='brief',kind='video',path=Path('camera.MP4'),info={'audio':{'channels':2}},
                 span=19*25,trim_seconds=0,start=0)
        def read(row,start,length):
            return row['id']
        def match(pcm,prepared,camera,st):
            if pcm!='2' or camera!='brief':return None
            return dict(relativeStartTicks=str(-70*recorder.TICKS),
                        verifiedItemRanges=[[str(71*recorder.TICKS),str(83*recorder.TICKS)]],
                        validWindows=5,score=.85)
        report={}
        with patch.object(recorder,'read_audio',side_effect=read), \
             patch.object(recorder,'index',return_value='features'), \
             patch.object(recorder,'match_excerpt',side_effect=match):
            matches=recorder.recorder_pairs([*recs,cam],25,windowed=True,diagnostics=report)
        self.assertEqual([m['itemId'] for m in matches],['2'])
        self.assertTrue(all(report[str(n)]['searched_windows']==1 for n in range(3)))
        self.assertEqual(report['0']['status'],'searched_no_evidence')
        self.assertEqual(report['2']['status'],'proposed')

    def test_folder_budget_counts_work_and_keeps_each_selected_camera_in_all_windows(self):
        wav=dict(id='rec',kind='audio',path=Path('original.WAV'),audio={'channels':2},
                 span=4131*25,trim_seconds=0,start=0)
        cameras=[dict(id=str(i),kind='video',path=Path(f'{i}.MP4'),info={'audio':{'channels':2}},
                      span=50*25,trim_seconds=0,start=i) for i in range(40)]
        updates=[]
        with patch.object(recorder,'read_audio',return_value='PCM') as read, \
                patch.object(recorder,'index',return_value='features'), \
                patch.object(recorder,'match_excerpt',return_value=None) as compare:
            report={}
            self.assertEqual(recorder.recorder_pairs([wav,*cameras],25,windowed=True,
                diagnostics=report,bounded=True,progress=lambda *row:updates.append(row)),[])
        self.assertEqual(report['rec']['candidate_cameras'],12)
        self.assertEqual(compare.call_count,7*12)
        self.assertEqual(read.call_count,7+12)
        self.assertEqual([row[0] for row in updates],list(range(92)))
        self.assertEqual({row[1] for row in updates},{91})

    def test_short_reference_real_audio_requires_independent_waveform(self):
        import numpy as np
        rng=np.random.default_rng(412)
        rate=recorder.RATE
        # Non-periodic broad-band audio with time-varying energy.
        reference=(rng.normal(size=48*rate)*np.repeat(rng.uniform(.2,1.,480),rate//10)).astype('float32')
        start=21*rate
        clip=reference[start:start+19*rate]*.6
        prepared=recorder.index(reference)
        match=recorder.match_excerpt(reference,prepared,clip)
        self.assertIsNotNone(match)
        self.assertAlmostEqual(int(match['relativeStartTicks'])/recorder.TICKS,-21,places=3)
        unrelated=rng.normal(size=len(clip)).astype('float32')
        self.assertIsNone(recorder.match_excerpt(reference,prepared,unrelated))

    def test_budget_and_decode_failures_are_not_reported_as_no_evidence(self):
        recs=[dict(id=str(n),kind='audio',path=Path(f'{n}.WAV'),audio={'channels':2},
                   span=60*25,trim_seconds=0,start=n) for n in range(9)]
        cam=dict(id='camera',kind='video',path=Path('camera.MP4'),info={'audio':{'channels':2}},
                 span=45*25,trim_seconds=0,start=0)
        report={}
        with patch.object(recorder,'read_audio',return_value=None):
            self.assertEqual(recorder.recorder_pairs([*recs,cam],25,windowed=True,diagnostics=report),[])
        self.assertEqual(report['8']['status'],'not_searched_budget')
        self.assertEqual(report['0']['status'],'not_compared')
        self.assertEqual(report['0']['searched_windows'],0)
