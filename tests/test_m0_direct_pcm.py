"""Verify camera PCM reads on platforms without positional file I/O."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from engine import direct_pcm
from engine.runtime import tool_path


class DirectPCMTests(unittest.TestCase):
    def test_fallback_matches_native_probe_and_every_pcm_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.mov"
            subprocess.run([
                tool_path("ffmpeg"), "-nostdin", "-v", "error",
                "-f", "lavfi", "-i", "color=s=64x64:r=25:d=1",
                "-f", "lavfi", "-i", "sine=frequency=719:sample_rate=48000",
                "-t", "1", "-c:v", "mpeg4", "-c:a", "pcm_s16le",
                "-timecode", "01:02:03:04", str(path),
            ], check=True, timeout=30)
            info = direct_pcm.probe(path)
            self.assertEqual(info["timecode"], "01:02:03:04")
            reason, table = direct_pcm.layout(path)
            self.assertIsNone(reason)
            expected = direct_pcm.read_mono(path, table)
            self.assertEqual(len(expected), 48000)
            read = os.read
            with patch.dict(vars(os)):
                vars(os).pop("pread", None)
                with patch.object(os, "read", side_effect=lambda fd, size: read(fd, min(size, 257))):
                    self.assertEqual(direct_pcm.probe(path), info)
                    reason, fallback_table = direct_pcm.layout(path)
                    self.assertIsNone(reason)
                    np.testing.assert_array_equal(direct_pcm.read_mono(path, fallback_table), expected)

    def test_both_read_paths_reassemble_short_reads_and_stop_at_eof(self):
        data = b"prefix\r\n\x1a\xff"
        with tempfile.TemporaryFile() as file:
            file.write(data)
            file.flush()
            fd = file.fileno()

            def short_pread(fd, size, offset):
                self.assertEqual(os.lseek(fd, 0, os.SEEK_CUR), 0)
                return data[offset:offset + min(size, 2)]

            read = os.read
            for positional in (True, False):
                with self.subTest(positional=positional):
                    file.seek(0)
                    with patch.dict(vars(os), {"pread": short_pread}):
                        if not positional:
                            del os.pread
                        with patch.object(os, "read", side_effect=lambda fd, size: read(fd, min(size, 2))):
                            self.assertEqual(direct_pcm._read_at(fd, 4, 1), data[1:5])
                            self.assertEqual(direct_pcm._read_at(fd, 20, 6), data[6:])
                            self.assertEqual(direct_pcm._read_at(fd, 2, len(data)), b"")
