set -euo pipefail
qa=$(mktemp -d /tmp/timesync-pr2.XXXXXX)
mkdir -p "$qa/素材/A" "$qa/素材/B" "$qa/素材/录音" "$qa/素材/A/SUB"
cd "$(dirname "$0")/.."
export TZ=Asia/Shanghai
for pack in '1 07 31 3' '2 09 53 2'; do
 read -r n hour seed offset <<<"$pack"
 ffmpeg -loglevel error -f lavfi -i "anoisesrc=color=pink:duration=24:seed=$seed" -ac 2 -metadata creation_time="2026-12-19T${hour}:00:00Z" "$qa/素材/录音/REC$n.wav"
 for cam in A B; do
  seek=0; [ "$cam" = A ] || seek=$offset
  ffmpeg -loglevel error -f lavfi -i color=s=128x72:r=25 -ss "$seek" -i "$qa/素材/录音/REC$n.wav" -t 17 -c:v mpeg4 -c:a aac -metadata creation_time="2026-12-19T${hour}:00:0${seek}Z" "$qa/素材/$cam/C000$n.MP4"
 done
done
cp "$qa/素材/A/C0001.MP4" "$qa/素材/A/SUB/C0001.MP4"
ffmpeg -loglevel error -i "$qa/素材/录音/REC1.wav" -ac 4 "$qa/素材/录音/四声道.wav"
ffmpeg -loglevel error -f lavfi -i "anoisesrc=color=pink:duration=12:seed=809" -ac 2 "$qa/素材/录音/无关.wav"
py=${PYTHON:-python3}
"$py" export/folder_sync.py scan "$qa/素材" --output "$qa/scan.json"
"$py" - "$qa" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1])
scan=json.loads((p/'scan.json').read_text())
assert len(scan['sections'])==2 and scan['files']==7 and scan['cameras']==2,scan
assert scan['skipped']==[{'file':'四声道.wav','reason':'声道格式不支持'}],scan['skipped']
plan=scan['plan'];plan['firstSection']='接亲';plan['segmentAnchors'][0]['title']='仪式';(p/'plan.json').write_text(json.dumps(plan))
print('SCAN',scan['sections'],scan['skipped'])
PY
"$py" export/folder_sync.py build "$qa/plan.json" "$qa/TimeSync-chronology-1600000000010-qa002.xml" --report "$qa/report.json"
"$py" - "$qa" <<'PY'
import json,sys
from pathlib import Path
from xml.etree import ElementTree as ET
p=Path(sys.argv[1]);q=json.loads((p/'report.json').read_text())
assert len(q['chapters'])==2 and q['recorder_overlaps']>=2,q
root=ET.parse(p/'TimeSync-chronology-1600000000010-qa002.xml').getroot(); seqs=root.findall('./project/children/sequence');assert len(seqs)==3
for seq,expected,filename in zip(seqs[1:],[75,50],['REC1.wav','REC2.wav']):
    tracks=seq.findall('./media/video/track');assert len(tracks)==2
    d=[]
    for a in tracks[0].findall('./clipitem'):
        for b in tracks[1].findall('./clipitem'):
            start=lambda c:int(c.findtext('start'))
            end=lambda c:int(c.findtext('end'))
            source=lambda c:int(c.findtext('in'))
            if max(start(a),start(b))<min(end(a),end(b)):
                d.append(start(b)-source(b)-start(a)+source(a))
    assert d and set(d)=={expected},d
    assert seq.findall('.//video/track/clipitem/link/clipindex')
    assert seq.findall(".//track[@premiereTrackType='Stereo']")
    wav={c.findtext('name') for c in seq.findall('./media/audio/track/clipitem') if c.findtext('name').lower().endswith('.wav')}
    assert wav=={filename},wav
    assert any(c.findtext('enabled')=='TRUE' and c.findtext('name')==filename for c in seq.findall('./media/audio/track/clipitem'))
    # The recorder stays one whole piece (24 s at 25 fps), never cut to the pictures.
    whole={(int(c.findtext('in')),int(c.findtext('out')),int(c.findtext('end'))-int(c.findtext('start')))
           for c in seq.findall('./media/audio/track/clipitem') if c.findtext('name')==filename}
    assert whole=={(0,600,600)},whole
    print(seq.findtext('name'), 'B shift frames',d,'enabled recorder',filename,'whole',True)
assert [Path(k).name for k in q['unplaced_recorders']]==['无关.wav']
print('total sequences',len(seqs),'recorder overlaps',q['recorder_overlaps'],'original-only recorder frames',q['recorder_frames_original_only'])
PY
