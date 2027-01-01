import unittest
import tempfile
from pathlib import Path
import numpy as np
from engine.global_review import audit, audit_candidates

class GlobalReviewTests(unittest.TestCase):
    def test_unique_long_short_and_repeated_playback(self):
        rng=np.random.default_rng(7301)
        ref=rng.normal(0,.1,80*8000).astype('float32')
        item=ref[30*8000:38*8000].copy()
        def reader(row,start,length):return row['audio'][round(start*8000):round((start+length)*8000)]
        a={'audio':ref,'duration':80};b={'audio':item,'duration':8}
        result=audit(a,b,30,reader=reader,check_identity=False,chunk_seconds=20)
        self.assertEqual('complete',result['status']);self.assertEqual(2,len(result['windows']))
        for w in result['windows']:
            self.assertGreater(w['candidate_score'],.99);self.assertLess(w['remote_score'],.2)
        repeated=ref.copy();repeated[60*8000:68*8000]=item
        result=audit({'audio':repeated,'duration':80},b,30,reader=reader,check_identity=False,chunk_seconds=20)
        self.assertTrue(all(w['remote_score']>.99 for w in result['windows']))
    def test_outside_overlap_and_insufficient_holdout_are_not_approved(self):
        a={'audio':np.ones(80*8000,dtype='float32'),'duration':80}
        b={'audio':np.ones(8*8000,dtype='float32'),'duration':8}
        reader=lambda r,start,length:r['audio'][round(start*8000):round((start+length)*8000)]
        self.assertNotEqual('complete',audit(a,b,100,reader=reader,check_identity=False)['status'])
        self.assertEqual('holdout_outside_overlap',audit(a,b,-6,reader=reader,check_identity=False)['status'])
    def test_only_candidates_receive_bounded_review_in_trimmed_coordinates(self):
        rows=[{'id':'r','path':'/tmp/r','trim_seconds':12,'span':2500},
              {'id':'q','path':'/tmp/q','trim_seconds':3,'span':250}]
        candidates=[{'referenceId':'r','itemId':'q','relativeSeconds':40},
                    {'referenceId':'r','itemId':'q','relativeSeconds':41}]
        seen=[]
        def fake(ref,item,offset,reader):
            seen.append((ref['trim'],item['trim'],offset))
            return {'status':'complete','searched_all':True,'decision':'review_only'}
        audit_candidates(candidates,rows,25,budget=1,auditor=fake)
        self.assertEqual([(12.,3.,31.)],seen)
        self.assertEqual('review_only',candidates[0]['globalReview']['decision'])
        self.assertEqual('not_searched_budget',candidates[1]['globalReview']['status'])
    def test_unseen_unrelated_audio_and_far_repeats(self):
        reader=lambda r,start,length:r['audio'][round(start*8000):round((start+length)*8000)]
        for seed in (8407,8408,8409):
            rng=np.random.default_rng(seed)
            ref=rng.normal(0,.1,45*8000).astype('float32')
            unrelated=rng.normal(0,.1,8*8000).astype('float32')
            result=audit({'audio':ref,'duration':45},{'audio':unrelated,'duration':8},10,reader=reader,check_identity=False,chunk_seconds=15)
            self.assertTrue(all(w['remote_score']>w['candidate_score'] for w in result['windows']))
            q=ref[10*8000:18*8000].copy();ref[30*8000:38*8000]=q
            result=audit({'audio':ref,'duration':45},{'audio':q,'duration':8},10,reader=reader,check_identity=False,chunk_seconds=15)
            self.assertTrue(all(w['remote_score']>.99 for w in result['windows']))
    def test_changed_source_cannot_report_completed_search(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'r';q=Path(d)/'q';p.write_bytes(b'a');q.write_bytes(b'a')
            rng=np.random.default_rng(993);data=rng.normal(0,.1,25*8000).astype('float32')
            ref={'path':p,'duration':25};item={'path':q,'duration':8}
            def reader(row,start,length):
                if row is ref:p.write_bytes(b'changed')
                return data[round(start*8000):round((start+length)*8000)]
            self.assertEqual('source_changed',audit(ref,item,2,reader=reader,chunk_seconds=10)['status'])
