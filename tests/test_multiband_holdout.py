import unittest
import numpy as np
from engine.multiband_verify import inspect,RATE

class HoldoutTests(unittest.TestCase):
    def test_unseen_seeds_and_offsets(self):
        for seed,offset in [(3301,3.17),(3302,5.42),(3303,8.13),(3304,9.37)]:
            rng=np.random.default_rng(seed)
            ref=rng.normal(0,.08,22*RATE).astype('float32')
            start=round(offset*RATE);query=ref[start:start+8*RATE]+rng.normal(0,.02,8*RATE)
            result=inspect(ref,query.astype('float32'))
            self.assertEqual('review_candidate',result['status']);self.assertLess(abs(result['offset']-offset),.002)
    def test_unseen_unrelated_and_far_repetitions(self):
        for seed in (4401,4402,4403,4404):
            rng=np.random.default_rng(seed)
            ref=rng.normal(0,.08,25*RATE).astype('float32')
            query=rng.normal(0,.08,8*RATE).astype('float32')
            self.assertNotEqual('review_candidate',inspect(ref,query)['status'])
            repeated=ref.copy();repeated[16*RATE:24*RATE]=ref[5*RATE:13*RATE]
            self.assertNotEqual('review_candidate',inspect(repeated,ref[5*RATE:13*RATE])['status'])
