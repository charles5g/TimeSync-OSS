"""Run via python3 -m unittest discover -s tests -p 'test_engine*.py'."""
import unittest
from pathlib import Path
import tempfile
import soundfile as sf
import numpy as np

from engine.audit import fresh_positions
from engine.cache import RATE, WIDTH, Windows, centers
from engine.measure import infer_clock, localize, measure
from engine.solve import VALIDATION, check, fit, quality


def observed(index, samples, strength=0.7, alt=.1):
    return dict(index=index, center=(index*100+10)*RATE, offset_samples=samples,
                peak=strength, alternative=alt)


class TimeSyncTests(unittest.TestCase):
    def test_known_offsets_at_native_rate(self):
        rng = np.random.default_rng(880)
        camera = rng.normal(size=2*RATE)
        for offset in (-48011,-801,-240,-1,0,1,240,801,48011):
            with self.subTest(offset=offset):
                center = 2*RATE
                start = center-offset
                mix = rng.normal(scale=.2,size=6*RATE)
                mix[start:start+len(camera)] -= camera
                lag, peak, alt = localize(camera,mix)
                self.assertEqual(center-lag,offset)
                self.assertTrue(quality(dict(peak=peak, alternative=alt)))

    def test_silence_or_repeated_audio_does_not_pass(self):
        snippet = np.random.default_rng(3).normal(size=RATE)
        for audio in (snippet, np.zeros_like(snippet)):
            _, peak, alt = localize(audio, np.tile(audio, 3))
            self.assertFalse(quality(dict(peak=peak, alternative=alt)))

    def test_drift_estimated_but_flagged(self):
        # A 40 ppm difference generates 24 ms movement in 600 seconds.
        obs=[observed(i, -100+192*i) for i in range(7)]
        result=fit(dict(observations=obs),700*RATE)
        self.assertAlmostEqual(result['drift_ppm'],40,places=2)
        self.assertEqual(result['status'],'review')
        self.assertGreater(result['max_residual_ms'],5)

    def test_decode_and_measure_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp)/'source'
            media.mkdir()
            store = Windows(media, Path(tmp)/'cache')
            count = 100*RATE
            camera = np.random.default_rng(662).normal(scale=.1,size=count)
            sf.write(media/'camera.wav',camera,RATE,subtype='PCM_24')
            c = dict(path='camera.wav', audio=[None]*4+[count])
            m = dict(path='mix.wav', audio=[None]*4+[count])
            for shift, slope in [(-48123,0), (47999,0), (124,150e-6)]:
                with self.subTest(shift=shift,slope=slope):
                    samples = np.arange(count)
                    mix = np.interp(shift + samples*(1+slope),samples,camera,left=0,right=0)
                    sf.write(media/'mix.wav',mix,RATE,subtype='PCM_24')
                    measured = fit(measure(store,c,m,0),count)
                    if slope:
                        self.assertAlmostEqual(measured['drift_ppm'],150,delta=5)
                        self.assertEqual(measured['status'],'review')
                    else:
                        self.assertEqual(measured['offset_samples'],shift)
                        self.assertEqual(measured['max_residual_ms'],0)

    def test_holdout_cannot_change_estimate(self):
        r=fit(dict(observations=[observed(i,777) for i in range(7)]),700*RATE)
        self.assertEqual(r['offset_samples'],777)
        self.assertEqual(check(r,[observed(i,1017) for i in range(3)])['status'],'verified_waveform')
        self.assertEqual(check(r,[observed(i,1018) for i in range(3)])['status'],'review')
        self.assertEqual(check(r,[observed(0,777)])['status'],'review')
        self.assertEqual(check(r,[observed(i,777) for i in range(3)],False)['status'],'review')
        self.assertEqual(r['offset_samples'],777)

    def test_no_signal_or_partial_coverage(self):
        r=fit(dict(observations=[observed(i,550,0,0) for i in range(7)]),700*RATE)
        self.assertIsNone(r['offset_samples'])
        self.assertEqual(check(r,[])['status'],'unmatched')
        r=fit(dict(observations=[observed(i,550) for i in range(7)]),1500*RATE)
        self.assertIn('partial_recording', check(r,[observed(i,550) for i in range(3)])['reasons'])

    def test_clock_vote_with_incorrect_recording_date(self):
        cameras=[dict(creation_time=f'2022-02-10T10:{m}:00Z',length=s)
                 for m,s in [('00',300),('08',201),('22',320)]]
        mixes=[dict(date='2020-01-05',creation_time=f'05:{m}:00',audio=[None]*4+[s*RATE])
               for m,s in [('00',301),('08',202)]]
        self.assertLess(infer_clock(cameras,mixes),-300*86400)
        self.assertIsNone(infer_clock(cameras,[]))

    def test_audit_windows_disjoint(self):
        for seconds in [90,100,130,170,220,600,1300]:
            total=seconds*RATE
            c=dict(audio=[None]*4+[total])
            previous=centers(c)+[round(total*f)-WIDTH//2 for f in VALIDATION]
            fresh=fresh_positions(c)
            self.assertGreaterEqual(len(fresh),3)
            for x in fresh:
                self.assertTrue(all(abs(x-y)>=WIDTH for y in previous))
                self.assertGreaterEqual(x,0)
                self.assertLessEqual(x+WIDTH,total)


if __name__=='__main__':
    unittest.main()
