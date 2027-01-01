"""Recorder start time from the Broadcast-WAV bext chunk, and local-clock conversion."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import bwf
from export.chronology import local_utc_offset, recorder_capture
from tests import synth_media as S


class BwfTests(unittest.TestCase):
    def wav(self, local, time_reference=0):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name) / 'ZOOM0005.WAV'
        S.write_wav(path, S.speechlike(2, 1))
        S.add_bext(path, local, time_reference)
        return path

    def test_reads_origination_date_time_and_time_reference(self):
        path = self.wav(datetime(2026, 11, 28, 17, 30, 5), 48000 * 100)
        info = bwf.read_bext(path)
        self.assertEqual(('2026-11-28', '17:30:05', 48000 * 100), (info['date'], info['time'], info['time_reference']))
        self.assertEqual(16000, info['sample_rate'])

    def test_plain_wav_has_no_bext(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        path = Path(d.name) / 'a.wav'
        S.write_wav(path, S.speechlike(1, 1))
        self.assertIsNone(bwf.read_bext(path))

    def test_local_wall_clock_is_converted_with_the_zone_not_read_as_utc(self):
        info = dict(date='2026-11-28', time='17:00:00', time_reference=0, sample_rate=48000)
        east8 = 8 * 3600
        self.assertEqual(datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc).timestamp(), bwf.recorder_epoch(info, east8))
        self.assertEqual(datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc).timestamp(), bwf.recorder_epoch(info, 0))

    def test_time_reference_same_moment_refines_but_does_not_double_count(self):
        info = dict(date='2026-11-28', time='17:00:00', time_reference=round((17 * 3600 + .5) * 48000), sample_rate=48000)
        base = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc).timestamp()
        self.assertAlmostEqual(base + .5, bwf.recorder_epoch(info, 8 * 3600), places=3)

    def test_time_reference_that_is_an_offset_is_added(self):
        info = dict(date='2026-11-28', time='17:00:00', time_reference=48000 * 90, sample_rate=48000)
        base = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc).timestamp()
        self.assertAlmostEqual(base + 90, bwf.recorder_epoch(info, 8 * 3600), places=3)

    def test_zone_offset_from_timestamps(self):
        self.assertEqual(8 * 3600, bwf.zone_offset_seconds('2026-11-28T16:00:00+08:00'))
        self.assertEqual(-5 * 3600 - 1800, bwf.zone_offset_seconds('2026-11-28T16:00:00-0530'))
        self.assertIsNone(bwf.zone_offset_seconds('2026-11-28T08:00:00Z'))
        self.assertEqual(3600, bwf.zone_offset_seconds(None, 3600))

    def test_recorder_capture_uses_the_cameras_zone(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        zone = timezone(timedelta(hours=8))
        cam = Path(d.name) / 'c.mp4'
        cam.write_bytes(b'')
        video = dict(kind='video', path=cam, capture=None,
                     info=dict(creation_time='2026-11-28T16:00:00+08:00'))
        self.assertEqual(8 * 3600, local_utc_offset([video]))
        rec = dict(kind='audio', path=Path(d.name) / 'ZOOM0005.WAV',
                   info=dict(creation_time=None, bwf=dict(date='2026-11-28', time='17:00:00',
                                                          time_reference=0, sample_rate=48000)))
        want = datetime(2026, 11, 28, 17, 0, tzinfo=zone).timestamp()
        self.assertEqual(want, recorder_capture(rec, [video, rec]))


if __name__ == '__main__':
    unittest.main()
