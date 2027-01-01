import unittest
import numpy as np
from engine.anchorless import feature_search,fit_offsets
class AnchorlessTests(unittest.TestCase):
 def test_full_recording_finds_middle_without_clock(self):
  rng=np.random.default_rng(9321);ref=rng.normal(0,.08,40*8000).astype('float32');item=ref[22*8000:30*8000].copy()
  x=feature_search(ref,item);self.assertTrue(x);self.assertLess(abs(x[0]['offset']-22),.2)
 def test_drift_and_jump_are_distinguished(self):
  self.assertEqual('stable',fit_offsets([(0,5.),(10,5.001),(20,5.002)])['status'])
  self.assertEqual('jump',fit_offsets([(0,5.),(10,5.045),(20,5.)])['status'])
 def test_repeated_sound_remains_ambiguous(self):
  rng=np.random.default_rng(412);x=rng.normal(0,.08,8*8000).astype('float32');ref=np.r_[np.zeros(8000),x,np.zeros(8000),x,np.zeros(8000)].astype('float32')
  out=feature_search(ref,x);self.assertTrue(out);self.assertTrue(out[0]['ambiguous'])
 def test_chunked_features_match_unbroken_stft(self):
  from engine.anchorless import features
  from scipy import signal
  rng=np.random.default_rng(224);x=rng.normal(0,.08,7*8000).astype('float32')
  chunk=features(x,chunk_frames=12);all_at_once=features(x,chunk_frames=10000)
  np.testing.assert_allclose(chunk,all_at_once,atol=1e-6)
 def test_preview_runs_without_anchors_and_never_places(self):
  from unittest.mock import patch
  from engine.anchorless import search_rows
  rows=[{'id':'a','camera':'A','kind':'video','span':120,'trim_seconds':0,'info':{'audio':True}}, {'id':'b','camera':'B','kind':'video','span':8,'trim_seconds':0,'info':{'audio':True}}];diag={}
  with patch('engine.anchorless.feature_search',return_value=[{'offset':30.,'score':.8,'remote_score':.2,'ambiguous':False}]):
   x=search_rows(rows,1,diagnostics=diag,reader=lambda r,s,d:np.ones(8*8000,dtype='float32'),check_identity=False)
  self.assertEqual(1,len(x));self.assertEqual('review_only',x[0]['status']);self.assertEqual(30.,x[0]['relativeSeconds']);self.assertEqual(1,diag['anchorless_pairs_searched'])
 def test_thirteen_items_receive_bounded_fair_work(self):
  from unittest.mock import patch
  from engine.anchorless import search_rows
  rows=[{'id':str(i),'camera':str(i%3),'kind':'video','span':8,'trim_seconds':0,'capture':float(i),'info':{'audio':True}} for i in range(13)];diag={}
  with patch('engine.anchorless.feature_search',return_value=[{'offset':0.,'score':.8,'remote_score':.2,'ambiguous':False}]):
   result=search_rows(rows,1,diagnostics=diag,reader=lambda r,s,d:np.ones(8*8000,dtype='float32'),check_identity=False)
  self.assertGreater(len(result),0);self.assertLessEqual(diag['anchorless_pairs_searched'],24);self.assertGreater(diag['anchorless_pairs_deferred'],0)
  touched={v for c in result for v in (c['referenceId'],c['itemId'])};self.assertIn('0',touched);self.assertIn('12',touched)
 def test_partial_overlap_found(self):
  rng=np.random.default_rng(841);whole=rng.normal(0,.08,20*8000).astype('float32');ref=whole[4*8000:16*8000];item=whole[0:8*8000]
  result=feature_search(ref,item);self.assertTrue(result);self.assertLess(abs(result[0]['offset']+4),.2)
 def test_preview_requires_two_unique_holdout_windows(self):
  from engine.anchorless import usable_review
  item={'globalReview':{'searched_all':True,'holdoutOffsetSpreadSeconds':.005,'windows':[{'candidate_score':.2,'remote_score':.1},{'candidate_score':.3,'remote_score':.2}]}}
  self.assertTrue(usable_review(item));item['globalReview']['windows'][1]['remote_score']=.4;self.assertFalse(usable_review(item))
 def test_drift_holdout_insufficient_short_and_detects_constant(self):
  from engine.anchorless import drift_holdout
  rng=np.random.default_rng(842);ref=rng.normal(0,.08,35*8000).astype('float32');item=ref[5*8000:25*8000].copy()
  rows=[{'span':35,'trim_seconds':0,'id':'a'},{'span':20,'trim_seconds':0,'id':'b'}]
  def read(r,start,duration):
   x=ref if r['id']=='a' else item;return x[round(start*8000):round((start+duration)*8000)]
  got=drift_holdout(*rows,5.,1,reader=read);self.assertEqual('stable',got['status']);self.assertLess(abs(got['slope']),1e-6)
  rows[1]['span']=8;self.assertEqual('insufficient',drift_holdout(*rows,5.,1,reader=read)['status'])
 def test_robust_fit_rejects_45ms_path_jump(self):
  from engine.anchorless import fit_offsets
  result=fit_offsets([(0,5.),(15,5.0015),(30,5.003),(45,5.0495),(60,5.006)])
  self.assertEqual('jump',result['status'])
 def test_partial_overlap_repeated_audio_is_marked_ambiguous(self):
  rng=np.random.default_rng(4577);signal=rng.normal(0,.08,8*8000).astype('float32');reference=np.r_[signal,np.zeros(8000),signal].astype('float32');item=signal[:6*8000]
  result=feature_search(reference,item);self.assertTrue(result);self.assertTrue(result[0]['ambiguous'])
 def test_dense_schedule_spreads_first_middle_last_across_cameras(self):
  from unittest.mock import patch
  from engine.anchorless import search_rows
  rows=[{'id':f'{cam}{i:04}','camera':cam,'kind':'video','span':8,'trim_seconds':0,'capture':float(i),'info':{'audio':True}} for cam in 'ABC' for i in range(1000)];diag={}
  with patch('engine.anchorless.feature_search',return_value=[{'offset':0.,'score':.8,'remote_score':.2,'ambiguous':False}]):
   result=search_rows(rows,1,diagnostics=diag,reader=lambda r,s,d:np.ones(8*8000,dtype='float32'),check_identity=False)
  touched={v for c in result for v in (c['referenceId'],c['itemId'])}
  for cam in 'ABC':
   self.assertTrue(any(x.startswith(cam) and int(x[1:])<10 for x in touched));self.assertTrue(any(x.startswith(cam) and int(x[1:])>990 for x in touched));self.assertTrue(any(x.startswith(cam) and 490<int(x[1:])<510 for x in touched))
 def test_thousands_of_distinct_cameras_are_bounded(self):
  from unittest.mock import patch
  from engine.anchorless import search_rows
  rows=[{'id':str(i),'camera':str(i),'kind':'video','span':8,'trim_seconds':0,'capture':float(i),'info':{'audio':True}} for i in range(2002)];diag={}
  with patch('engine.anchorless.feature_search',return_value=[]):
   search_rows(rows,1,diagnostics=diag,reader=lambda r,s,d:np.ones(8*8000,dtype='float32'),check_identity=False)
  self.assertEqual(24,diag['anchorless_pairs_searched']);self.assertEqual(2002*2001//2-24,diag['anchorless_pairs_deferred'])
