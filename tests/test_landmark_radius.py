import unittest
import numpy as np
from engine.landmark_pairs import RATE, verify

class LandmarkRadiusTests(unittest.TestCase):
    def test_nominated_offset_error_above_old_radius_still_rechecked(self):
        rng=np.random.default_rng(91)
        long=rng.normal(0,.1,35*RATE).astype('float32')
        short=long[9*RATE:17*RATE].copy()
        result=verify(short,long,-8.739)
        self.assertIsNotNone(result)
        self.assertLessEqual(abs(result[0]+9*RATE),1)

    def test_unrelated_audio_remains_rejected(self):
        rng=np.random.default_rng(92)
        a=rng.normal(0,.1,8*RATE).astype('float32')
        b=rng.normal(0,.1,35*RATE).astype('float32')
        self.assertIsNone(verify(a,b,-8.739))
    def test_repeated_audio_remains_ambiguous(self):
        t=np.arange(35*RATE)/RATE
        b=np.sin(2*np.pi*400*t).astype('float32')
        self.assertIsNone(verify(b[9*RATE:17*RATE],b,-8.739))
