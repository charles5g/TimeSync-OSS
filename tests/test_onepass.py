"""The one-pass engine against synthetic days with known truth, through both entries."""
from fractions import Fraction
from datetime import timedelta
from pathlib import Path
import os
import sys
import tempfile
from threading import Event
import time
import unittest
from xml.etree import ElementTree
from unittest import mock

import numpy as np
from scipy import signal

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import synth_media
from engine import direct_pcm, onepass
from engine.graph_solve import AudioEdge, TICKS_PER_SECOND
from export.folder_sync import build, scan
from export.manual_timeline import SafeExportRefusal, section_export, section_pieces, sync_export

FPS = Fraction(60000, 1001)


def pcm(x):
    x = signal.resample_poly(x, 1, synth_media.RATE // onepass.RATE)
    return np.clip(x * 32767, -32768, 32767).astype(np.int16)


class CompareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = synth_media.speechlike(400, 5)

    def cut(self, start, seconds, seed, **kw):
        r = synth_media.RATE
        return pcm(synth_media.degrade(self.scene[int(start * r):int((start + seconds) * r)], seed, **kw))

    def test_position_is_exact_and_unique(self):
        m = onepass.compare(self.cut(10, 60, 1), self.cut(31.37, 60, 2, noise=.1), 22.9)
        self.assertAlmostEqual(21.37, m.offset, delta=.001)
        self.assertTrue(m.unique)
        self.assertGreater(m.score, onepass.ACCEPT)

    def test_unrelated_sound_is_refused(self):
        m = onepass.compare(self.cut(0, 60, 1), self.cut(200, 60, 2), 0.)
        self.assertFalse(m and m.score >= onepass.ACCEPT and m.unique)

    def test_drift_of_a_hundred_ppm(self):
        m = onepass.compare(self.cut(0, 200, 1), self.cut(20, 160, 2, drift=1e-4), 20.5)
        self.assertGreater(m.score, onepass.ACCEPT)
        self.assertAlmostEqual(20, m.offset, delta=.012)

    def test_repeated_loop_is_not_unique(self):
        loop = np.tile(self.scene[:synth_media.RATE], 60)
        a = pcm(synth_media.degrade(loop, 1, noise=.05))
        b = pcm(synth_media.degrade(loop[:synth_media.RATE * 30], 2, noise=.05))
        self.assertFalse(onepass.compare(a, b, 10.).unique)

    def test_short_take_beside_missing_sound_scores_like_any_other(self):
        """A 2 s take hanging over the end used to look far too certain."""
        worst = 0
        for k in range(12):
            m = onepass.compare(self.cut(5 * k, 2.5, k), self.cut(200 + 11 * k, 10, 50 + k), .2)
            worst = max(worst, m.score if m and m.unique else 0)
        self.assertLess(worst, onepass.ACCEPT)


class ClockProofTests(unittest.TestCase):
    """A few clips, or clips all alike: one freak peak must not decide a camera's clock."""

    def setUp(self):
        scene = synth_media.speechlike(240, 11)
        r = synth_media.RATE
        def clip(name, camera, start, seconds, clock, seed):
            sound = pcm(synth_media.degrade(scene[int(start * r):int((start + seconds) * r)], seed))
            return dict(id=name, camera=camera, source=name, kind="video", time=1e9 + start + clock,
                        seconds=float(seconds), key=name, pcm=sound)
        self.clips = [clip("a1", "A", 10, 50, 0, 1), clip("a2", "A", 120, 40, 0, 2),
                      clip("b1", "B", 25, 50, 5000, 3), clip("b2", "B", 110, 60, 5000, 4)]
        self.features = {c["key"]: onepass.vote_feature(c["pcm"]) for c in self.clips}

    def prove(self, **kw):
        return onepass.prove_clocks(self.clips, self.features, lambda c: c["pcm"], lambda *a: None, **kw)[0]

    def test_clock_far_off_is_found(self):
        group = self.prove()
        self.assertIs(group["A"], group["B"])
        self.assertAlmostEqual(5000, group["A"]["B"] - group["A"]["A"], delta=.1)

    def test_loud_wrong_votes_lose_to_real_comparison(self):
        votes = [(-300., 12., "a1", "b1", 99.), (-300.1, 12., "a2", "b2", 99.), (5000., 1., "a1", "b1", 7.)]
        group = self.prove(group={"A": {"A": 0.}, "B": {"B": 0.}}, ballots={("A", "B"): votes})
        self.assertAlmostEqual(5000, group["A"]["B"] - group["A"]["A"], delta=.1)

    def test_unrelated_cameras_stay_apart(self):
        for c in self.clips:
            if c["camera"] == "B":
                c["pcm"] = pcm(synth_media.degrade(synth_media.speechlike(50, 77), 9))
                self.features[c["key"]] = onepass.vote_feature(c["pcm"])
        group = self.prove()
        self.assertIsNot(group["A"], group["B"])


class RecorderTests(unittest.TestCase):
    def test_drifting_recorder_never_bends_camera_pairs(self):
        rows = [dict(id=i, name=i, kind=k, camera=c, span=s, lane=n) for n, (i, k, c, s) in enumerate(
            [("rec", "audio", "R", 90000), ("A1.MP4", "video", "A", 50000), ("B1.MP4", "video", "B", 600), ("B9.MP4", "video", "B", 600)])]

        def edge(a, b, frames):
            return AudioEdge(a, b, round(Fraction(frames) / FPS * TICKS_PER_SECOND), ((0, 10),), .5, 3, "onepass", True)
        solution, loose = onepass.arrange(rows, [edge("A1.MP4", "B1.MP4", 1000), edge("A1.MP4", "B9.MP4", 40000),
                                                 edge("rec", "A1.MP4", 5000), edge("rec", "B1.MP4", 6000),
                                                 edge("rec", "B9.MP4", 45009)], FPS)   # 9 frames of drift
        p = solution.positions
        self.assertEqual((1000, 40000), (p["B1.MP4"] - p["A1.MP4"], p["B9.MP4"] - p["A1.MP4"]))
        self.assertLessEqual(abs(p["A1.MP4"] - p["rec"] - 5000), 9)
        self.assertEqual([], loose)


class LooseRecorderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = synth_media.speechlike(1200, 11)
        cls.recorder = pcm(cls.scene)
        cls.long_scene = np.concatenate((cls.scene, synth_media.speechlike(600, 12)))
        cls.long_recorder = pcm(cls.long_scene)

    def collect(self, clips, recorder=None):
        sounds = {"rec": self.recorder if recorder is None else recorder, **clips}
        rows = [dict(id=name, path=name, camera="R" if name == "rec" else "A",
                     kind="audio" if name == "rec" else "video",
                     capture=None if name == "rec" else 0., trim_seconds=0.,
                     span=round(FPS * Fraction(len(sound), onepass.RATE)),
                     info={"audio": True, "seconds": len(sound) / onepass.RATE})
                for name, sound in sounds.items()]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                onepass, "load", side_effect=lambda path, *_: (sounds[path.name], False)):
            return onepass.collect(rows, FPS, folder=Path(tmp))

    def placement(self, edge, recorder, clip):
        rows = [dict(id=name, name=name, camera=camera, kind=kind, lane=lane,
                     span=round(FPS * Fraction(len(sound), onepass.RATE)))
                for lane, (name, camera, kind, sound) in enumerate(
                    ((edge.a, "R", "audio", recorder), (edge.b, "A", "video", clip)))]
        solution, loose = onepass.arrange(rows, [edge], FPS)
        self.assertEqual([], loose)
        return float((solution.positions[edge.b] - solution.positions[edge.a]) / FPS)

    def test_unrelated_clips_get_no_edge(self):
        clips = {str(seed): pcm(synth_media.speechlike(seconds, seed))
                 for seed, seconds in enumerate((10, 30, 50, 70, 90) * 4, 100)}
        result = self.collect(clips)
        self.assertEqual(onepass.ACCEPT, result.report["acceptScore"])
        self.assertEqual([], result.edges)

    def test_two_copies_of_a_passage_get_no_edge(self):
        r = synth_media.RATE
        recorder = self.scene[:160 * r].copy()
        recorder[90 * r:120 * r] = recorder[20 * r:50 * r]
        clip = pcm(synth_media.degrade(recorder[20 * r:50 * r], 44))
        recorder = pcm(recorder)
        scores = [onepass.compare(recorder, clip, start).score for start in (20., 90.)]
        self.assertGreater(min(scores), onepass.ACCEPT)
        self.assertLess(max(scores), 2 * min(scores))
        self.assertEqual([], self.collect({"clip": clip}, recorder).edges)

    def test_drift_placements(self):
        r = synth_media.RATE
        start = 400
        cases = [(seconds, ppm) for seconds in (30, 90, 300, 600, 1200)
                 for ppm in (-100, -50, -20, 0, 20, 50, 100)]
        clips = {str((seconds, ppm)): pcm(synth_media.degrade(self.long_scene[start * r:(start + seconds) * r],
                                                            44, drift=ppm * 1e-6)) for seconds, ppm in cases}
        result = self.collect(clips, self.long_recorder)
        edges = {e.b: e for e in result.edges if e.repeat_checked and e.a == "rec"}
        for seconds, ppm in cases:
            with self.subTest(seconds=seconds, ppm=ppm):
                name = str((seconds, ppm))
                offset = self.placement(edges[name], self.long_recorder, clips[name])
                self.assertAlmostEqual(start, offset + seconds * ppm * .5e-6, delta=float(1 / FPS))

    def test_long_unrelated_clips_get_no_edge(self):
        clips = {str(seed): pcm(synth_media.speechlike(seconds, seed))
                 for seed, seconds in enumerate((120, 240, 360, 480, 600) * 4, 300)}
        result = self.collect(clips, self.long_recorder)
        self.assertEqual(onepass.ACCEPT, result.report["acceptScore"])
        self.assertEqual([], result.edges)

    def test_clips_can_extend_past_recorder(self):
        r = synth_media.RATE
        outside = synth_media.speechlike(60, 77)
        clips = {"before": np.concatenate((outside, self.scene[:120 * r])),
                 "after": np.concatenate((self.scene[-120 * r:], outside))}
        clips = {name: pcm(synth_media.degrade(sound, 42)) for name, sound in clips.items()}
        offsets = {e.b: self.placement(e, self.recorder, clips[e.b])
                   for e in self.collect(clips).edges if e.repeat_checked and e.a == "rec"}
        self.assertAlmostEqual(-60., offsets["before"], delta=float(1 / FPS))
        self.assertAlmostEqual(1080., offsets["after"], delta=float(1 / FPS))

        recorder = pcm(self.scene[60 * r:110 * r])
        clip = pcm(synth_media.degrade(self.scene[:180 * r], 42))
        wide_peaks = onepass._wide_peaks

        def piece_only(x, y, **kwargs):
            return wide_peaks(x, y, **kwargs) if "min_shared" in kwargs else []

        with mock.patch.object(onepass, "_wide_peaks", side_effect=piece_only):
            edge, = self.collect({"straddling": clip}, recorder).edges
        self.assertTrue(edge.repeat_checked)
        self.assertAlmostEqual(-60., self.placement(edge, recorder, clip), delta=float(1 / FPS))

    def test_repeated_passage_in_otherwise_unrelated_clip_gets_no_edge(self):
        r = synth_media.RATE
        recorder = self.scene[:400 * r].copy()
        recorder[270 * r:300 * r] = recorder[70 * r:100 * r]
        clip = synth_media.speechlike(120, 92)
        clip[40 * r:70 * r] = recorder[70 * r:100 * r]
        result = self.collect({"clip": pcm(synth_media.degrade(clip, 44))}, pcm(recorder))
        self.assertEqual([], result.edges)

    def test_default_folder_build_places_all_noon_clips(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TIMESYNC_PCM8K_CACHE": tmp + "/pcm"}):
            base = Path(tmp)
            root, truth = synth_media.build_day(base / "day", minutes=20)
            plan = scan(root)["plan"]
            out = base / "TimeSync-chronology-1600000000010-day01.xml"
            report = build(plan, out, cache_path=base / "probe.json")
            self.assertIsNotNone(report["onepass"])
            self.assertEqual([], report["review_label_paths"])
            main = ElementTree.parse(out).find("project/children/sequence")
            at = {clip.findtext("name"): int(clip.findtext("start"))
                  for clip in main.findall("media/*/track/clipitem")}
            origin = at["ZOOM0005.WAV"]
            for name, seconds in truth["noon"].items():
                self.assertAlmostEqual(float(seconds * FPS), at[name] - origin, delta=1, msg=name)
            for scene in ("morning", "evening"):
                (a, x), (b, y) = truth[scene].items()
                self.assertAlmostEqual(float((y - x) * FPS), at[b] - at[a], delta=1, msg=scene)
            self.assertLess(max(at[name] for name in truth["morning"]), origin)
            self.assertGreaterEqual(min(at[name] for name in truth["evening"]), origin + round(1200 * FPS))


class ClockUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = synth_media.speechlike(190, 810)

    def cut(self, start, length, seed=811):
        rate = synth_media.RATE
        return pcm(synth_media.degrade(self.scene[start * rate:(start + length) * rate], seed))

    def run_engine(self, sources, disk=(), progress=None):
        sounds = {Path(path): sound for path, _, _, _, sound in sources}
        rows = [dict(id=key, name=Path(path).name, path=path, camera=camera, kind=kind,
                     capture=1e9 + stamp, trim_seconds=0., lane=0,
                     span=round(FPS * Fraction(len(sound), onepass.RATE)),
                     info={"audio": True, "seconds": len(sound) / onepass.RATE})
                for key, (path, camera, kind, stamp, sound) in enumerate(sources)]

        def load(path, seconds, folder):
            return original(path, seconds, folder) if path in disk else (sounds[path], False)

        original = onepass.load
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(onepass, "load", side_effect=load):
            evidence = onepass.collect(rows, FPS, folder=Path(tmp), progress=progress)
        solution, idle = onepass.arrange(rows, evidence.edges, FPS, clocks=evidence.clocks,
                                        clock_only=evidence.different_sound)
        return evidence, solution, idle

    def test_vote_features_after_quiet_passage(self):
        rate = synth_media.RATE
        source = self.scene.copy()
        source[50 * rate:70 * rate] *= .0001
        feature = onepass.vote_feature(pcm(source))
        unrelated = [onepass._wide_peaks(feature, onepass.vote_feature(pcm(synth_media.speechlike(24, seed))))
                     for seed in range(820, 832)]
        self.assertFalse(any(score >= onepass.DIRECT and min(abs(lag - 70), abs(lag - 46)) < 1
                             for peaks in unrelated for score, lag in peaks))
        score, lag = onepass._wide_peaks(feature, onepass.vote_feature(self.cut(112, 24)), 1)[0]
        self.assertGreater(score, onepass.DIRECT)
        self.assertAlmostEqual(112, lag, delta=.01)
        self.assertEqual(1, len(onepass.vote_feature(np.array([100], dtype=np.int16))))

    def test_distant_recorders_have_independent_clocks(self):
        starts = (10, 48, 105)
        clips = [(f"camera/A{i:04d}.mp4", "camera", "video", at, self.cut(at, 22)) for i, at in enumerate(starts)]
        unchanged = pcm(self.scene)
        noise = pcm(synth_media.speechlike(190, 832))
        with tempfile.TemporaryDirectory() as tmp:
            stereo = Path(tmp) / "left.wav"
            synth_media.write_wav(stereo, np.column_stack((self.scene, np.zeros_like(self.scene))))
            rec = [(str(stereo), "recorders", "audio", 63360., unchanged),
                   ("recorders/second.wav", "recorders", "audio", 63376., unchanged),
                   ("recorders/unrelated.wav", "recorders", "audio", 63380., noise)]
            result, layout, idle = self.run_engine(clips + rec, disk={stereo})
        self.assertEqual([5], [r["id"] for r in idle])
        for i, at in enumerate(starts):
            for recorder in (3, 4):
                self.assertLess(abs(layout.positions[i] - layout.positions[recorder] - at * float(FPS)), 1)
        self.assertAlmostEqual(result.clocks[3], result.clocks[4], delta=.01)
        self.assertNotIn(5, result.clocks)
        self.assertEqual(2, sum(r["proven"] for r in result.report["distantClocks"]))

    def test_recorder_finds_its_only_match_after_250_clips(self):
        sources = [(f"camera/A{i:04d}.mp4", "camera", "video", i * 25,
                    pcm(synth_media.speechlike(9, 1800 + i))) for i in range(250)]
        sources += [("camera/A0250.mp4", "camera", "video", 64, self.cut(64, 9)),
                    ("recorder/R001.wav", "recorder", "audio", 61200, pcm(self.scene))]
        result, layout, idle = self.run_engine(sources)
        self.assertEqual([], idle)
        self.assertEqual({(250, 251)}, {tuple(sorted((e.a, e.b))) for e in result.edges})
        self.assertLess(abs(layout.positions[250] - layout.positions[251] - 64 * float(FPS)), 1)

    def test_single_false_wide_peak_cannot_set_recorder_clock(self):
        self.assertIsNone(onepass._elect([(918., 12., 0, 1, 22.)]))
        sources = [("camera/A001.mp4", "camera", "video", 10, pcm(synth_media.speechlike(22, 834))),
                   ("recorder/R001.wav", "recorder", "audio", 61200, pcm(self.scene))]
        with mock.patch.object(onepass, "_wide_peaks", return_value=[(22., 10.)]):
            evidence, _, idle = self.run_engine(sources)
        self.assertEqual([], evidence.edges)
        self.assertEqual({}, evidence.clocks)
        self.assertEqual([1], [row["id"] for row in idle])

    def test_one_camera_uses_recorder_search_after_local_proof(self):
        sources = [("camera/A001.mp4", "camera", "video", 10, self.cut(10, 22)),
                   ("recorder/R001.wav", "recorder", "audio", 61200, pcm(self.scene))]
        result, layout, idle = self.run_engine(sources)
        self.assertEqual([], idle)
        match, = result.report["distantClocks"]
        self.assertTrue(match["proven"])
        self.assertEqual(1, match["votes"])
        self.assertLess(abs(layout.positions[0] - layout.positions[1] - 10 * float(FPS)), 1)

    def test_recorder_connects_two_independent_camera_groups(self):
        sources = [(f"{camera}/A001.mp4", camera, "video", stamp, self.cut(at, 22))
                   for camera, at, stamp in (("a", 10, 10), ("b", 12, 56),
                                             ("c", 100, 7200), ("d", 102, 7250))]
        sources += [("recorder/R001.wav", "recorder", "audio", 61200, pcm(self.scene)),
                    ("e/A001.mp4", "e", "video", 7200, pcm(synth_media.speechlike(22, 835)))]
        progress = []
        evidence, layout, idle = self.run_engine(sources, progress=lambda *event: progress.append(event))
        self.assertEqual([], idle)
        self.assertEqual([1, 5], sorted(map(len, evidence.report["clocks"])))
        self.assertNotIn(5, evidence.clocks)
        self.assertEqual(2, sum(row["proven"] for row in evidence.report["distantClocks"]))
        values = [done for done, _, _ in progress]
        self.assertEqual(sorted(values), values)
        phases = list(dict.fromkeys(name for _, _, name in progress if name.startswith("按声音")))
        self.assertEqual(["按声音找录音位置", "按声音核对机身时钟"], phases)
        for item, at in enumerate((10, 12, 100, 102)):
            self.assertLess(abs(layout.positions[item] - layout.positions[4] - at * float(FPS)), 1)

    def test_recorder_cancellation_checks_while_waiting_for_a_probe(self):
        sources = [("camera/A001.mp4", "camera", "video", 10, self.cut(10, 22)),
                   ("recorder/R001.wav", "recorder", "audio", 61200, pcm(self.scene))]
        active, release = Event(), Event()
        cancelled_at = []

        def probe(*args, **kwargs):
            if "fft_size" in kwargs:
                active.set()
                release.wait(2.)
            return []

        def progress(done, total, name):
            if active.is_set():
                cancelled_at.append(time.monotonic())
                raise InterruptedError

        try:
            with mock.patch.object(onepass, "_wide_peaks", side_effect=probe):
                with self.assertRaises(InterruptedError):
                    self.run_engine(sources, progress=progress)
            self.assertLess(time.monotonic() - cancelled_at[0], 1.)
        finally:
            release.set()

    def test_prefix_clocks_and_different_sound(self):
        sources = [("mixed/20250101-A001.mp4", "mixed", "video", 10, self.cut(10, 22)),
                   ("mixed/20250101-B001.mp4", "mixed", "video", 105, self.cut(50, 22)),
                   ("peer/C001.mp4", "peer", "video", 10, self.cut(10, 22)),
                   ("peer/C002.mp4", "peer", "video", 50, self.cut(50, 22)),
                   ("mixed/20250101-A002.mp4", "mixed", "video", 105, self.cut(105, 22)),
                   ("peer/C003.mp4", "peer", "video", 105, pcm(synth_media.speechlike(22, 833)))]
        evidence, layout, _ = self.run_engine(sources)
        for a, b in ((0, 2), (1, 3), (4, 5)):
            self.assertEqual(layout.positions[a], layout.positions[b])
        self.assertEqual({4, 5}, evidence.different_sound)
        self.assertEqual(set(), evidence.alone)
        self.assertEqual(0, len(evidence.report["distantClocks"]))
        self.assertAlmostEqual(evidence.clocks[1], evidence.clocks[3], delta=.01)

    def test_folder_exports_clock_overlap_without_review_label(self):
        rate = synth_media.RATE
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TIMESYNC_PCM8K_CACHE": tmp + "/pcm"}):
            base = Path(tmp)
            root = base / "clips"
            shared = self.scene[10 * rate:32 * rate]
            for i, (camera, skew) in enumerate((("A", 0), ("B", 45))):
                folder = root / camera
                folder.mkdir(parents=True)
                for number, at, sound in ((1, 10, shared), (2, 70 + 4 * i, synth_media.speechlike(22, 850 + i))):
                    synth_media.make_mp4(folder / f"{camera}{number:04d}.mp4", sound,
                                         creation=synth_media.EPOCH + timedelta(seconds=at + skew))
            out = base / "TimeSync-chronology-1600000000010-test1.xml"
            summary = build(scan(root)["plan"], out, cache_path=base / "probe.json")
            self.assertEqual([], summary["review_label_paths"])
            self.assertEqual({"A0002.mp4", "B0002.mp4"},
                             {Path(path).name for path in summary["different_sound_paths"]})
            seq = ElementTree.parse(out).find("./project/children/sequence")
            clips = {c.findtext("name"): c for c in seq.findall("media/video/track/clipitem")}
            a, b = clips["A0002.mp4"], clips["B0002.mp4"]
            for clip in (a, b):
                self.assertEqual("Cerulean", clip.findtext("labels/label2"))
            self.assertAlmostEqual(4 * float(FPS), int(b.findtext("start")) - int(a.findtext("start")), delta=1)

    @unittest.skipUnless(hasattr(time, "tzset"), "requires changing the process time zone")
    def test_folder_finds_bwf_recorded_in_a_zone_eight_hours_ahead(self):
        rate = synth_media.RATE
        with tempfile.TemporaryDirectory() as tmp, synth_media.local_timezone("UTC"):
            base = Path(tmp)
            root = base / "clips"
            camera, recorder = root / "camera", root / "recorder"
            camera.mkdir(parents=True)
            recorder.mkdir()
            wav = recorder / "R001.wav"
            synth_media.write_wav(wav, self.scene)
            wall_clock = (synth_media.EPOCH + timedelta(hours=8)).replace(tzinfo=None)
            synth_media.add_bext(wav, wall_clock)
            at = 37
            synth_media.make_mp4(camera / "A001.mp4", self.scene[at * rate:(at + 22) * rate],
                                 creation=synth_media.EPOCH + timedelta(seconds=at))
            out = base / "TimeSync-chronology-1600000000010-test1.xml"
            with mock.patch.dict(os.environ, {"TIMESYNC_PCM8K_CACHE": str(base / "pcm")}):
                summary = build(scan(root)["plan"], out, cache_path=base / "probe.json")
            self.assertEqual([], summary["unplaced_recorders"])
            proof, = [entry for entry in summary["onepass"]["distantClocks"] if entry["proven"]]
            self.assertAlmostEqual(8 * 3600, abs(proof["seconds"]), delta=.01)
            seq = ElementTree.parse(out).find("./project/children/sequence")
            starts = {c.findtext("name"): int(c.findtext("start"))
                      for c in seq.findall("media/*/track/clipitem")}
            self.assertLess(abs(starts["A001.mp4"] - starts["R001.wav"] - at * FPS), 1)


class DayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(synth_media.local_timezone("Asia/Shanghai"))
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(cls.tmp.name)
        env = mock.patch.dict(os.environ, {"TIMESYNC_PCM8K_CACHE": str(base / "pcm")})
        env.start()
        cls.addClassCleanup(env.stop)
        cls.root, cls.truth = synth_media.build_long_day(base / "day")
        cls.plan = scan(cls.root)["plan"]
        cls.events = []
        cls.report = build(cls.plan, base / "TimeSync-chronology-1600000000010-day01.xml",
                           progress=lambda *a: cls.events.append(a[:5]))
        cls.names = {i["id"]: i["name"] for i in cls.plan["source"]["items"]}

    def test_every_camera_clock(self):
        clocks, = self.report["onepass"]["clocks"]
        at = {Path(k).name: v for k, v in clocks.items()}
        for camera, skew in synth_media.LONG_DAY_SKEW.items():
            self.assertAlmostEqual(skew, at["机位" + camera] - at["ZOOM0005.WAV"], delta=.6)

    def test_only_the_clip_nobody_hears_is_left(self):
        self.assertEqual(["A0015.MP4"], [Path(p).name for p in self.report["review_label_paths"]])

    def test_every_pair_is_within_a_frame_of_truth(self):
        checked = 0
        for g in self.report["candidate_diagnostics"]["graphSections"]:
            for e in g["edges"]:
                a, b = (self.truth.get(self.names[e[k]]) for k in ("referenceId", "itemId"))
                if a and b and a["scene"] == b["scene"] and not a["drift"] and not b["drift"]:
                    checked += 1
                    self.assertLessEqual(abs(e["offsetFrames"] - float((b["start"] - a["start"]) * FPS)), 1.1)
        self.assertGreater(checked, 50)

    def test_progress_never_goes_back(self):
        done = [e[3] for e in self.events if e[0] == "audio"]
        self.assertEqual(sorted(done), done)
        self.assertEqual(1000, done[-1])

    def test_second_run_reads_nothing_again(self):
        report = build(self.plan, Path(self.tmp.name) / "TimeSync-chronology-1600000000010-day02.xml")
        self.assertEqual(report["onepass"]["files"], report["onepass"]["cacheHits"])


class TimelineTests(unittest.TestCase):
    def test_current_sequence_uses_the_same_engine(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TIMESYNC_PCM8K_CACHE": tmp + "/pcm"}):
            root, truth = synth_media.build_eight_sources(Path(tmp) / "eight")
            plan = scan(root)["plan"]
            report = sync_export(plan, Path(tmp) / "TimeSync-sync-1600000000012-abcde.xml", output_here=True)
            names = {i["id"]: i["name"] for i in plan["source"]["items"]}
            at = {names[p["itemId"]]: p["startFrame"] for p in report["placements"]}
            origin = at["A0001.MP4"]
            for name, start in truth.items():
                self.assertLessEqual(abs(at[name] - origin - float(start * FPS)), 1.1, name)
            self.assertIn("onepass", report["diagnostics"])

            # Sections: the same main sequence, uncut, plus one sequence per section.
            pictures = sorted((i for i in plan["source"]["items"] if i["kind"] == "video"), key=lambda i: (int(i["start"]), i["id"]))
            plan["segmentAnchors"] = [dict(title="下半场", starts=[pictures[len(pictures) // 2]["id"]])]
            out = Path(tmp) / "TimeSync-chronology-1600000000012-abcdf.xml"
            parts = section_export(plan, out, output_here=True)
            self.assertEqual(report["placements"], parts["placements"])
            self.assertEqual(["01-时段 01 · 1600000000012-abcdf", "02-下半场 · 1600000000012-abcdf"], [c["name"] for c in parts["chapters"]])
            sequences = ElementTree.parse(out).findall("project/children/sequence")
            self.assertEqual(["TimeSync-锚点同步 1600000000012-abcdf", *(c["name"] for c in parts["chapters"])], [s.findtext("name") for s in sequences])
            self.assertEqual(len(plan["source"]["items"]), len(sequences[0].findall("media/*/track/clipitem")))
            with self.assertRaises(SafeExportRefusal):
                section_export(dict(plan, segmentAnchors=[dict(title="x", starts=["nothing"])]), out, output_here=True)

    def test_a_section_shows_what_runs_on_beside_it(self):
        rows = dict(wide=dict(span=5000), a=dict(span=900), b=dict(span=1000), late=dict(span=1000), other=dict(span=9000))
        at = dict(wide=0, a=0, b=1000, late=3000, other=0)
        got = section_pieces([("一", ["wide", "a", "other"]), ("二", ["b", "late"])], at, rows, [{"wide", "a", "b"}], 500)
        self.assertEqual([("wide", 0, 0, 5000), ("a", 0, 0, 900), ("other", 0, 0, 9000), ("b", 1000, 0, 1000)], sorted(got[0][1], key=lambda p: ["wide", "a", "other", "b"].index(p[0])))
        self.assertEqual([("b", 0, 0, 1000), ("late", 2000, 0, 1000), ("wide", 0, 1000, 3000)], sorted(got[1][1]))   # not `other`: nothing ties it to this section


if __name__ == "__main__":
    unittest.main()
