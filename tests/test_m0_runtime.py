import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import psutil

from engine import cache, live, manual_sync, onepass, waveform_pcm
from engine.runtime import build_version, source_version
from export import folder_result_cache, folder_sync
from export.job_progress import JobCancelled, Progress


class RuntimeTests(unittest.TestCase):
    def test_source_build_identity_changes_with_either_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for package in ("engine", "export"):
                (root / package).mkdir()
                initial_version = source_version(root)
                python_file = root / package / "synthetic.py"
                python_file.write_text("value = 1")
                first_version = source_version(root)
                self.assertNotEqual(initial_version, first_version)
                python_file.write_text("value = 2")
                changed_version = source_version(root)
                self.assertNotEqual(changed_version, first_version)
                (root / package / "ignored.txt").write_text("not Python source")
                self.assertEqual(source_version(root), changed_version)

    def test_bundle_build_identity_uses_packaging_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build-version.txt").write_text("bundle-revision\n")
            with patch("sys.frozen", True, create=True), patch("sys._MEIPASS", tmp, create=True):
                self.assertEqual(build_version(), "bundle-revision")

    def test_probe_version_comes_from_build(self):
        with patch.object(folder_sync, "BUILD_VERSION", "build-a", create=True):
            first = folder_sync.probe_version()
        with patch.object(folder_sync, "BUILD_VERSION", "build-b", create=True):
            self.assertNotEqual(first, folder_sync.probe_version())

    def test_result_key_includes_build_and_ffmpeg_version(self):
        key = lambda: folder_result_cache.key_for({"source": {"items": []}})[0]
        with patch.object(folder_result_cache, "tool_version", return_value="ffmpeg A", create=True):
            with patch.object(folder_result_cache, "BUILD_VERSION", "build-a", create=True):
                first = key()
            with patch.object(folder_result_cache, "BUILD_VERSION", "build-b", create=True):
                self.assertNotEqual(first, key())
        with patch.object(folder_result_cache, "BUILD_VERSION", "build-a", create=True):
            with patch.object(folder_result_cache, "tool_version", return_value="ffmpeg B", create=True):
                self.assertNotEqual(first, key())

    def test_frozen_tools_are_resolved_inside_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "ffmpeg" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            exe.parent.mkdir()
            exe.touch()
            with patch("sys.frozen", True, create=True), patch("sys._MEIPASS", tmp, create=True):
                self.assertEqual(Path(manual_sync.ffmpeg_executable()), exe)
                self.assertEqual(Path(cache.tool_path("ffmpeg")), exe)
                self.assertEqual(Path(folder_result_cache.tool_path("ffmpeg")), exe)

    def test_windows_cache_defaults_to_local_app_data(self):
        from engine.runtime import cache_dir
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
            os.environ.pop("TIMESYNC_PCM8K_CACHE", None)
            os.environ.pop("TIMESYNC_WAVEFORM_CACHE", None)
            self.assertEqual(cache_dir("win32"), Path(tmp) / "TimeSync")
            with patch("sys.platform", "win32"):
                self.assertEqual(onepass.cache_dir(), Path(tmp) / "TimeSync" / "pcm8k")
                self.assertEqual(waveform_pcm.cache_path(), Path(tmp) / "TimeSync" / "pcm-v1.sqlite")

    def test_cancel_uses_a_flag_without_process_group_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            progress_file, cancel = root / "progress", root / "cancel"
            with patch("os.getpgrp", side_effect=AssertionError("process groups"), create=True):
                progress = Progress(progress_file, cancel)
                try:
                    cancel.touch()
                    with self.assertRaises(JobCancelled):
                        progress.stop_if_cancelled()
                finally:
                    progress.close()
            final = json.loads(progress_file.read_text().splitlines()[-1])
            self.assertEqual(final["stage"], "end")

    def test_legacy_live_stream_sits_beside_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "progress.jsonl"
            progress = Progress(path, None)
            try:
                live.send("wave", i=3, w="15z")
                self.assertEqual(
                    json.loads(Path(str(path) + ".live").read_text(encoding="utf-8")),
                    {"e": "wave", "i": 3, "w": "15z"},
                )
                progress.update("read", 1, 2, 1, 2, "clip", prior=1.0, later=2.0)
                row = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
                self.assertEqual((row["done"], row["total"]), (1, 2))
                self.assertGreater(row["job_remaining_seconds"], 0)
            finally:
                progress.close()
                # The live writer intentionally retains its handle between events.
                with patch.dict(os.environ, {"TIMESYNC_LIVE": os.devnull}):
                    live.send("cleanup")

    def test_watchdog_cancels_a_stalled_job_and_its_child(self):
        fake = """
from pathlib import Path
import subprocess
import sys
import time
from export.job_progress import Progress

root = Path(sys.argv[1])
stage = root / "staged"
job = Progress(root / "events", root / "cancel", temporary=stage)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
(stage / "unpublished.xml").write_text("staged")
print(child.pid, flush=True)
while True:
    try:
        time.sleep(.05)
        raise RuntimeError("simulated recoverable failure")
    except Exception:
        pass
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "staged").mkdir()
            unrelated = root / "existing.xml"
            unrelated.write_text("existing")
            with subprocess.Popen([sys.executable, "-c", fake, tmp], stdout=subprocess.PIPE,
                                  text=True) as job:
                child = None
                try:
                    child = psutil.Process(int(job.stdout.readline()))
                    start = time.monotonic()
                    (root / "cancel").write_text('{"cancel":true}')
                    self.assertEqual(job.wait(timeout=2), 1)
                    self.assertLess(time.monotonic() - start, 2)
                    self.assertFalse(child.is_running())
                finally:
                    if child and child.is_running():
                        child.kill()
                    if job.poll() is None:
                        job.kill()
            self.assertFalse((root / "staged").exists())
            self.assertFalse((root / "unpublished.xml").exists())
            self.assertEqual(unrelated.read_text(), "existing")
            self.assertEqual(json.loads((root / "events").read_text().splitlines()[-1])["stage"], "end")
