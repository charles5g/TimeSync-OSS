import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from export.manual_timeline import TICKS, chronology_export


class PictureFit(unittest.TestCase):
    def test_whole_picture_is_shown(self):
        from export.manual_timeline import Xml
        def scale(size, width, height):
            xml = Xml(Fraction(25), 'x')
            xml.size = size
            clip = ET.Element('clipitem')
            xml.fit(clip, dict(width=width, height=height))
            return clip.findtext('filter/effect/parameter/value')
        self.assertEqual('50', scale((1920, 1080), 3840, 2160))
        self.assertEqual('46.875', scale((1920, 1080), 4096, 2160))
        self.assertEqual('28.125', scale((1920, 1080), 2160, 3840))
        self.assertIsNone(scale((1920, 1080), 1920, 1080))
        self.assertIsNone(scale((3840, 2160), 3840, 2160))


class FolderProjectRouting(unittest.TestCase):
    def test_scoped_long_reference_and_batch_late_placements(self):
        self.run_folder_case(False)

    def test_intervening_unmatched_clip_does_not_cut_confirmed_group(self):
        self.run_folder_case(True)

    def run_folder_case(self, intervening_clip):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = []
            for key, camera, start, duration in (
                ("reference", "A", 0, 700), ("first", "B", 150, 8),
                ("second", "B", 180, 8), ("zzoutside", "B", 900, 8),
            ):
                source = root / camera / (key + ".mp4")
                source.parent.mkdir(exist_ok=True)
                source.touch()
                rows.append(dict(id=key, kind="video", path=str(source), name=source.name,
                                 status="pending", start=str(start*TICKS),
                                 end=str((start + duration)*TICKS), inPoint="0",
                                 outPoint=str(duration*TICKS)))
            if intervening_clip:
                filler = dict(rows[-1], id="intervening", name="mid.mp4",
                              path=str(root / "B" / "mid.mp4"))
                Path(filler["path"]).touch()
                rows.append(filler)
            plan = dict(version=2, source=dict(scope="timeline", folderRecorderPolicy=True,
                        items=rows, range=dict(timebase=str(TICKS//25))))

            def probe(path):
                return dict(seconds=Fraction(700 if path.stem == "reference" else 8),
                            video=dict(avg_frame_rate="25/1", width=128, height=72),
                            audio=dict(channels=1, sample_rate=48000),
                            creation_time="2026-11-28T10:00:00+08:00")

            def project_solver(payload):
                self.assertEqual(payload["source"]["scope"], "project")
                self.assertNotIn("folderRecorderPolicy", payload["source"])
                self.assertEqual(payload["referenceId"], "reference")
                self.assertEqual([r["id"] for r in payload["source"]["items"]],
                                 ["reference", "first", "second"])
                matches = [dict(referenceId="reference", itemId=key,
                                relativeStartTicks=str(lag*TICKS), score=score, validWindows=3)
                           for key, lag, score in (("first", 235, .2), ("second", 280, .5))]
                return dict(execution=dict(matches=matches, unknown=[],
                            timingsSeconds=dict(decode=0, coarse=0, refine=0)))

            with patch("engine.folder_project.plan_sync", side_effect=project_solver), \
                 patch("engine.manual_sync.plan_sync", return_value={"execution": {}}), \
                 patch("engine.job_decode_cache.DecodeCache.prewarm"):
                report = chronology_export(plan, root / "out.xml", probe=probe,
                                           local_solve=lambda *args: [],
                                           recorder_solve=lambda *args: [])
            placed = report["candidate_diagnostics"]["projectWaveform"]["accepted"]
            main=ET.parse(root/"out.xml").find("./project/children/sequence")
            clips={clip.findtext("name"):(int(clip.findtext("start")),int(clip.findtext("end")))
                   for clip in main.findall("./media/video/track/clipitem")}
            start=clips["reference.mp4"][0]
            self.assertEqual(clips["reference.mp4"],(start,start+700*25))
            self.assertEqual(clips["first.mp4"],(start+235*25,start+243*25))
            self.assertEqual(clips["second.mp4"],(start+280*25,start+288*25))
            if intervening_clip:
                self.assertIn("mid.mp4",clips)
                self.assertGreaterEqual(clips["mid.mp4"][0],clips["reference.mp4"][1])
            self.assertEqual({m["itemId"]: m["offsetFrames"] for m in placed},
                             {"first": 235*25, "second": 280*25})
            self.assertEqual(report["unique_verified_pairs"], 2)


    def test_verified_prefix_retains_absolute_position(self):
        from engine.folder_project import place_in_chronology
        one=dict(id="one",span=30)
        two=dict(id="two",span=30)
        anchor=dict(id="anchor",span=100)
        short=dict(id="short",span=15)
        blocks=[(30,[(one,0,False),(two,0,True)]),
                (100,[(anchor,0,False)]),(15,[(short,0,False)])]
        modified,accepted=place_in_chronology(blocks,anchor,[(short,60,{})])
        self.assertEqual(modified[0],blocks[0])
        self.assertEqual(len(accepted),1)
        self.assertEqual(sum(n for n,_ in modified),130)
        unchanged,rejected=place_in_chronology(blocks,one,[(short,5,{})])
        self.assertEqual((unchanged,rejected),(blocks,[]))
