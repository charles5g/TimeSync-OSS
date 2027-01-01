import unittest
import threading,time
from pathlib import Path
from unittest.mock import patch
from engine import local_pairs, manual_sync, landmark_pairs

def rows():
    return [dict(id=str(i),kind='video',name=f'{i:04d}.mp4',camera='AB'[i%2],capture=(i//2)*100, start=i,span=250,trim_seconds=0,path=Path(f'/tmp/{i}.mp4'),info={'audio':{'channels':1}},seed={'id':str(i)}) for i in range(2002)]

class LargeMatching(unittest.TestCase):
    def test_fingerprint_work_is_bounded_and_parallel(self):
        import numpy as np
        state={'active':0,'peak':0};lock=threading.Lock()
        def feature(x):
            with lock:state['active']+=1;state['peak']=max(state['peak'],state['active'])
            time.sleep(.02)
            with lock:state['active']-=1
            return []
        with patch.object(landmark_pairs,'landmarks',side_effect=feature):
            self.assertEqual([],landmark_pairs.nominate(rows()[:8],25,lambda *args:np.ones(5*manual_sync.RATE)))
        self.assertGreater(state['peak'],1);self.assertLessEqual(state['peak'],2)
    def test_nearby_first_middle_last(self):
        def estimate(a,b,s):
            s.append(['0','254016000000']);return (0,.9,10,4),None
        with patch.object(local_pairs,'decode',side_effect=lambda r,s:r['id']), patch.object(local_pairs,'estimate_with_evidence',side_effect=estimate):
            pairs={frozenset((m['referenceId'],m['itemId'])) for m in local_pairs.nearby_camera_pairs(rows(),25,{})}
        for i in (0,1000,2000): self.assertIn(frozenset((str(i),str(i+1))),pairs)
    def test_landmarks_over_850(self):
        import numpy as np
        def reader(r,*a):return np.full(manual_sync.RATE*5,int(r.get('origin_id',r['id']))//2,dtype=np.float32)
        def features(x):return [((int(x[0]),i,0),i*100) for i in range(7)]
        corpus=rows()
        corpus[2001]['capture']=None  # fingerprint matching crosses unrelated or missing clock windows
        with patch.object(landmark_pairs,'landmarks',side_effect=features),patch.object(landmark_pairs,'verify',return_value=(0,[(0,32000)],.9,4)):
            matches=landmark_pairs.nominate(corpus,25,reader)
            pairs={frozenset((m['referenceId'],m['itemId'])) for m in matches}
        self.assertEqual(len(pairs),len(matches))
        for i in (0,1000,2000):self.assertIn(frozenset((str(i),str(i+1))),pairs)
    def test_repeated_landmarks_are_rejected(self):
        import numpy as np
        def reader(r,*a): return np.zeros(manual_sync.RATE*5,dtype=np.float32)
        def features(x):return [((i,0,0),i*100) for i in range(7)]
        with patch.object(landmark_pairs,'landmarks',side_effect=features),patch.object(landmark_pairs,'verify') as verify:
            self.assertEqual([],landmark_pairs.nominate(rows()[:40],25,reader))
            verify.assert_not_called()
    def test_repeated_index_queries_reuse_unchanged_postings(self):
        import numpy as np
        def reader(r,*a):return np.zeros(manual_sync.RATE*5,dtype=np.float32)
        def features(x):return [((i,0,0),i*100) for i in range(7)]
        diagnostics={}
        with patch.object(landmark_pairs,'landmarks',side_effect=features),patch.object(landmark_pairs,'verify',return_value=None):
            self.assertEqual([],landmark_pairs.nominate(rows()[:40],25,reader,diagnostics))
        self.assertGreater(diagnostics['postings_cache_hits'],0)
    def test_long_camera_window_maps_offsets_to_original_source(self):
        import numpy as np
        corpus=rows()[:2];corpus[0]['span']=5000;corpus[1]['span']=250
        def reader(r,*args):
            match=r['origin_id']=='1' or r['window_offset']==150
            return np.full(manual_sync.RATE*5,1 if match else 0,dtype=np.float32)
        def features(x):
            return [((42,i,0),i*100) for i in range(7)] if x[0] else []
        with patch.object(landmark_pairs,'landmarks',side_effect=features),patch.object(landmark_pairs,'verify',return_value=(0,[(0,32000)],.9,4)):
            matches=landmark_pairs.nominate(corpus,25,reader)
        self.assertEqual(1,len(matches))
        self.assertEqual(('1','0',str(-150*manual_sync.TICKS_PER_SECOND)),
                         (matches[0]['referenceId'],matches[0]['itemId'],matches[0]['relativeStartTicks']))
    def test_second_verifier_is_advisory_and_only_on_rejection(self):
        import numpy as np
        from engine import multiband_verify
        corpus=rows()[:2];corpus[0]['span']=250;corpus[1]['span']=750
        def reader(r,*args):return np.ones(int(r['span']/25*manual_sync.RATE),dtype=np.float32)
        def features(x):return [((42,i,0),i*100) for i in range(7)]
        diagnostics={}
        with patch.object(landmark_pairs,'landmarks',side_effect=features),patch.object(landmark_pairs,'verify',return_value=None),patch.object(multiband_verify,'inspect',return_value={'status':'review_candidate','offset':0}):
            self.assertEqual([],landmark_pairs.nominate(corpus,25,reader,diagnostics))
        self.assertEqual('review_only',diagnostics['review_candidates'][0]['status'])
        with patch.object(landmark_pairs,'landmarks',side_effect=features),patch.object(landmark_pairs,'verify',return_value=(0,[(0,32000)],.9,4)),patch.object(multiband_verify,'inspect') as second:
            self.assertEqual(1,len(landmark_pairs.nominate(corpus,25,reader,{})))
            second.assert_not_called()
    def test_short_reference_long_item_maps_signed_offset_and_support(self):
        import numpy as np
        corpus=rows()[:2];corpus[0]['span']=250;corpus[1]['span']=5000
        def reader(r,*args):
            match=r['origin_id']=='0' or r['window_offset']==150
            return np.full(manual_sync.RATE*5,1 if match else 0,dtype=np.float32)
        def features(x):return [((42,i,0),i*100) for i in range(7)] if x[0] else []
        with patch.object(landmark_pairs,'landmarks',side_effect=features),patch.object(landmark_pairs,'verify',return_value=(0,[(0,32000)],.9,4)):
            matches=landmark_pairs.nominate(corpus,25,reader)
        self.assertEqual(1,len(matches))
        self.assertEqual(str(-150*manual_sync.TICKS_PER_SECOND),matches[0]['relativeStartTicks'])
        self.assertEqual(str(150*manual_sync.TICKS_PER_SECOND),matches[0]['verifiedItemRanges'][0][0])
    def test_dense_nearby_search_reports_excluded_window_entries(self):
        corpus=rows()[:40]
        for item in corpus:item['capture']=0
        diagnostics={}
        def estimate(a,b,support):
            support.append(['0',str(manual_sync.TICKS_PER_SECOND)])
            return (0,.9,10,4),None
        with patch.object(local_pairs,'decode',side_effect=lambda r,s:r['id']), patch.object(local_pairs,'estimate_with_evidence',side_effect=estimate):
            matches=list(local_pairs.nearby_camera_pairs(corpus,25,{},diagnostics=diagnostics))
        self.assertTrue(matches)
        self.assertGreater(diagnostics['nearby_window_excluded'],0)

    def test_calibrated_nearby_requires_both_clocks_and_waveform_support(self):
        corpus=rows()[:3]
        for i,row in enumerate(corpus):
            row['camera']=str(i)
            row['capture']=1000*i
            row['span']=250
        checked=set()
        def estimate(first,second,support):
            support.extend([['0','100']])
            return (10,.9,8,4),None
        with patch.object(local_pairs,'decode',side_effect=lambda row,scope:row['id']), \
             patch.object(local_pairs,'estimate_with_evidence',side_effect=estimate):
            matches=list(local_pairs.nearby_camera_pairs(
                corpus,25,{},calibrated={'0':1000,'1':1001},compared=checked))
        self.assertEqual(checked,{('0','1')})
        self.assertEqual([(m['referenceId'],m['itemId']) for m in matches],[('0','1')])
    def test_anchor_after_96(self):
        data={'version':2,'source':{'scope':'project','folderRecorderPolicy':True,'items':[dict(id=str(i),kind='video',path=f'/tmp/{i:04}.mp4') for i in range(2002)]}}
        def decode(r,s):return manual_sync.Audio(r['id'],0,None)
        with patch.object(manual_sync,'decode',side_effect=decode), patch.object(manual_sync,'estimate_with_evidence',return_value=((0,.9,10,4),None)):
            result=manual_sync.plan_sync(data)['execution']
        self.assertEqual(2001,len(result['matches']))
