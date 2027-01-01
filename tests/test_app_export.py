import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from unittest.mock import patch
from xml.etree import ElementTree as ET

from export.app_export import ExportCancelled, export, premiere_xml
from export.app_formats import DIFFERENT_SOUND_MARKER, local_path, read_seconds
from export.manual_timeline import Xml, el
from export.media_timecode import frame_number


def wav(path, reference):
    """A silent, synthetic PCM WAV, with optional BWF sample time reference."""
    def chunk(kind, body):
        return kind + struct.pack("<I", len(body)) + body
    fmt = chunk(b"fmt ", struct.pack("<HHIIHH", 1, 2, 48000, 192000, 4, 16))
    bext = b""
    if reference is not None:
        metadata = bytearray(602)
        metadata[320:338] = b"2000-01-0100:00:00"
        struct.pack_into("<Q", metadata, 338, reference)
        bext = chunk(b"bext", metadata)
    body = b"WAVE" + fmt + bext + chunk(b"data", bytes(192000))
    path.write_bytes(chunk(b"RIFF", body))


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "输出"
        self.output.mkdir()
        self.report = self.root / "report.json"
        self.build = self.root / "build.xml"
        self.media = {}
        self.data = {}
        self.make_build()

    def make_build(self):
        build = Xml(Fraction(25), "合成项目", preserve_stereo=True)
        main = build.make_sequence("总")
        portions = [build.make_sequence(title) for title in ("时段 一 · 1700000000000-aaaaa", "时段 二 · 1700000000000-bbbbb")]
        for index, (fps, code) in enumerate((
            ("24000/1001", "01:00:00:00"), ("25", "03:04:05:06"),
            ("30000/1001", "01:01:00;02"), ("60000/1001", "01:01:00;04"),
        )):
            directory = self.root / f"机位 {index}"
            directory.mkdir()
            path = directory / "同名 &#%.mov"
            path.touch()
            self.media[index] = path
            tag = dict(timecode=code)
            self.data[path] = [
                {"format": {"tags": tag}},
                {"streams": [{"tags": tag}]},
                {"streams": [{"tags": {"timecode": "00:00:00:00"}},
                             {"codec_tag_string": "tmcd", "tags": tag}]},
                {"format": {"tags": tag}},
            ][index]
            info = dict(seconds=10, video=dict(width=1280, height=720, avg_frame_rate=fps),
                        audio=dict(channels=2, sample_rate=48000))
            for sequence, start in ((main, 10 + index), (portions[index // 2], index % 2)):
                picture = build.add(sequence, "V", index, path, info, start, start + 15, 2)
                sound = build.add(sequence, "A", index, path, info, start, start + 15, 2)
                build.link(picture, sound)
                build.fit(picture[0], info["video"])
                if not index:
                    el(el(picture[0], "labels"), "label2", "Mango")
                elif index == 1:
                    el(el(picture[0], "labels"), "label2", "Cerulean")
        for index, reference in enumerate((48017, None)):
            path = self.root / f"录音 {index} &#%.wav"
            wav(path, reference)
            self.media[index + 4] = path
            info = dict(seconds=3, audio=dict(channels=2, sample_rate=48000))
            for sequence in (main, portions[index]):
                build.add(sequence, "A", index + 4, path, info, 0, 20, 1, enabled=not index)
        build.finish(self.build)

    def run_export(self, **kwargs):
        from export.app_formats import probe
        def fixture_probe(path, check_cancel):
            return self.data[path] if path in self.data else probe(path, check_cancel)
        with patch("export.app_formats.probe", side_effect=fixture_probe):
            return export(self.build, self.output, "测试:甲/乙", self.report, **kwargs)

    def assert_premiere_names(self, result, titles):
        before = self.build.read_bytes()
        after = Path(result["files"]["premiere"]).read_bytes()
        sequences = ET.fromstring(after).findall("project/children/sequence")
        self.assertEqual([seq.findtext("name") for seq in sequences], titles)
        # The original main sequence remains byte-for-byte identical apart from its title.
        def main_bytes(data):
            start = data.index(b"<sequence ")
            end = data.index(b"</sequence>", start) + len(b"</sequence>")
            return data[start:end]
        self.assertEqual(main_bytes(after), main_bytes(before).replace(
            "<name>总</name>".encode(), f"<name>{titles[0]}</name>".encode(), 1))

    def write_ranges(self, *ranges):
        path = self.root / "sections.json"
        path.write_text(json.dumps([dict(name=name, start=start, end=end) for name, start, end in ranges]),
                        encoding="utf-8")
        return path

    def test_premiere_only_renames_referenced_nested_clips_by_id(self):
        content = """<?xml version='1.0' encoding='UTF-8'?>
<!DOCTYPE xmeml>
<xmeml version='4'><project><name>同名</name><children>
<!-- Keep this comment and the original whitespace. -->
<sequence id='main'><name>总序列</name><media><video><track>
<clipitem id='nested'><name>同名</name><sequence id='section' /></clipitem>
<clipitem id='media'><name>同名</name><file id='section'><name>同名</name></file></clipitem>
<clipitem id='external'><name>同名</name><sequence id='outside' /></clipitem>
</track></video><audio><track>
<clipitem id='nested-audio'><name>同名</name><sequence id='section'/></clipitem>
</track></audio></media></sequence>
<sequence id='section'><name data-extra='>'>同名</name></sequence>
</children></project></xmeml>
"""
        data = content.replace("\n", "\r\n").encode()
        root = ET.fromstring(data)
        sequences = root.findall("project/children/sequence")
        rewritten = premiere_xml(data, root, list(zip(("项目", "上午 & 下午"), sequences, ([], []))))
        expected = content.replace("<name>总序列</name>", "<name>项目</name>")
        for clip_id in ("nested", "nested-audio"):
            prefix = f"<clipitem id='{clip_id}'><name>"
            expected = expected.replace(prefix + "同名", prefix + "上午 &amp; 下午")
        expected = expected.replace("<name data-extra='>'>同名", "<name data-extra='>'>上午 &amp; 下午")
        self.assertEqual(rewritten, expected.replace("\n", "\r\n").encode())

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe required for the BWF header check")
    def test_roundtrip_and_optional_official_dtd(self):
        before = {path: path.read_bytes() for path in self.media.values()}
        progress = self.root / "progress.jsonl"
        response = self.run_export(progress=progress, sections=self.write_ranges(("时段 一", 0, 12), ("时段 二", 12, 28)))
        self.assertEqual(json.loads(self.report.read_text()), response)
        self.assertEqual(response["clips"], 16)
        self.assertEqual(len(response["sections"]), 2)
        self.assertEqual(len(list(self.output.iterdir())), 4)
        self.assertEqual(json.loads(progress.read_text().splitlines()[-1])["stage"], "end")
        self.assert_premiere_names(response, ["测试:甲/乙", "时段 一", "时段 二"])
        self.assertEqual(before, {path: path.read_bytes() for path in self.media.values()})
        resolve_paths = [response["files"]["resolve"], *(section["resolve"] for section in response["sections"])]
        expected_codes = ["01:00:00:00", "03:04:05:06", "01:01:00;02", "01:01:00;04",
                          "00:00:01:00", "00:00:00:00"]
        for index, output in enumerate(resolve_paths):
            root = ET.parse(output).getroot()
            self.assertEqual([item.tag for item in root], ["sequence"])
            if index == 0:
                self.assertIn("Cerulean", [item.text for item in root.findall(".//labels/label2")])
            records = {local_path(node.findtext("pathurl")): node.find("timecode")
                       for node in root.iter("file") if node.findtext("pathurl")}
            self.assertEqual(len(records), (6, 4, 6)[index])
            for media, tc in records.items():
                key = next(k for k, path in self.media.items() if path == media)
                self.assertEqual(tc.findtext("string"), expected_codes[key])
                self.assertEqual(tc.findtext("displayformat"), "DF" if key in (2, 3) else "NDF")
            if dtd := os.environ.get("TIMESYNC_XMEML_DTD"):
                subprocess.run(["xmllint", "--nonet", "--noout", "--dtdvalid", dtd, output], check=True)
        fcp = ET.parse(response["files"]["fcp"]).getroot()
        self.assertEqual({node.get("frameDuration") for node in fcp.findall("resources/format")},
                         {None, "1001/24000s", "1/25s", "1001/30000s", "1001/60000s"})
        assets = {asset.get("id"): asset for asset in fcp.findall("resources/asset")}
        by_source = {local_path(a.find("media-rep").get("src")): a for a in assets.values()}
        self.assertEqual(read_seconds(by_source[self.media[4]].get("start")), Fraction(48017, 48000))
        self.assertEqual(by_source[self.media[5]].get("start"), "0s")
        projects = fcp.findall("library/event/project")
        self.assertEqual([p.get("name") for p in projects], ["测试.甲_乙", "时段 一", "时段 二"])
        nodes = projects[0].findall("sequence/spine/gap/asset-clip")
        self.assertEqual(len(nodes), 6)
        self.assertEqual(response["warnings"], [])
        self.assertEqual(response["technical"]["fcp_source_in_adjusted"], 21)
        video_nodes = [n for n in nodes if int(n.get("lane")) > 0]
        self.assertEqual(len(video_nodes), 4)
        self.assertTrue(all(n.get("srcEnable") is None for n in video_nodes))
        for i, node in enumerate(video_nodes):
            asset = by_source[self.media[i]]
            self.assertEqual(assets[node.get("ref")], asset)
            self.assertEqual(read_seconds(node.get("offset")), Fraction(10 + i, 25))
            fps = [Fraction(24000, 1001), Fraction(25), Fraction(30000, 1001), Fraction(60000, 1001)][i]
            self.assertEqual(read_seconds(node.get("start")) - read_seconds(asset.get("start")),
                             round(Fraction(2, 25) * fps) / fps)
        self.assertEqual(video_nodes[0].find("marker").get("value"), "待确认")
        self.assertEqual(video_nodes[1].find("marker").get("value"), DIFFERENT_SOUND_MARKER)
        audio = [n for n in nodes if n.get("srcEnable") == "audio"]
        self.assertEqual([n.get("lane") for n in audio], ["-9", "-11"])
        for index, node in enumerate(video_nodes, 1):
            self.assertEqual(node.get("videoRole"), f"video.camera-{index}")
            self.assertEqual(node.get("audioRole"), f"dialogue.camera-{index}")
            components = node.findall("audio-channel-source[@enabled='1']")
            self.assertEqual([(c.get("srcCh"), c.get("outCh")) for c in components], [("1", "L"), ("2", "R")])
        self.assertFalse(fcp.findall(".//timeMap"))
        self.assertTrue(all("colorSpace" not in node.attrib for node in fcp.findall("resources/format")))
        if dtd := os.environ.get("TIMESYNC_FCPXML_DTD"):
            subprocess.run(["xmllint", "--nonet", "--noout", "--dtdvalid", dtd, response["files"]["fcp"]],
                           check=True, capture_output=True)

    def test_41_build_items_become_21_fcp_clips(self):
        xml = Xml(Fraction(25), "41 到 21", preserve_stereo=True)
        sequence = xml.make_sequence("总")
        camera_info = dict(seconds=10, video=dict(width=1920, height=1080, avg_frame_rate="25"),
                           audio=dict(channels=2))
        for i in range(10):
            picture = xml.add(sequence, "V", i % 3, self.media[1], camera_info, i * 15, i * 15 + 10, 0)
            audio = xml.add(sequence, "A", i % 3, self.media[1], camera_info, i * 15, i * 15 + 10, 0)
            xml.link(picture, audio)
        for i in range(11):
            xml.add(sequence, "A", 3, self.media[5], dict(seconds=3, audio=dict(channels=1)),
                    i * 10, i * 10 + 10, 0)
        self.build.unlink()
        xml.finish(self.build)
        result = self.run_export()
        self.assertEqual(result["clips"], 41)
        clips = ET.parse(result["files"]["fcp"]).findall(".//spine/gap/asset-clip")
        self.assertEqual(len(clips), 21)
        self.assertEqual({int(clip.get("lane")) for clip in clips if int(clip.get("lane")) > 0}, {1, 2, 3})
        self.assertEqual(sum(clip.get("srcEnable") is None for clip in clips), 10)

    def test_noncoincident_audio_and_disabled_audio_remain_split(self):
        root = ET.parse(self.build)
        tracks = root.findall("project/children/sequence/media/audio/track")
        tracks[0].find("clipitem/enabled").text = "FALSE"
        audio = tracks[1].find("clipitem")
        audio.find("in").text = "3"
        audio.find("out").text = "18"
        root.write(self.build)
        result = self.run_export()
        fcp = ET.parse(result["files"]["fcp"])
        nodes = fcp.findall("library/event/project")[0].findall("sequence/spine/gap/asset-clip")
        self.assertEqual(len(nodes), 8)
        self.assertEqual(next(n for n in nodes if n.get("lane") == "1").get("srcEnable"), "video")
        self.assertEqual(next(n for n in nodes if n.get("lane") == "-1").get("enabled"), "0")
        self.assertEqual(next(n for n in nodes if n.get("lane") == "-2").get("enabled"), "1")

    def test_custom_section_names_and_count(self):
        for invalid in ((("一", 0, 15), ("二", 14, 20)), (("过长", 0, 29),), (("布尔", False, 8),)):
            with self.assertRaisesRegex(ValueError, "frame interval"):
                self.run_export(sections=self.write_ranges(*invalid))
            self.assertEqual(list(self.output.iterdir()), [])
        result = self.run_export(sections=self.write_ranges(("自定:上午", 0, 12), ("自定/下午 · 现场", 12, 28)))
        expected = ["自定.上午", "自定_下午 · 现场"]
        self.assertEqual([section["name"] for section in result["sections"]], expected)
        self.assert_premiere_names(result, ["测试:甲/乙", *expected])
        for section, title in zip(result["sections"], expected):
            path = Path(section["resolve"])
            self.assertEqual(path.parent, self.output.resolve() / "按时段")
            self.assertEqual(ET.parse(path).findtext("sequence/name"), title)
        projects = ET.parse(result["files"]["fcp"]).findall("library/event/project")
        self.assertEqual([project.get("name") for project in projects[1:]], expected)

    def test_every_section_frame_matches_main_in_all_three_formats(self):
        bounds = [(0, 12), (12, 21), (21, 28)]
        result = self.run_export(sections=self.write_ranges(
            *((f"段 {i}", start, end) for i, (start, end) in enumerate(bounds))))

        def legacy_frames(root, sequence):
            paths = {file.get("id"): local_path(file.findtext("pathurl"))
                     for file in root.iter("file") if file.findtext("pathurl")}
            frames = [set() for _ in range(int(sequence.findtext("duration")))]
            positions = {}
            for kind in ("video", "audio"):
                for lane, track in enumerate(sequence.findall(f"media/{kind}/track"), 1):
                    for index, clip in enumerate(track.findall("clipitem"), 1):
                        positions[clip.get("id")] = (kind, lane, index)
                        path = paths[clip.find("file").get("id")]
                        start, end, source_in = (int(clip.findtext(k)) for k in ("start", "end", "in"))
                        for frame in range(start, end):
                            frames[frame].add((kind, lane, path, source_in + frame - start,
                                               clip.findtext("sourcetrack/trackindex"),
                                               clip.findtext("enabled"), clip.findtext("labels/label2")))
            for link in sequence.findall(".//link"):
                self.assertEqual(positions[link.findtext("linkclipref")],
                                 (link.findtext("mediatype"), int(link.findtext("trackindex")),
                                  int(link.findtext("clipindex"))))
            return frames

        build = ET.parse(self.build).getroot()
        expected = legacy_frames(build, build.find("project/children/sequence"))
        premiere = ET.parse(result["files"]["premiere"]).getroot()
        sequences = premiere.findall("project/children/sequence")
        self.assertEqual(len(sequences), 4)
        self.assertEqual(legacy_frames(premiere, sequences[0]), expected)
        for seq, section, (start, end) in zip(sequences[1:], result["sections"], bounds):
            self.assertEqual(legacy_frames(premiere, seq), expected[start:end])
            resolve = ET.parse(section["resolve"]).getroot()
            self.assertEqual(legacy_frames(resolve, resolve.find("sequence")), expected[start:end])

        def fcp_frames(project):
            sequence = project.find("sequence")
            frames = [set() for _ in range(int(read_seconds(sequence.get("duration")) * 25))]
            for clip in sequence.findall("spine/gap/asset-clip"):
                offset = int(read_seconds(clip.get("offset")) * 25)
                duration = int(read_seconds(clip.get("duration")) * 25)
                start = read_seconds(clip.get("start"))
                video = [("video", clip.get("videoRole"))] if clip.get("srcEnable") != "audio" else []
                audio = [(channel.get("srcCh"), channel.get("outCh"), channel.get("role"))
                         for channel in clip.findall("audio-channel-source[@enabled='1']")]
                for frame in range(duration):
                    for component in video + audio:
                        frames[offset + frame].add((clip.get("ref"), clip.get("lane"), clip.get("enabled"),
                                                    start + Fraction(frame, 25), component))
            return frames

        projects = ET.parse(result["files"]["fcp"]).findall("library/event/project")
        parent = fcp_frames(projects[0])
        self.assertEqual(len(projects), 4)
        for project, (start, end) in zip(projects[1:], bounds):
            self.assertEqual(fcp_frames(project), parent[start:end])

    def test_section_reindexes_links_after_earlier_clips_are_removed(self):
        xml = Xml(Fraction(25), "编号", preserve_stereo=True)
        sequence = xml.make_sequence("总")
        info = dict(seconds=4, video=dict(avg_frame_rate="25", width=1280, height=720), audio=dict(channels=2))
        for start in (0, 20):
            picture = xml.add(sequence, "V", 0, self.media[1], info, start, start + 10, 0)
            audio = xml.add(sequence, "A", 0, self.media[1], info, start, start + 10, 0)
            xml.link(picture, audio)
        self.build.unlink()
        xml.finish(self.build)
        result = self.run_export(sections=self.write_ranges(("首段", 0, 10), ("末段", 21, 30)))
        last = ET.parse(result["sections"][1]["resolve"])
        self.assertEqual([clip.findtext("in") for clip in last.findall(".//clipitem")], ["1", "1", "1"])
        self.assertEqual([link.text for link in last.findall(".//clipindex")], ["1"] * 9)
        self.assertEqual(len({node.get("id") for node in last.findall(".//clipitem")}), 3)

    def test_no_or_one_range_exports_only_main(self):
        for i, ranges in enumerate((None, (), (("单段", 0, 12),))):
            with self.subTest(ranges=ranges):
                self.output = self.root / f"输出{i}"
                self.output.mkdir()
                self.report = self.root / f"report{i}.json"
                result = self.run_export(sections=self.write_ranges(*ranges) if ranges is not None else None)
                self.assertEqual(result["sections"], [])
                self.assertEqual(set(self.output.resolve().iterdir()), {Path(p) for p in result["files"].values()})
                self.assert_premiere_names(result, ["测试:甲/乙"])
                self.assertEqual(len(ET.parse(result["files"]["fcp"]).findall("library/event/project")), 1)

    def test_probe_failures_aggregate_and_zero_is_silent(self):
        def fake(path, _check_cancel):
            if path in (self.media[0], self.media[2]):
                raise OSError("synthetic unreadable file")
            return {}
        with patch("export.app_formats.probe", side_effect=fake):
            result = export(self.build, self.output, "测试", self.report)
        self.assertEqual(result["warnings"], ["2 个素材读不到时间码信息"])
        timecodes = ET.parse(result["files"]["resolve"]).findall(".//file/timecode/string")
        self.assertEqual([tc.text for tc in timecodes].count("00:00:00:00"), 5)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "media tools required")
    def test_real_mov_timecodes(self):
        fixture = Xml(Fraction(25), "时间码")
        timeline = fixture.make_sequence("总")
        inputs = (
            ("25", "02:03:04:05", "NDF"),
            ("30000/1001", "01:01:00;02", "DF"),
            ("24000/1001", "03:04:05:06", "NDF"),
            ("60000/1001", "01:01:00;04", "DF"),
        )
        for index, (fps, code, _) in enumerate(inputs):
            path = self.root / f"小样 {index} &#%.mov"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                            "-i", f"color=size=32x32:rate={fps}", "-t", "1", "-threads", "1",
                            "-c:v", "mpeg4", "-timecode", code, str(path)], check=True)
            fixture.add(timeline, "V", index, path, dict(seconds=1, video={
                "width": 32, "height": 32, "avg_frame_rate": fps}), 0, 10, 0)
        recorder = self.root / "实录 &#%.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                        "-i", "anullsrc=r=48000:cl=stereo", "-t", "1", "-threads", "1",
                        "-c:a", "pcm_s16le", "-write_bext", "1", "-metadata", "time_reference=48017",
                        str(recorder)], check=True)
        fixture.add(timeline, "A", 0, recorder, dict(seconds=1, audio=dict(channels=2)), 0, 10, 0)
        build = self.root / "real.xml"
        fixture.finish(build)
        result = export(build, self.output, "实测", self.report)
        self.assertEqual(result["warnings"], [])
        found = ET.parse(result["files"]["resolve"]).findall(".//file/timecode")
        self.assertEqual([(n.findtext("string"), n.findtext("displayformat")) for n in found],
                         [(code, display) for _, code, display in inputs] + [("00:00:01:00", "NDF")])

    def test_no_overwrite(self):
        path = self.output / "keep"
        path.write_text("keep")
        with self.assertRaises(ValueError):
            self.run_export()
        self.assertEqual(path.read_text(), "keep")
        self.assertFalse(self.report.exists())

    def test_existing_report_and_progress_are_preserved(self):
        self.report.write_text("keep report")
        with self.assertRaises(FileExistsError):
            self.run_export()
        self.assertEqual(self.report.read_text(), "keep report")
        self.report.unlink()
        progress = self.root / "progress"
        progress.write_text("keep progress")
        with self.assertRaises(FileExistsError):
            self.run_export(progress=progress)
        self.assertEqual(progress.read_text(), "keep progress")
        self.assertEqual(list(self.output.iterdir()), [])

    def test_cancel_during_probe_cleans_owned_files(self):
        progress = self.root / "progress"
        cancel = self.root / "cancel"
        def flag(_path, check_cancel):
            cancel.touch()
            check_cancel()
        with patch("export.app_formats.probe", side_effect=flag):
            with self.assertRaises(ExportCancelled):
                export(self.build, self.output, "测试", self.report, progress, cancel)
        self.assertFalse(progress.exists())
        self.assertFalse(self.report.exists())
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertFalse(list(self.root.glob(".timesync-*")))

    def test_report_inside_output(self):
        self.report = self.output / "report.json"
        with self.assertRaisesRegex(ValueError, "outside the output directory"):
            self.run_export()
        self.assertEqual(list(self.output.iterdir()), [])

    def test_external_report_promotion_failure_rolls_back(self):
        def simulate_report_race(*args):
            self.report.write_text("other exporter")
            raise FileExistsError("synthetic failure")
        if os.name == "nt":
            rename = Path.rename
            def rename_or_fail(source, destination):
                if destination == self.report:
                    return simulate_report_race()
                return rename(source, destination)
            failure = patch.object(Path, "rename", rename_or_fail)
        else:
            failure = patch("export.app_export.os.link", side_effect=simulate_report_race)
        with failure:
            with self.assertRaisesRegex(OSError, "synthetic failure"):
                self.run_export(sections=self.write_ranges(("甲", 0, 12), ("乙", 12, 28)))
        self.assertEqual(self.report.read_text(), "other exporter")
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertFalse(list(self.root.glob(".timesync-*")))

    def test_corrupt_staged_readback_prevents_publish(self):
        from export.app_export import write_xml
        def corrupt(path, root):
            result = write_xml(path, root)
            if root.tag == "fcpxml":
                result.find(".//asset-clip").set("offset", "99s")
            return result
        with patch("export.app_export.write_xml", side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, "FCPXML clip readback mismatch"):
                self.run_export()
        self.assertFalse(self.report.exists())
        self.assertEqual(list(self.output.iterdir()), [])

    def test_cli_help_exposes_export(self):
        cli = Path(__file__).resolve().parents[1] / "timesync.py"
        output = subprocess.check_output([sys.executable, str(cli), "export", "--help"], text=True)
        self.assertIn("--output-dir", output)
        self.assertIn("--cancel", output)
        self.assertIn("--sections", output)
        self.assertNotIn("--section-names", output)

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe required for the CLI metadata check")
    def test_cli_success_with_real_ffprobe(self):
        xml = Xml(Fraction(25), "合成录音", preserve_stereo=True)
        sequence = xml.make_sequence("合成录音")
        xml.add(sequence, "A", 0, self.media[4], dict(seconds=1, audio=dict(channels=2)), 0, 20, 0)
        build = self.root / "audio-build.xml"
        xml.finish(build)
        cli = Path(__file__).resolve().parents[1] / "timesync.py"
        subprocess.run([sys.executable, str(cli), "export", str(build), "--output-dir", str(self.output),
                        "--name", "录音", "--report", str(self.report)], check=True)
        result = json.loads(self.report.read_text())
        self.assertTrue(result["ok"])
        self.assertEqual(result["clips"], 2)
        self.assertEqual(result["warnings"], [])
        source = ET.parse(result["files"]["resolve"]).find(".//file/timecode/string")
        self.assertEqual(source.text, "00:00:01:00")

    def test_df_minute_and_tenth_minute_boundaries(self):
        for fps, first, minute_frames, tenth_frames in [
            (Fraction(30000, 1001), 2, 1800, 17982),
            (Fraction(60000, 1001), 4, 3600, 35964),
        ]:
            self.assertEqual(frame_number(f"00:01:00;{first:02d}", fps), (minute_frames, True))
            self.assertEqual(frame_number("00:10:00;00", fps), (tenth_frames, True))
            with self.assertRaises(ValueError):
                frame_number("00:01:00;00", fps)
