import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import timesync


ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def test_estimate_writes_utf8_to_redirected_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "plan.json"
            payload = {"version": 2, "source": {"scope": "project", "items": [], "name": "合成素材"}}
            plan.write_text(json.dumps(payload), encoding="utf-8")
            result = subprocess.check_output(
                [sys.executable, ROOT / "timesync.py", "estimate", plan],
                env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            )
            self.assertEqual(json.loads(result.decode("utf-8"))["source"]["name"], "合成素材")

    def test_timeline_modes_are_forwarded_without_rewriting_arguments(self):
        common = ["plan.json", "out.xml", "--progress", "events.jsonl", "--cancel", "cancel.json"]
        for options in ([], ["--mode", "chapters"], ["--mode=chronology"], ["--mode", "sync"]):
            with self.subTest(options=options), patch("export.manual_timeline.main") as main:
                timesync.main(["sync", *common, *options])
                main.assert_called_once_with([*common, *options], default_mode="sync")

    def test_estimate_matches_the_legacy_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "plan.json"
            plan.write_text(json.dumps({"version": 2, "source": {"scope": "project", "items": []}}))
            legacy = subprocess.check_output([sys.executable, ROOT / "engine/manual_sync.py", plan])
            output = Path(tmp) / "output.json"
            subprocess.run([sys.executable, ROOT / "timesync.py", "estimate", plan, "--output", output], check=True)
            self.assertEqual(json.loads(legacy), json.loads(output.read_bytes()))

    def test_selftest_covers_media_and_matching(self):
        result = subprocess.check_output([sys.executable, ROOT / "timesync.py", "selftest"])
        data = json.loads(result)
        self.assertEqual(data["status"], "ok")
        self.assertTrue(data["ffmpeg"].startswith("ffmpeg version "))
        self.assertTrue(data["ffprobe"].startswith("ffprobe version "))
        self.assertGreater(data["modules"], 30)
