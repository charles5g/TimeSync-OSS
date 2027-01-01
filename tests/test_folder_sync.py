import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as E
from unittest.mock import patch

from export.folder_sync import FolderError, build, mark_review_media, media_files, scan
from export.manual_timeline import SafeExportRefusal, chronology_export

# name -> (capture "HH:MM:SS" or None, seconds, kind, audio channels)
FILES = {
    'A机/C0001.MP4': ('10:00:00', 300, 'video', 2),
    'A机/C0002.MP4': ('11:30:00', 200, 'video', 2),
    'B机/C0101.MP4': ('10:01:00', 200, 'video', 1),
    'B机/C0102.MP4': ('11:31:00', 100, 'video', 6),   # picture kept, audio not
    '录音/ZOOM0001.WAV': (None, 600, 'audio', 2),
    '录音/ZOOM0002.WAV': (None, 30, 'audio', 6),      # skipped
    'A机/SUB/C0001S03.MP4': ('10:00:00', 300, 'video', 2),  # proxy, ignored
    'A机/._C0001.MP4': ('10:00:00', 300, 'video', 2),       # AppleDouble, ignored
}


def fake(path):
    for name, (when, seconds, kind, channels) in FILES.items():
        if path.as_posix().endswith(name):
            return {'seconds': Fraction(seconds),
                    'video': {'avg_frame_rate': '25/1', 'width': 1920, 'height': 1080} if kind == 'video' else None,
                    'audio': {'channels': channels, 'sample_rate': 48000},
                    'audio_streams': 1,
                    'creation_time': f'2026-05-01T{when}Z' if when else None}
    raise ValueError(path)


class FolderSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / '婚礼'
        for name in FILES:
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'x')

    def test_generated_pluraleyes_audio_is_skipped_in_new_scans(self):
        derived=self.root/'录音/pluraleyes_drift_corrected/ZOOM0001_drift_corrected.wav'
        derived.parent.mkdir()
        derived.touch()
        self.assertNotIn(derived,media_files(self.root,['录音']))
        self.assertIn(derived,media_files(self.root,['录音'],allow_existing_derived=True))

    def tearDown(self):
        self.tmp.cleanup()

    def test_xml_labels_only_review_sources_and_keeps_links(self):
        with tempfile.TemporaryDirectory() as directory:
            xml = Path(directory) / "timeline.xml"
            data = [
                [("a", 0, 10), ("c", 20, 30)],
                [("b", 3, 9)],
            ]
            root = E.Element("xmeml")
            sequences = E.SubElement(E.SubElement(root, "project"), "children")
            for _ in range(2):
                media = E.SubElement(E.SubElement(sequences, "sequence"), "media")
                for kind in ("video", "audio"):
                    tracks = E.SubElement(media, kind)
                    for values in data:
                        track = E.SubElement(tracks, "track")
                        for name, start, end in values:
                            clip = E.SubElement(track, "clipitem", id=kind + name)
                            for field, value in (("start", start), ("end", end)):
                                E.SubElement(clip, field).text = str(value)
                            source = E.SubElement(clip, "file", id=name)
                            E.SubElement(source, "pathurl").text = "file:///test/" + name
                            link = E.SubElement(clip, "link")
                            E.SubElement(link, "linkclipref").text = ("audio" if kind=="video" else "video") + name
            E.ElementTree(root).write(xml)
            real_temp = tempfile.NamedTemporaryFile
            real_replace = Path.replace
            opened = []

            def tracked_temp(*args, **kwargs):
                opened.append(real_temp(*args, **kwargs))
                return opened[-1]

            def replace_closed(src, dst):
                self.assertTrue(opened[-1].closed)
                return real_replace(src, dst)

            with patch.object(tempfile, "NamedTemporaryFile", side_effect=tracked_temp):
                with patch.object(Path, "replace", replace_closed):
                    self.assertEqual(mark_review_media(xml, {}), ["/test/c"])
            result = E.parse(xml)
            for clip in result.iter("clipitem"):
                review = clip.find("file").get("id") == "c"
                self.assertEqual(clip.findtext("labels/label2"), "Mango" if review else None)
                self.assertTrue(clip.findtext("link/linkclipref"))

    def test_scan_splits_on_shooting_gap_and_groups_by_folder(self):
        r = scan(self.root, 30, probe=fake)
        self.assertEqual((2, 1, 5), (r['cameras'], r['recorders'], r['files']))
        self.assertEqual(['ZOOM0002.WAV'], [x['file'] for x in r['skipped']])
        self.assertEqual(1, r['noCaptureTime'])
        self.assertEqual(['时段 01', '时段 02'], [s['title'] for s in r['sections']])
        self.assertEqual([2, 2], [s['files'] for s in r['sections']])
        self.assertEqual(['B机/C0102.MP4'], [x['file'] for x in r['cameraAudioOmitted']])
        plan = r['plan']
        self.assertEqual('timeline', plan['source']['scope'])
        self.assertEqual(1, len(plan['segmentAnchors']))
        ids = {i['id']: i for i in plan['source']['items']}
        # B0102 has 6-channel audio: picture only, no audio partner.
        self.assertEqual(3, sum(i.startswith('va:') for i in ids))
        self.assertEqual(ids[plan['segmentAnchors'][0]['starts'][0]]['name'], 'C0002.MP4')
        # Round-tripped through the panel's JSON.parse: no integer beyond 2**53.
        self.assertTrue(all(isinstance(x, str) for v in plan['fileStamps'].values() for x in v))

    def test_timestamped_continuous_recorder_does_not_merge_picture_periods(self):
        wave=self.root/'录音/CONTINUOUS.WAV'
        original=scan(self.root,30,probe=fake)
        wave.write_bytes(b'x')
        def bridging(path):
            if path==wave:
                return dict(fake(path.with_name('ZOOM0001.WAV')),
                            seconds=Fraction(5800),creation_time='2026-05-01T10:02:00Z')
            return fake(path)
        r=scan(self.root,30,probe=bridging)
        self.assertEqual(len(r['sections']),2)
        self.assertEqual(r['sections'][0]['files'],2)
        self.assertEqual(r['sections'][0]['label'],original['sections'][0]['label'])

    def test_larger_gap_gives_one_section(self):
        r = scan(self.root, 120, probe=fake)
        self.assertEqual(1, len(r['sections']))
        self.assertEqual([], r['plan']['segmentAnchors'])

    def test_selected_folders_only_scan_and_build(self):
        r=scan(self.root,30,probe=fake,selected=['A机','B机'])
        self.assertEqual(4,r['files'])
        self.assertEqual(['A机','B机'],r['plan']['source']['selectedFolders'])
        self.assertTrue(all('/录音/' not in i['path'] for i in r['plan']['source']['items']))
        out=self.root/'TimeSync-chronology-1600000000010-abcde.xml'
        fake_export=lambda plan,out,output_here: {'ok':True}
        self.assertTrue(build(r['plan'],out,export=fake_export)['ok'])
        r['plan']['source']['items'][0]['path']=str((self.root/'录音/ZOOM0001.WAV').resolve())
        with self.assertRaises(SafeExportRefusal):build(r['plan'],out,export=fake_export)
        for selection in ([],['../other'],['A机','A机']):
            with self.assertRaises(FolderError):scan(self.root,probe=fake,selected=selection)

    def test_rejects_folder_without_video(self):
        for p in self.root.rglob('*.MP4'):
            p.unlink()
        with self.assertRaises(FolderError):
            scan(self.root, 30, probe=fake)

    def test_build_refuses_changed_media_and_names_sections(self):
        r = scan(self.root, 30, probe=fake)
        plan = r['plan']
        plan['firstSection'] = '接亲'
        plan['segmentAnchors'][0]['title'] = '仪式'
        export = lambda plan, out, output_here: chronology_export(
            plan, out, probe=fake, output_here=output_here, solve=lambda p: {'execution': {}},
            recorder_solve=lambda rows, fps: [], local_solve=None)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'TimeSync-chronology-1600000000010-abcde.xml'
            summary = build(json.loads(json.dumps(plan)), out, export=export)
            names = [s.findtext('name') for s in E.parse(out).findall('.//project/children/sequence')]
            self.assertEqual(2, len(summary['chapters']))
            self.assertEqual([str((self.root/'录音/ZOOM0001.WAV').resolve())],summary['unplaced_recorders'])
            for s in E.parse(out).findall('.//project/children/sequence'):
                last=max(int(c.findtext('end')) for c in s.findall('./media/video/track/clipitem'))
                self.assertEqual(int(s.findtext('duration')),last)
            self.assertTrue(any(n.startswith('01-接亲') for n in names), names)
            self.assertTrue(any(n.startswith('02-仪式') for n in names), names)
            (self.root / 'A机/C0001.MP4').write_bytes(b'changed')
            with self.assertRaises(SafeExportRefusal):
                build(plan, Path(d) / 'TimeSync-chronology-1600000000011-abcde.xml', export=export)

    def test_large_folders_keep_every_picture_through_export(self):
        info = {'seconds': Fraction(1), 'video': {'avg_frame_rate': '25/1',
                'width': 1920, 'height': 1080}, 'audio': None, 'creation_time': None}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'source'
            root.mkdir()
            for i in range(3000):
                (root / f'{i:04d}.mp4').touch()
            for count in (2000, 2001, 3000):
                with self.subTest(count=count):
                    subset = Path(d) / str(count)
                    subset.mkdir()
                    for i in range(count):
                        (subset / f'{i:04d}.mp4').hardlink_to(root / f'{i:04d}.mp4')
                    result = scan(subset, probe=lambda p: info)
                    self.assertEqual(count, result['files'])
                    self.assertEqual(count, len(result['plan']['source']['items']))
                    out = Path(d) / f'TimeSync-chronology-1797650625{count}-abcde.xml'
                    seen = []
                    def export(plan, output, output_here):
                        def solve(p):
                            seen.append(len(p['source']['items']))
                            return {'execution': {}}
                        return chronology_export(plan, output, probe=lambda p: info,
                            output_here=output_here, solve=solve,
                            recorder_solve=lambda rows, fps: [], local_solve=None)
                    build(result['plan'], out, export=export)
                    self.assertEqual([count], seen)
                    clips = E.parse(out).findall('.//project/children/sequence/media/video/track/clipitem')
                    self.assertEqual(count, len(clips))

    def test_nearby_search_can_compare_across_former_file_limit(self):
        from engine.local_pairs import nearby_camera_pairs
        rows = [dict(id=str(i), kind='video', name=f'{i:04d}.mp4',
                     camera='B' if i == 2000 else 'A',
                     capture=0 if i == 2000 else i * 100,
                     start=i, span=250, trim_seconds=0, path=Path(f'/tmp/{i}.mp4'),
                     info={'audio': {'channels': 1}}, seed={'id': str(i)})
                for i in range(2001)]
        def estimate(a, b, support):
            support.append(['0', '254016000000'])
            return (0, .9, 10, 4), None
        with patch('engine.local_pairs.decode', side_effect=lambda row, scope: row['id']), \
             patch('engine.local_pairs.estimate_with_evidence', side_effect=estimate):
            matches = list(nearby_camera_pairs(rows, 25, {}))
        self.assertTrue(any({m['referenceId'], m['itemId']} == {'0', '2000'} for m in matches))


if __name__ == '__main__':
    unittest.main()
