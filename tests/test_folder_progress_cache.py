import tempfile
import time
import unittest
from pathlib import Path

import numpy as np
from scipy import signal

from engine.manual_sync import ValidCorrelation
from export.folder_result_cache import restore_or_build
from export.job_progress import Progress


class FolderProgressCache(unittest.TestCase):
    def test_reuse_changes_only_export_token_and_invalidates_changed_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "clip.mp4"
            media.write_bytes(b"first")
            plan = {"source": {"items": [{"path": str(media)}]}}
            calls = []
            def build(output, token):
                calls.append(token)
                output.write_text("<name>sequence " + token + "</name>")
                return {"name": token}
            for token in ("first0", "second0"):
                out = root / (token + ".xml")
                result=restore_or_build(root/"cache.sqlite",plan,out,token,lambda:build(out,token),None)
                self.assertEqual(result["name"],token)
                self.assertEqual(out.read_text(),"<name>sequence "+token+"</name>")
            self.assertEqual(calls,["first0"])
            media.write_bytes(b"modified")
            out = root / "third0.xml"
            restore_or_build(root/"cache.sqlite",plan,out,"third0",lambda:build(out,"third0"),None)
            self.assertEqual(calls,["first0","third0"])

    def test_progress_has_real_counts_and_heartbeat_keeps_count(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"events.jsonl"
            job=Progress(path,None)
            try:
                job.update("scan",1,1,1,3,"clip.mp4")
                time.sleep(.82)
            finally:
                job.close()
            events=[json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual(events.pop()["stage"],"end")       # always the last line
            self.assertGreaterEqual(len(events),2)
            self.assertTrue(events[-1]["heartbeat"])
            self.assertEqual((events[-1]["done"],events[-1]["total"]),(1,3))
            self.assertGreater(events[-1]["remaining_seconds"],0)

    def test_fft_reuse_matches_scipy_for_both_input_precisions(self):
        rng=np.random.default_rng(33)
        hay=rng.normal(size=2173).astype("float32")
        prepared=ValidCorrelation(hay,223)
        for dtype in ("float32","float64"):
            needle=rng.normal(size=223).astype(dtype)
            expected=signal.fftconvolve(hay,needle[::-1],mode="valid")
            np.testing.assert_array_equal(prepared.correlate(needle),expected)
