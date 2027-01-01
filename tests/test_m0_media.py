"""Compare the LGPL tools to a full FFmpeg using generated media only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from engine import manual_sync
from export import manual_timeline


CASES = [
    ("ac3.mts", "libx264", "ac3", ["-mpegts_m2ts_mode", "1"]),
    ("lpcm.mts", "libx264", "pcm_bluray", ["-mpegts_m2ts_mode", "1"]),
    ("ac3.m2ts", "libx264", "ac3", ["-mpegts_m2ts_mode", "1"]),
    ("lpcm.m2ts", "libx264", "pcm_bluray", ["-mpegts_m2ts_mode", "1"]),
    ("mpeg2.mxf", "mpeg2video", "pcm_s24le", ["-pix_fmt", "yuv422p"]),
    ("h264.mxf", "libx264", "pcm_s24le", ["-g", "1"]),
    ("prores.mov", "prores_ks", "pcm_s24le", ["-pix_fmt", "yuv422p10le"]),
    ("hevc.mp4", "libx265", "aac", ["-x265-params", "pools=1:frame-threads=1"]),
    ("adpcm.avi", "mpeg4", "adpcm_ms", []),
    ("pcm16.wav", None, "pcm_s16le", []),
    ("pcm24.wav", None, "pcm_s24le", []),
    ("float32.wav", None, "pcm_f32le", []),
    ("rf64.wav", None, "pcm_s24le", ["-rf64", "always"]),
    ("adpcm.wav", None, "adpcm_ima_wav", []),
    ("pcm.aiff", None, "pcm_s16be", []),
    ("pcm.caf", None, "pcm_s24le", []),
    ("audio.flac", None, "flac", []),
    ("audio.mp3", None, "libmp3lame", []),
    ("audio.m4a", None, "aac", []),
]


def read_media(path, tools):
    with patch.object(manual_timeline, "tool_path", tools):
        info = manual_timeline.media_info(path)
    # Some FFprobe releases include empty side-data entries despite -show_entries.
    for stream in (info["video"], info["audio"]):
        if stream and stream.get("side_data_list") and all(not item for item in stream["side_data_list"]):
            stream.pop("side_data_list")
    with patch.object(manual_sync, "tool_path", tools):
        pcm = manual_sync.read_pcm(path, 0, 1, manual_sync.RATE, "s16le",
                                   manual_sync.media_signature(path.stat()))
    return info, pcm


@unittest.skipUnless(os.environ.get("TIMESYNC_MINIMAL_TOOLS"), "Set TIMESYNC_MINIMAL_TOOLS for codec comparison")
class MediaCompatibilityTests(unittest.TestCase):
    def test_minimal_lgpl_probe_and_audio_match_full_ffmpeg(self):
        full = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe")}
        self.assertTrue(all(full.values()), "Full FFmpeg and FFprobe are needed")
        suffix = ".exe" if os.name == "nt" else ""
        minimal = Path(os.environ["TIMESYNC_MINIMAL_TOOLS"]).resolve()
        reference_dir = os.environ.get("TIMESYNC_REFERENCE_TOOLS")
        reference = ({name: str(Path(reference_dir).resolve() / (name + suffix)) for name in full}
                     if reference_dir else full)
        encoders = subprocess.check_output([full["ffmpeg"], "-hide_banner", "-encoders"], text=True)
        available = {line.split()[1] for line in encoders.splitlines()
                     if line.startswith((" V", " A")) and len(line.split()) > 2}
        with tempfile.TemporaryDirectory() as tmp:
            for name, video, audio, options in CASES:
                with self.subTest(media=name):
                    missing = {video, audio} - available - {None}
                    if missing:
                        self.skipTest("Full FFmpeg encoders unavailable: " + ", ".join(sorted(missing)))
                    path = Path(tmp) / name
                    inputs = ["-f", "lavfi", "-i", "sine=frequency=719:sample_rate=48000"]
                    codecs = ["-c:a", audio, "-ac", "2"]
                    if video:
                        inputs += ["-f", "lavfi", "-i", "color=s=160x96:r=25:d=1"]
                        codecs += ["-c:v", video, "-threads:v", "1"]
                    cmd = [full["ffmpeg"], "-nostdin", "-hide_banner", "-loglevel", "error",
                           *inputs, *codecs, *options, "-t", "1", str(path)]
                    encoded = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                    self.assertEqual(encoded.returncode, 0, encoded.stderr.replace(str(path), name))
                    expected_info, expected_pcm = read_media(path, reference.__getitem__)
                    actual_info, actual_pcm = read_media(path, lambda tool: str(minimal / (tool + suffix)))
                    self.assertEqual(expected_info, actual_info)
                    self.assertEqual(expected_pcm.shape, actual_pcm.shape)
                    self.assertGreater(len(actual_pcm), 7000)
                    delta = np.max(np.abs(expected_pcm.astype(np.int32) - actual_pcm))
                    print(json.dumps({"fixture": name, "video": actual_info["video"],
                                      "samples": len(actual_pcm), "max_s16_difference": int(delta)}))
                    np.testing.assert_array_equal(expected_pcm, actual_pcm)
