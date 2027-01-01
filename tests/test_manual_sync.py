"""Synthetic tests for the non-mutating v2 manual waveform planner."""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf
from scipy import signal

from engine.manual_sync import Audio, RATE, TICKS_PER_SECOND, Unavailable, decode, estimate_with_evidence, partitioned_channel_match, plan_sync, read_channel


def item(id, path, kind="video", in_sec=0, out_sec=None):
    return dict(id=id, name=id, path=str(path), kind=kind, status="pending",
                inPoint=str(round(in_sec * TICKS_PER_SECOND)) if out_sec is not None else None,
                outPoint=str(round(out_sec * TICKS_PER_SECOND)) if out_sec is not None else None)


def plan(rows, scope="project"):
    return dict(version=2, source=dict(scope=scope, items=rows), chapters=[],
                manualOffsetsFrames={}, execution={"status":"not_run"},
                outputs={"policy":"new-sequences-only"})


class CoarseEvidence(unittest.TestCase):
    def test_coarse_fallback_does_not_claim_unverified_item_ranges(self):
        ref = Audio("ref", 0, np.zeros(40 * RATE, dtype=np.float32))
        item_audio = Audio("item", 0, np.zeros(13 * RATE, dtype=np.float32))
        support = []
        with patch("engine.manual_sync.coarse_estimate", return_value=(15 * RATE, .07, 13., 3)):
            _, details = estimate_with_evidence(ref, item_audio, support)
        self.assertEqual(details["mode"], "full_range_coarse_fallback")
        self.assertEqual(support, [])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for media tests")
class SyntheticStereoRegression(unittest.TestCase):
    starts = (2.0, 12.25, .75)
    durations = (32, 14, 38)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rng = np.random.default_rng(1729)
        band = signal.butter(3, [180, 2600], "bandpass", fs=RATE, output="sos")
        scene = signal.sosfilt(band, rng.normal(0, .16, (40 * RATE, 2)), axis=0)
        self.paths = []
        for i, (start, duration) in enumerate(zip(self.starts, self.durations)):
            path = Path(tmp.name) / f"camera-{i}.wav"
            first = round(start * RATE)
            audio = scene[first:first + duration * RATE]
            sf.write(path, audio + rng.normal(0, .002, audio.shape), RATE, subtype="PCM_24")
            self.paths.append(path)

    def test_stereo_paths_in_timeline_and_project(self):
        for scope in ("timeline", "project"):
            with self.subTest(scope=scope):
                rows = [item(str(i), path, in_sec=0, out_sec=duration)
                        for i, (path, duration) in enumerate(zip(self.paths, self.durations))]
                payload = plan(rows, scope)
                payload["referenceId"] = "0"
                execution = plan_sync(payload)["execution"]
                self.assertEqual(execution["status"], "planned")
                offsets = {m["itemId"]: int(m["relativeStartTicks"]) / TICKS_PER_SECOND
                           for m in execution["matches"]}
                for i in (1, 2):
                    self.assertAlmostEqual(offsets[str(i)], self.starts[i] - self.starts[0], delta=.002)

    def test_onepass_accepts_both_stereo_pairs(self):
        from fractions import Fraction
        from engine.onepass import collect

        fps = Fraction(60000, 1001)
        rows = [dict(id=str(i), camera=str(i), path=path, kind="video", span=round(sec * fps),
                     trim_seconds=0, capture=None, info={"audio":{"channels":2}, "seconds":sec})
                for i, (path, sec) in enumerate(zip(self.paths, self.durations))]
        with tempfile.TemporaryDirectory() as tmp:
            evidence = collect(rows, fps, folder=Path(tmp))
        self.assertTrue(evidence.usable)
        offsets = {(e.a, e.b): e.offset_ticks / TICKS_PER_SECOND for e in evidence.edges}
        for i in (1, 2):
            self.assertAlmostEqual(offsets["0", str(i)], self.starts[i] - self.starts[0], delta=float(1 / fps))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for media tests")
class ManualSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        rng = np.random.default_rng(32)
        self.source = signal.sosfilt(signal.butter(3, [150, 2800], 'bandpass',
                                                  fs=RATE, output='sos'),
                                     rng.normal(scale=.2, size=16*RATE))
        self.random = rng.normal(scale=.15, size=12*RATE)

    def wav(self, name, samples):
        p = self.root / name
        sf.write(p, samples, RATE, subtype="PCM_24")
        return p

    def test_known_offset_and_trim_with_unknown_list(self):
        ref = self.wav("camera reference.wav", self.source)
        other = self.wav("recorder.wav", -self.source[3*RATE:13*RATE] * .62)
        unrelated = self.wav("other event.wav", self.random)
        rows = [item("ref", ref, in_sec=1.25, out_sec=14.5),
                item("rec", other, "audio", 0.5, 9),
                item("unrelated", unrelated, "audio", 0, 11),
                item("missing", self.root/"missing.wav", "audio", 0, 10)]
        payload = plan(rows, "timeline")
        initial = copy.deepcopy(payload)
        bytes_before = [p.read_bytes() for p in (ref, other, unrelated)]
        result = plan_sync(payload)
        self.assertEqual(payload, initial)
        self.assertEqual([p.read_bytes() for p in (ref, other, unrelated)], bytes_before)
        e = result["execution"]
        self.assertEqual(e["status"], "partial")
        m, = e["matches"]
        self.assertEqual((m["referenceId"], m["itemId"]), ("ref","rec"))
        self.assertAlmostEqual(int(m["sourceDeltaTicks"])/TICKS_PER_SECOND,3,delta=.001)
        self.assertAlmostEqual(int(m["relativeStartTicks"])/TICKS_PER_SECOND,2.25,delta=.001)
        self.assertEqual({x["itemId"] for x in e["unknown"]}, {"unrelated", "missing"})
        self.assertEqual(e["contentPolicy"], "proposal-only")

    def test_negative_shift_and_project_clip_paths(self):
        ref = self.wav("anchor.wav", self.source[2*RATE:14*RATE])
        other = self.wav("long.wav", self.source)
        e = plan_sync(plan([item("ref", ref), item("rec", other, "audio")]))["execution"]
        self.assertEqual(e["status"], "planned")
        self.assertAlmostEqual(int(e["matches"][0]["sourceDeltaTicks"])/TICKS_PER_SECOND,-2,delta=.001)

    def test_repeated_audio_and_silence_are_not_placed(self):
        ref = self.wav("repeat.wav", np.tile(self.source[:6*RATE], 2))
        other = self.wav("dup.wav", self.source[:6*RATE])
        quiet = self.wav("quiet.wav", np.zeros(8*RATE))
        e = plan_sync(plan([item("ref", ref), item("dup", other, "audio"),
                            item("quiet", quiet, "audio")]))["execution"]
        self.assertEqual(e["status"], "no_matches")
        self.assertEqual(e["matches"], [])
        self.assertEqual(e["unknown"], [
            {"itemId":"dup", "reason":"insufficient_unique_waveform_agreement"},
            {"itemId":"quiet", "reason":"silence_or_very_quiet"},
        ])

    def test_cancelled_mix_with_equivalent_channels_is_matched(self):
        ref = self.wav("cancel.wav", np.column_stack((self.source, -self.source)))
        piece = self.source[3*RATE:15*RATE]
        other = self.wav("stereo.wav", np.column_stack((self.random, piece)))
        before = (ref.read_bytes(), other.read_bytes())
        payload = plan([item("ref", ref, in_sec=0, out_sec=16),
                        item("other", other, in_sec=0, out_sec=12)], "timeline")
        payload["referenceId"] = "ref"
        execution = plan_sync(payload)["execution"]
        self.assertEqual(execution["status"], "planned")
        self.assertAlmostEqual(int(execution["matches"][0]["relativeStartTicks"]) / TICKS_PER_SECOND, 3., delta=.002)
        discovery = execution["matches"][0]["waveformEvidence"]["discoveryRanges"]
        self.assertEqual(len(discovery), 9)
        for window in discovery:
            a, b = (list(map(int, window[k])) for k in ("reference", "item"))
            self.assertEqual(a[1] - a[0], TICKS_PER_SECOND)
            self.assertEqual(b[1] - b[0], TICKS_PER_SECOND)
            self.assertAlmostEqual((a[0] - b[0]) / TICKS_PER_SECOND, 3., delta=.002)
        self.assertEqual((ref.read_bytes(), other.read_bytes()), before)
        payload["source"]["scope"] = "project"
        project = plan_sync(payload)["execution"]
        self.assertEqual(project["status"], "planned")

    def test_direct_channel_matches_pcm16_wav_extraction(self):
        source = self.wav("channels.wav", np.column_stack((self.source, -self.source)))
        extracted = self.root / "left.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source),
                        "-af", "pan=mono|c0=c0", "-ar", str(RATE), "-c:a", "pcm_s16le",
                        str(extracted)], check=True)
        for start in (0, 2.5):
            row = item("channel", source, in_sec=start, out_sec=16)
            direct = read_channel(row, "timeline", 0)
            row["path"] = str(extracted)
            via_wav = decode(row, "timeline")
            np.testing.assert_array_equal(direct.samples, via_wav.samples)

    def test_partitioned_channel_match_uses_disjoint_discovery_and_holdout(self):
        reference = Audio("ref", 0, self.source)
        piece = Audio("other", 0, self.source[3*RATE:15*RATE])
        evidence, detail, ranges = partitioned_channel_match([reference, None], [None, piece])
        self.assertAlmostEqual(evidence[0] / RATE, 3., delta=.002)
        self.assertGreaterEqual(detail["discoveryWindows"], 2)
        self.assertGreaterEqual(detail["holdoutWindows"], 2)
        self.assertTrue(all(int(a[1]) <= int(b[0]) for a, b in zip(ranges, ranges[1:])))

    def test_conflicting_channel_offsets_preserve_original_coarse_candidate(self):
        rng = np.random.default_rng(991)
        other_source = rng.normal(scale=.15, size=16 * RATE)
        ref = self.wav("conflict-ref.wav", np.column_stack((self.source, other_source)))
        other = self.wav("conflict-item.wav", np.column_stack((self.source[2*RATE:14*RATE],
                                                               other_source[4*RATE:16*RATE])))
        payload = plan([item("ref", ref, in_sec=0, out_sec=16),
                        item("other", other, in_sec=0, out_sec=12)], "timeline")
        payload["referenceId"] = "ref"
        calls = 0
        def weak_mix_then_channels(reference, item_audio, support=None, observations=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                return (2 * RATE, .06, 12., 3), {"mode": "full_range_coarse_fallback"}
            return estimate_with_evidence(reference, item_audio, support, observations)
        with patch("engine.manual_sync.estimate_with_evidence", side_effect=weak_mix_then_channels):
            execution = plan_sync(payload)["execution"]
        self.assertEqual(len(execution["matches"]), 1)
        self.assertEqual(execution["matches"][0]["waveformEvidence"]["mode"], "full_range_coarse_fallback")

    def test_failed_channel_decode_preserves_original_coarse_candidate(self):
        ref = self.wav("coarse-ref.wav", self.source)
        other = self.wav("coarse-item.wav", self.random)
        payload = plan([item("ref", ref, in_sec=0, out_sec=16),
                        item("other", other, in_sec=0, out_sec=12)], "timeline")
        payload["referenceId"] = "ref"
        with patch("engine.manual_sync.estimate_with_evidence",
                   return_value=((2 * RATE, .06, 12., 3), {"mode": "full_range_coarse_fallback"})), \
             patch("engine.manual_sync.read_channel", side_effect=Unavailable("decode_or_audio_unavailable")):
            execution = plan_sync(payload)["execution"]
        self.assertEqual(execution["status"], "planned")
        self.assertEqual(execution["matches"][0]["waveformEvidence"]["mode"], "full_range_coarse_fallback")

    def test_explicit_retiming_is_not_placed(self):
        ref = self.wav("anchor.wav", self.source)
        retimed = dict(item("retimed", ref, "audio", 0, 10), speed=0.5)
        payload = plan([item("ref", ref, in_sec=0, out_sec=10), retimed], "timeline")
        e = plan_sync(payload)["execution"]
        self.assertEqual(e["matches"], [])
        self.assertEqual(e["unknown"], [{"itemId":"retimed", "reason":"unsupported_speed"}])

    def test_explicit_reference_and_selection(self):
        ref = self.wav("anchor.wav", self.source[2*RATE:14*RATE])
        other = self.wav("long.wav", self.source)
        payload = plan([item("left-out", other), item("ref", ref),
                        item("rec", other, "audio")])
        payload.update(referenceId="rec", analysisItemIds=["ref", "rec"])
        e = plan_sync(payload)["execution"]
        self.assertEqual(e["anchorId"], "rec")
        self.assertEqual(e["unknown"], [{"itemId":"left-out", "reason":"not_selected"}])
        self.assertAlmostEqual(int(e["matches"][0]["relativeStartTicks"])/TICKS_PER_SECOND,2,delta=.001)
        payload["source"]["items"][2]["path"] = str(self.root/"missing.mov")
        e = plan_sync(payload)["execution"]
        self.assertIsNone(e["anchorId"])
        self.assertEqual(e["matches"], [])
        self.assertIn({"itemId":"ref","reason":"explicit_reference_unavailable"}, e["unknown"])

    def test_cli_does_not_overwrite_input_or_existing_result(self):
        src = self.root/"input.json"
        src.write_text(json.dumps(plan([])))
        out = self.root/"out.json"
        script = Path(__file__).resolve().parents[1]/"engine"/"manual_sync.py"
        command = [sys.executable, str(script), str(src), "--output"]
        self.assertEqual(subprocess.run(command+[str(out)], capture_output=True, cwd=self.root).returncode, 0)
        self.assertEqual(json.loads(out.read_text())["execution"]["status"], "no_matches")
        self.assertNotEqual(subprocess.run(command+[str(out)], capture_output=True, cwd=self.root).returncode, 0)
        self.assertNotEqual(subprocess.run(command+[str(src)], capture_output=True, cwd=self.root).returncode, 0)
        self.assertEqual(json.loads(src.read_text())["execution"]["status"], "not_run")


if __name__ == "__main__":
    unittest.main()
