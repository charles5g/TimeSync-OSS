"""Progress events for the current-sequence sync (the 'sync current sequence' button).

Eight synthetic sources (four cameras, two clips each) hear one scene. The sync must
report real, monotonic stage progress with an estimate from the first event, a heartbeat
while it works, leave the result untouched by reporting, and leave nothing behind when
cancelled.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from export.folder_sync import scan
from export.job_progress import Progress
from export.manual_timeline import sync_export
from tests import synth_media as S

ROOT = Path(__file__).resolve().parents[1]


class SyncProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root, cls.truth = S.build_eight_sources(Path(cls.tmp.name) / '素材')
        cls.plan = scan(cls.root)['plan']
        out = Path(cls.tmp.name) / 'TimeSync-sync-1600000000010-abcde.xml'
        cls.events_path = Path(cls.tmp.name) / 'progress.jsonl'
        reporter = Progress(cls.events_path, None)
        cls.with_progress = sync_export(cls.plan, out, output_here=True, progress=reporter.update)
        reporter.close()
        cls.xml_with = out.read_text(encoding='utf-8')
        cls.events = [json.loads(line) for line in cls.events_path.read_text(encoding='utf-8').splitlines()]
        cls.end = cls.events.pop()
        plain = Path(cls.tmp.name) / 'TimeSync-sync-1600000000011-abcde.xml'
        cls.without = sync_export(cls.plan, plain, output_here=True)
        cls.xml_without = plain.read_text(encoding='utf-8').replace('1600000000011', '1600000000010')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_stages_follow_the_five_step_plan_with_totals(self):
        order = []
        for e in self.events:
            if not order or order[-1] != e['stage']:
                order.append(e['stage'])
        self.assertEqual(['read', 'match', 'solve', 'xml'], order)             # import is the panel's fifth step
        self.assertEqual({5}, {e['stage_count'] for e in self.events})
        self.assertEqual([1, 2, 3, 4], sorted({e['stage_index'] for e in self.events}))
        self.assertTrue(all(e['total'] > 0 and 0 <= e['done'] <= e['total'] for e in self.events))
        for stage in order:
            done = [e['done'] for e in self.events if e['stage'] == stage]
            self.assertEqual(sorted(done), done, stage)                          # done never goes back
            self.assertEqual(done[-1], next(e['total'] for e in reversed(self.events) if e['stage'] == stage))

    def test_the_sequence_keeps_the_size_of_the_one_it_came_from(self):
        plan = dict(self.plan, source=dict(self.plan['source'], range=dict(self.plan['source'].get('range') or {}, width=3840, height=2160)))
        out = Path(self.tmp.name) / 'TimeSync-sync-1600000000012-abcde.xml'
        sync_export(plan, out, output_here=True)
        size = lambda text: [text.split('<format>')[1].split('<'+k+'>')[1].split('<')[0] for k in ('width', 'height')]
        self.assertEqual(['3840', '2160'], size(out.read_text(encoding='utf-8')))
        self.assertEqual(['1920', '1080'], size(self.xml_without))

    def test_the_last_line_says_the_job_is_over(self):
        self.assertEqual('end', self.end['stage'])
        self.assertNotIn('end', [e['stage'] for e in self.events])

    def test_pairs_are_counted_in_the_match_stage(self):
        match = [e for e in self.events if e['stage'] == 'match' and not e['heartbeat']]
        self.assertGreaterEqual(match[0]['total'], 3)                            # whole-length pairs + 2 extra steps
        self.assertTrue(any(e['current'].endswith('.MP4') for e in match))       # names the clip being compared

    def test_first_event_has_an_estimate_and_it_stays_finite(self):
        first = self.events[0]
        self.assertGreater(first['job_remaining_seconds'], 0)
        self.assertGreater(first['remaining_seconds'], 0)
        for e in self.events:
            self.assertIsNotNone(e['job_remaining_seconds'], e)
            self.assertGreaterEqual(e['job_remaining_seconds'], 0)
        last = self.events[-1]
        self.assertEqual(last['done'], last['total'])

    def test_there_is_a_heartbeat_while_it_works(self):
        beats = [e for e in self.events if e['heartbeat']]
        if self.events[-1]['elapsed'] > 3:       # a job this small may be over before the first one
            self.assertGreaterEqual(len(beats), 1)
        times = [e['elapsed'] for e in self.events]
        self.assertEqual(sorted(times), times)
        longest = max(b - a for a, b in zip(times, times[1:]))
        self.assertLess(longest, 1.5)                                            # at least one event a second

    def test_reporting_does_not_change_the_result(self):
        self.assertEqual(self.without['placements'], self.with_progress['placements'])
        self.assertEqual(self.without['graph_edges'], self.with_progress['graph_edges'])
        self.assertEqual(self.xml_without, self.xml_with)

    def test_eight_sources_align_within_one_frame(self):
        placements = {p['itemId']: p for p in self.with_progress['placements']}
        by_name = {}
        for item in self.plan['source']['items']:
            if item['kind'] == 'video':
                by_name[item['path'].rsplit('/', 1)[-1]] = placements[item['id']]['startFrame']
        origin = by_name['A0001.MP4']
        fps = 60000 / 1001
        errors = [by_name[n] - origin - t * fps for n, t in self.truth.items()]
        print('\nsync offsets vs truth (frames):', [round(e, 2) for e in errors])
        self.assertTrue(all(abs(e) <= 1. for e in errors), errors)
        self.assertEqual(0, self.with_progress['review_count'])
        self.assertEqual(len(set(self.with_progress['graph_aligned_paths'])), 8)

    def test_cancel_stops_the_engine_and_leaves_no_sequence(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            plan, out, report = tmp / 'plan.json', tmp / 'TimeSync-sync-1600000000012-abcde.xml', tmp / 'report.json'
            progress, cancel = tmp / 'p.jsonl', tmp / 'cancel.json'
            plan.write_text(json.dumps(self.plan), encoding='utf-8')
            proc = subprocess.Popen([sys.executable, str(ROOT / 'export/manual_timeline.py'), str(plan), str(out),
                                     '--mode', 'sync', '--output-here', '--report', str(report),
                                     '--progress', str(progress), '--cancel', str(cancel)],
                                    cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and not (progress.exists() and any(
                    json.loads(line)['stage'] == 'match' for line in progress.read_text().splitlines() if line)):
                time.sleep(.1)
            cancel.write_text('{"cancel":true}')
            try:
                proc.wait(timeout=20)
            finally:
                if proc.poll() is None:
                    proc.kill()
            self.assertNotEqual(0, proc.returncode)
            self.assertFalse(out.exists())
            self.assertFalse(report.exists())
            self.assertEqual([], [p.name for p in tmp.iterdir() if p.name.startswith('.timesync-sync-')])


if __name__ == '__main__':
    unittest.main()
