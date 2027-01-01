"""Build a replay fixture for the current-sequence sync panel from the real engine.

usage: make_timeline_sync_fixture.py OUTPUT.json
Synthetic media only: eight sources that hear one scene plus one clip nobody else hears.
The engine is run as the panel runs it (CLI with --progress), so the event sequence,
report and XML are real; only Premiere is simulated by the replay.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from export.folder_sync import scan          # noqa: E402
from tests import synth_media as S           # noqa: E402


def main(target):
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        root, _ = S.build_eight_sources(tmp / '素材')
        (root / '机位E').mkdir()
        S.make_mp4(root / '机位E' / 'E0001.MP4', S.degrade(S.speechlike(40, 5), 3, gain=.5), creation=S.EPOCH)
        source = scan(root)['plan']['source']
        snapshot = dict(ok=True, scope='timeline', project=dict(name='回放.prproj', path='/tmp/回放.prproj', documentId='doc'),
                        premiereVersion='26.0', sequenceId='seq1', sequenceName='当前序列', stamp='stamp1', skipped=0,
                        range=source['range'], items=source['items'])
        plan = dict(version=2, source=snapshot, chapters=[], manualOffsetsFrames={}, execution=dict(status='not_run'),
                    outputs=dict(policy='new-sequences-only'), segmentAnchors=[], firstSection='开场准备')
        (tmp / 'plan.json').write_text(json.dumps(plan), encoding='utf-8')
        out, report = tmp / 'TimeSync-sync-1600000000010-abcde.xml', tmp / 'report.json'
        progress = tmp / 'p.jsonl'
        subprocess.run([sys.executable, str(ROOT / 'export/manual_timeline.py'), str(tmp / 'plan.json'), str(out),
                        '--mode', 'sync', '--output-here', '--report', str(report), '--progress', str(progress),
                        '--cancel', str(tmp / 'cancel.json')], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
        events = [json.loads(line) for line in progress.read_text(encoding='utf-8').splitlines()]
        assert events.pop()['stage'] == 'end'                # for the runner only; the panel never shows it
        live = [json.loads(line) for line in Path(str(progress)+'.live').read_text(encoding='utf-8').splitlines()]
        Path(target).write_text(json.dumps(dict(
            snapshot=snapshot, events=events, live=live, summary=json.loads(report.read_text(encoding='utf-8')),
            xml=out.read_text(encoding='utf-8'), folder=str(root)), ensure_ascii=False), encoding='utf-8')
        print('events', len(events), 'review', json.loads(report.read_text())['review_count'])


if __name__ == '__main__':
    main(sys.argv[1])
