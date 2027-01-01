import time,threading,unittest
from unittest.mock import patch
import numpy as np
from engine.landmark_pairs import independent_span,RATE

class SpanParallelTests(unittest.TestCase):
    def test_independent_recheck_uses_bounded_parallel_reads(self):
        rng=np.random.default_rng(813902)
        samples=rng.normal(0,.08,11*RATE).astype('float32')
        lock=threading.Lock(); active=0; peak=0; calls=[]
        def reader(row,start,seconds):
            nonlocal active,peak
            with lock:
                active+=1;peak=max(peak,active);calls.append(row['id'])
            time.sleep(.03)
            with lock:active-=1
            return samples
        ref={'id':'a','trim_seconds':0};other={'id':'b','trim_seconds':0}
        with patch('engine.landmark_pairs.read_audio',side_effect=reader):
            self.assertTrue(independent_span(ref,other,0,0,250,25))
        self.assertCountEqual(['a','b'],calls)
        self.assertEqual(2,peak)
    def test_failed_read_refuses_match(self):
        ref={'id':'a','trim_seconds':0};other={'id':'b','trim_seconds':0}
        def broken(row,start,seconds):
            if row['id']=='b':raise OSError('decode failure')
            return np.zeros(11*RATE,dtype='float32')
        with patch('engine.landmark_pairs.read_audio',side_effect=broken):
            self.assertFalse(independent_span(ref,other,0,0,250,25))
    def test_missing_audio_refuses_match(self):
        ref={'id':'a','trim_seconds':0};other={'id':'b','trim_seconds':0}
        with patch('engine.landmark_pairs.read_audio',return_value=None):
            self.assertFalse(independent_span(ref,other,0,0,250,25))
