import unittest
import numpy as np
from scipy import signal
from engine.multiband_verify import inspect,RATE

class MultibandTests(unittest.TestCase):
    def setUp(self):
        self.rng=np.random.default_rng(147)
        self.a=self.rng.normal(0,.08,25*RATE).astype('float32')
        self.b=self.a[7*RATE:15*RATE].copy()
    def test_known_offset(self):
        r=inspect(self.a,self.b)
        self.assertEqual('review_candidate',r['status']);self.assertLess(abs(r['offset']-7),.001)
    def test_unrelated_rejected(self):
        self.assertEqual('unverified',inspect(self.a,self.rng.normal(0,.08,8*RATE).astype('float32'))['status'])
    def test_far_repeated_music_rejected(self):
        a=self.a.copy();a[16*RATE:24*RATE]=self.b
        self.assertEqual('unverified',inspect(a,self.b)['status'])
    def test_periodic_music_does_not_produce_candidate(self):
        t=np.arange(25*RATE)/RATE
        melody=(.1*np.sin(2*np.pi*440*t)+.07*np.sin(2*np.pi*880*t))*((np.floor(t*4)%4)!=0)
        self.assertEqual('unverified',inspect(melody,melody[7*RATE:15*RATE])['status'])
    def test_close_echo_allowed_without_claiming_uniqueness_outside_excerpt(self):
        a=self.a.copy();a[7*RATE+800:15*RATE+800]+=.3*self.b
        self.assertEqual('review_candidate',inspect(a,self.b)['status'])
    def test_inconsistent_windows_rejected(self):
        b=np.r_[self.a[7*RATE:11*RATE],self.a[12*RATE:16*RATE]]
        self.assertNotEqual('review_candidate',inspect(self.a,b)['status'])
    def test_strong_conflicting_frequency_band_is_not_discarded(self):
        low=signal.sosfiltfilt(signal.butter(4,[200,700],btype='bandpass',fs=RATE,output='sos'),self.a)
        high=signal.sosfiltfilt(signal.butter(4,[700,3000],btype='bandpass',fs=RATE,output='sos'),self.a)
        shift=round(.05*RATE)
        q=low[7*RATE+shift:15*RATE+shift]+high[7*RATE:15*RATE]
        self.assertNotEqual('review_candidate',inspect(self.a,q)['status'])
