set -euo pipefail
qa=$(mktemp -d /tmp/timesync-coverage.XXXXXX)
trap 'rm -rf -- "$qa"' EXIT
cd "$(dirname "$0")/.."
mkdir -p "$qa/media/A" "$qa/media/rec"
for record in 'A 540 721' 'B 480 367' 'C 420 124'; do
  read -r name duration seed <<<"$record"
  ffmpeg -nostdin -loglevel error -f lavfi -i "anoisesrc=color=pink:duration=$duration:sample_rate=16000:seed=$seed" -ac 2 "$qa/media/rec/$name.wav"
done
ffmpeg -nostdin -loglevel error -f lavfi -i color=s=128x72:r=25 -ss 120 -i "$qa/media/rec/C.wav" -t 19 -c:v mpeg4 -c:a aac -metadata creation_time=2026-12-19T09:00:00Z "$qa/media/A/C0001.MP4"
"${PYTHON:-python3}" export/folder_sync.py scan "$qa/media" --output "$qa/scan.json"
"${PYTHON:-python3}" - "$qa" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1]);(p/'plan.json').write_text(json.dumps(json.loads((p/'scan.json').read_text())['plan']))
PY
"${PYTHON:-python3}" export/folder_sync.py build "$qa/plan.json" "$qa/TimeSync-chronology-1600000000010-qa002.xml" --report "$qa/report.json"
"${PYTHON:-python3}" - "$qa" <<'PY'
import json,sys
from pathlib import Path
from xml.etree import ElementTree as ET
p=Path(sys.argv[1]);q=json.loads((p/'report.json').read_text()); r={Path(row['path']).stem:row for row in q['recorder_coverage']}
assert {k:v['status'] for k,v in r.items()} == {'A':'searched_no_evidence','B':'searched_no_evidence','C':'whole'},r
# A recorder that belongs is laid out whole and unbroken, however short the clip it holds.
assert r['C']['placement']=='placed' and r['C']['placed_seconds']==420,r
assert r['C']['source_channels']==2 and r['C']['placed_source_ranges_seconds']==[[0,420]],r
video=next(c for c in ET.parse(p/'TimeSync-chronology-1600000000010-qa002.xml').find('./project/children/sequence').findall('./media/video/track/clipitem'))
sound=next(c for c in ET.parse(p/'TimeSync-chronology-1600000000010-qa002.xml').find('./project/children/sequence').findall('./media/audio/track/clipitem') if c.findtext('name')=='C.wav')
assert abs(int(video.findtext('start'))-int(sound.findtext('start'))-120*25)<=1,(video.findtext('start'),sound.findtext('start'))
assert set(Path(x).stem for x in q['unplaced_recorders'])=={'A','B'},q
seq=ET.parse(p/'TimeSync-chronology-1600000000010-qa002.xml').find('./project/children/sequence')
wav=[c for c in seq.findall('./media/audio/track/clipitem') if c.findtext('name')=='C.wav']
assert wav and all(c.findtext('enabled')=='TRUE' for c in wav), wav
assert {"1","2"}.issubset(set(v.text for c in wav for v in c.findall('./sourcetrack/trackindex'))),[ET.tostring(x) for x in wav]
assert int(seq.findtext('duration'))==420*25
print({k:(v['status'],v['placed_seconds'],v['placed_source_ranges_seconds']) for k,v in sorted(r.items())})
PY
