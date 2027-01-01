import unittest
from engine.joint_clock import predicted_pairs
class JointClockTests(unittest.TestCase):
    def test_index_preserves_midfilm_overlap_and_caps_candidates(self):
        rows=[{'id':'a','camera':'A','kind':'video','span':1200}, {'id':'b','camera':'B','kind':'video','span':30}]
        found=predicted_pairs(rows,{'a':0.,'b':758.},1)
        self.assertEqual([('a','b',758.)],found)
    def test_no_clock_or_same_camera_never_nominates(self):
        rows=[{'id':'a','camera':'A','kind':'video','span':100}, {'id':'b','camera':'A','kind':'video','span':20}]
        self.assertEqual([],predicted_pairs(rows,{'a':0.,'b':2.},1))
        self.assertEqual([],predicted_pairs(rows,{},1))
    def test_nonoverlap_not_proposed(self):
        rows=[{'id':'a','camera':'A','kind':'video','span':20},{'id':'b','camera':'B','kind':'video','span':20}]
        self.assertEqual([],predicted_pairs(rows,{'a':0.,'b':100.},1))
    def test_clock_prediction_never_places_without_waveform(self):
        from unittest.mock import patch
        import numpy as np
        from engine.joint_clock import corroborate
        rows=[{'id':'a','trim_seconds':0,'span':1200},{'id':'b','trim_seconds':0,'span':30}]
        reader=lambda row,start,duration:np.ones(8000*10,dtype='float32')
        with patch('engine.joint_clock.verify',return_value=None):
            self.assertEqual([],corroborate(rows,[('a','b',758.)],1,reader=reader))
    def test_verified_local_offset_converts_to_source_offset(self):
        from unittest.mock import patch
        import numpy as np
        from engine.joint_clock import corroborate
        rows=[{'id':'a','trim_seconds':0,'span':1200},{'id':'b','trim_seconds':0,'span':30}]
        starts=[]
        def reader(row,start,duration):starts.append((row['id'],start));return np.ones(8000*10,dtype='float32')
        with patch('engine.joint_clock.verify',return_value=(5*8000,[(8000,5*8000)],.8,4)), patch('engine.joint_clock.globally_unique',return_value=True):
            out=corroborate(rows,[('a','b',758.)],1,reader=reader)
        self.assertEqual([('a',753.),('b',0.)],starts)
        self.assertEqual(758*254016000000,int(out[0]['relativeStartTicks']))
    def test_real_waveform_refuses_repetition_and_ambiguous_paths(self):
        import numpy as np
        from engine.landmark_pairs import verify,RATE
        rng=np.random.default_rng(7441)
        ref=rng.normal(0,.08,30*RATE).astype('float32');idx=2*RATE+np.arange(20*RATE)
        item=ref[idx];alt=ref[idx+round(.045*RATE)];t=np.arange(len(item))/RATE
        switched=np.where((t//5)%2==0,item+.65*alt,.65*item+alt).astype('float32')
        self.assertIsNotNone(verify(ref,item,2.))
        self.assertIsNone(verify(ref,switched,2.))
        repeated=ref.copy();repeated[15*RATE:23*RATE]=ref[5*RATE:13*RATE]
        self.assertIsNotNone(verify(repeated,ref[5*RATE:13*RATE],5.))  # Local verification alone misses remote repetition.
        from engine.joint_clock import globally_unique
        self.assertFalse(globally_unique({'span':30,'trim_seconds':0},{'span':8,'trim_seconds':0},5.,1,reader=lambda row,start,length:(repeated if row['span']==30 else ref[5*RATE:13*RATE])[round(start*RATE):round((start+length)*RATE)]))
    def test_transitive_clocks_require_distinct_file_evidence_and_reject_cycle(self):
        from export.chronology import trusted_clocks
        rows=[]
        for cam in 'ABC':
            for i in (1,2):
                rows.append({'id':f'{cam}{i}','camera':cam,'kind':'video','name':f'{cam}{i}.mp4','start':i,'capture':1000.+i*100,'trim_seconds':0,'path':f'/{cam}{i}.mp4'})
        def m(a,b,delta):return {'referenceId':a,'itemId':b,'relativeStartTicks':str(delta),'score':.9,'validWindows':4}
        ab=[m('A1','B1',10),m('A2','B2',10)];bc=[m('B1','C1',20),m('B2','C2',20)]
        clock=trusted_clocks(rows,ab+bc,1)
        self.assertAlmostEqual(clock['C1']-clock['A1'],30.)
        self.assertEqual({},trusted_clocks(rows,ab+bc+[m('A1','C1',40),m('A2','C2',40)],1))
        duplicate=trusted_clocks(rows,ab[:1]*4+bc,1)
        self.assertFalse('A1' in duplicate and 'C1' in duplicate)
    def test_second_pass_real_samples_at_758_seconds(self):
        import numpy as np
        from engine.joint_clock import corroborate,RATE
        rng=np.random.default_rng(97221)
        ref=rng.normal(0,.08,780*RATE).astype('float32');item=ref[758*RATE:773*RATE].copy()
        rows=[{'id':'a','trim_seconds':0,'span':780},{'id':'b','trim_seconds':0,'span':15}]
        def reader(row,start,duration):
            source=ref if row['id']=='a' else item
            return source[round(start*RATE):round((start+duration)*RATE)]
        out=corroborate(rows,[('a','b',758.)],1,reader=reader)
        self.assertEqual(1,len(out));self.assertEqual(758*254016000000,int(out[0]['relativeStartTicks']))
    def test_drift_conflict_not_reinterpreted_as_new_constant_offset(self):
        import numpy as np
        from engine.landmark_pairs import verify,RATE
        rng=np.random.default_rng(114097);ref=rng.normal(0,.08,30*RATE).astype('float32')
        n=20*RATE;idx=2*RATE+np.arange(n);drift=np.interp(idx+np.arange(n)*.001,np.arange(len(ref)),ref).astype('float32')
        self.assertIsNone(verify(ref,drift,2.))
    def test_dense_calibrated_candidates_are_bounded_and_reported(self):
        rows=[{'id':'a','camera':'A','kind':'video','span':1000}]+[{'id':str(i),'camera':'B','kind':'video','span':10} for i in range(2002)]
        clocks={'a':0.,**{str(i):float(i%900) for i in range(2002)}};diag={}
        result=predicted_pairs(rows,clocks,1,diagnostics=diag)
        self.assertLessEqual(len(result),16);self.assertGreater(diag['joint_clock_candidates_excluded'],1900)
