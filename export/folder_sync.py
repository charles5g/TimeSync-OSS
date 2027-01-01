"""Folder mode: scan a media folder into a chronology plan, then build its XML.

scan  <folder> --output scan.json [--gap-minutes 30]
      Probe every media file, place it by its recorded capture time, and
      propose sections wherever every source stops for at least the gap.
build <plan.json> <TimeSync-chronology-*.xml> --report report.json
      Refuse if any file changed since the scan, then run the existing
      chronology export (waveform sync, one track per camera folder).
Never edits media or a Premiere project. Capture times only order clips and
cut sections; synchronization still comes only from verified waveforms.
"""
import argparse
import hashlib
import sys
from collections import Counter
from contextlib import nullcontext
from datetime import datetime
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import os
import re
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.diagnostics import exception_fields
from engine.runtime import BUILD_VERSION, cache_dir
from export.chronology import capture_time, natural, segment_rows
from export.manual_timeline import (TICKS, RATES, SafeExportRefusal, chronology_export,
                                    media_info, output_suffix)

VIDEO = {'.mp4', '.mov', '.mxf', '.mts', '.m2ts', '.m4v', '.avi'}
AUDIO = {'.wav', '.aif', '.aiff', '.flac', '.bwf', '.caf', '.rf64', '.mp3', '.m4a'}
# Camera-card proxies and thumbnails would duplicate every clip.
SKIP_DIRS = {'sub', 'thmbnl', 'proxy', 'proxies', '代理', 'adobe premiere pro video previews', 'adobe premiere pro audio previews', 'adobe premiere pro auto-save'}
MAX_SECTIONS = 41  # chronology accepts at most 40 boundaries


class FolderError(ValueError):
    """Message shown to the user as-is."""


DERIVED = re.compile(r'pluraleyes|drift[_ -]?corrected', re.I)


def is_derived_output(rel):
    """Software output (PluralEyes folders, *_drift_corrected* copies) is never a source."""
    return any(x.casefold().startswith('pluraleyes') for x in rel[:-1]) or bool(
        re.search(r'drift[_ -]?corrected', rel[-1], re.I))


def media_files(root, selected=None, *, allow_existing_derived=False, derived=None):
    found = []
    if selected is None:
        paths = root.rglob('*')
    else:
        def selected_paths():
            for name in selected:
                if name == '.':
                    yield from (p for p in root.iterdir() if p.is_file())
                else:
                    if not isinstance(name,str) or name in ('','..') or Path(name).name != name or name.startswith('.') or name.casefold() in SKIP_DIRS:
                        raise FolderError('选择的机位文件夹无效，请重新选择。')
                    folder=root/name
                    if not folder.is_dir() or not folder.resolve().is_relative_to(root.resolve()):
                        raise FolderError('选择的机位文件夹不可用，请重新选择。')
                    yield from folder.rglob('*')
        if not selected or len(set(selected)) != len(selected):
            raise FolderError('请至少选择一个机位文件夹。')
        paths=selected_paths()
    for p in sorted(paths, key=lambda p: natural(str(p.relative_to(root)))):
        rel = p.relative_to(root).parts
        if any(x.startswith('.') for x in rel) or any(x.casefold() in SKIP_DIRS for x in rel[:-1]):
            continue
        # PluralEyes writes copies of source WAVs under generated folders.
        # They belong to "other" folders, off by default, unless the user
        # explicitly selected that generated folder itself.
        if (not allow_existing_derived and is_derived_output(rel) and
                not (selected and rel[0] in selected and DERIVED.search(rel[0]))):
            if derived is not None and p.suffix.lower() in VIDEO | AUDIO and p.is_file():
                derived.append(p)
            continue
        if selected is not None and not p.resolve().is_relative_to(root.resolve()):
            continue
        if p.suffix.lower() in VIDEO | AUDIO and p.is_file():
            found.append(p)
    return found


def snap_rate(text):
    try:
        fps = Fraction(text or '0')
    except (ValueError, ZeroDivisionError):
        return None
    return next((r for r in RATES if abs(r - fps) < Fraction(1, 100)), None)


def stamp(path):
    # Strings: the panel round-trips this JSON and nanosecond times exceed JS integers.
    st = path.stat()
    return [str(st.st_size), str(st.st_mtime_ns)]


def span_label(first, last):
    a, b = datetime.fromtimestamp(first), datetime.fromtimestamp(last)
    return a.strftime('%m-%d %H:%M') + ' – ' + b.strftime('%H:%M' if a.date() == b.date() else '%m-%d %H:%M')


def probe_version():
    return int(hashlib.sha256(BUILD_VERSION.encode()).hexdigest()[:12], 16)


CACHE_VERSION = probe_version()
PROBE_WORKERS = 4
RESULT_CACHE = Path(os.environ.get("TIMESYNC_FOLDER_RESULT_CACHE",cache_dir() / "folder-outputs.sqlite3"))
DEFAULT_CACHE = Path(os.environ.get("TIMESYNC_FOLDER_PROBE_CACHE",cache_dir() / "folder-probes.sqlite3"))

def probe_files(files, probe, cache_path=None, workers=PROBE_WORKERS):
    # SQLite is accessed only by this thread. Workers receive bounded batches.
    db = None
    if cache_path:
        try:
            cache_path = Path(cache_path)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(cache_path, timeout=2)
            db.execute("CREATE TABLE IF NOT EXISTS media (path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, version INTEGER, data TEXT)")
        except (OSError, sqlite3.Error):
            if db: db.close()
            db = None
    def one(path):
        try:
            before = path.stat()
            result = probe(path)
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("media changed during probe")
            return result, (after.st_size, after.st_mtime_ns)
        except (ValueError, subprocess.SubprocessError, OSError, KeyError) as exc:
            return exc, None
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for offset in range(0, len(files), workers * 4):
                batch = [p.resolve() for p in files[offset:offset + workers * 4]]
                results = [None] * len(batch)
                missing = []
                for i, p in enumerate(batch):
                    try:
                        st = p.stat()
                        row = db.execute("SELECT data FROM media WHERE path=? AND size=? AND mtime=? AND version=?", (str(p), st.st_size, st.st_mtime_ns, CACHE_VERSION)).fetchone() if db else None
                        if row:
                            info = json.loads(row[0]); info["seconds"] = Fraction(info["seconds"])
                            results[i] = info
                        else: missing.append((i, p))
                    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
                        missing.append((i, p))
                for (i, p), (info, identity) in zip(missing, pool.map(one, (p for _, p in missing))):
                    results[i] = info
                    if db and identity is not None:
                        try:
                            payload = dict(info, seconds=str(info["seconds"]))
                            db.execute("INSERT OR REPLACE INTO media VALUES (?,?,?,?,?)", (str(p), *identity, CACHE_VERSION, json.dumps(payload)))
                        except (sqlite3.Error, ValueError, TypeError, KeyError):
                            pass
                if db:
                    try: db.commit()
                    except sqlite3.Error: pass
                yield from zip(batch, results)
    finally:
        if db: db.close()

def scan(root, gap_minutes=30, probe=media_info, *, cache_path=None, workers=PROBE_WORKERS, selected=None, progress=None):
    root = Path(root).resolve()
    if not root.is_dir():
        raise FolderError('请拖入一个文件夹。')
    if not 1 <= gap_minutes <= 720:
        raise FolderError('停拍间隔须在 1 到 720 分钟之间。')
    derived = []
    files = media_files(root, selected, derived=derived)
    if not files:
        raise FolderError('这个文件夹里没有找到视频或录音文件。')
    entries, skipped, camera_audio_omitted = [], [], []
    if progress: progress("scan",1,1,0,len(files),root.name)
    for index,(p, info) in enumerate(probe_files(files, probe, cache_path, workers),1):
        if progress: progress("scan",1,1,index,len(files),p.name)
        if isinstance(info, Exception):
            skipped.append(dict(file=p.name, reason='无法读取'))
            continue
        kind = 'video' if p.suffix.lower() in VIDEO and info.get('video') else 'audio'
        audio = info.get('audio')
        # The XML keeps original channels; only 1- or 2-channel single streams survive intact.
        audio_ok = bool(audio) and audio.get('channels') in (1, 2) and info.get('audio_streams', 1) == 1
        if kind == 'audio' and not audio_ok:
            skipped.append(dict(file=p.name, reason='声道格式不支持'))
            continue
        if kind == 'video' and audio and not audio_ok:
            camera_audio_omitted.append(dict(file=str(p.relative_to(root)) if p.is_relative_to(root) else p.name,
                                             reason='保留画面，机内声格式不支持'))
        entries.append(dict(path=p, info=info, kind=kind, audio=audio_ok,
                            capture=capture_time(p, info), seconds=Fraction(info['seconds'])))
    pictures = [e for e in entries if e['kind'] == 'video']
    if not pictures:
        raise FolderError('没有可用的视频文件；至少需要一个机位的画面。')
    rates = Counter(snap_rate((e['info']['video'] or {}).get('avg_frame_rate')) for e in pictures)
    rates.pop(None, None)
    if not rates:
        raise FolderError('视频帧率不在支持范围内（23.976–60）。')
    fps = rates.most_common(1)[0][0]

    # Positions only order clips and cut sections. Files without a capture
    # time follow the previous file of the same folder, never a guessed clock.
    known = [e['capture'] for e in entries if e['capture'] is not None]
    t0 = min(known) if known else 0.
    cameras = {c: n for n, c in enumerate(sorted({e['path'].parent for e in entries}, key=lambda c: natural(str(c))))}
    cursor = {}
    for e in entries:
        folder = e['path'].parent
        if e['capture'] is not None:
            start = e['capture'] - t0
        else:
            start = cursor.get(folder, 0.)
        e['start'] = max(0, round(Fraction(start) * TICKS))
        e['end'] = e['start'] + round(e['seconds'] * TICKS)
        cursor[folder] = e['end'] / TICKS

    items, rows = [], []
    for n, e in enumerate(entries):
        base = dict(path=str(e['path']), name=e['path'].name, status='pending', track=cameras[e['path'].parent],
                    start=str(e['start']), end=str(e['end']), inPoint='0', outPoint=str(e['end'] - e['start']),
                    disabled=False, trackMuted=False, speed=None)
        vid = ('v:' if e['kind'] == 'video' else 'a:') + str(n)
        items.append(dict(base, id=vid, kind=e['kind']))
        if e['kind'] == 'video' and e['audio']:
            items.append(dict(base, id='va:' + str(n), kind='audio'))
        e['id'] = vid
        rows.append(dict(id=vid, kind=e['kind'], camera=str(e['path'].parent), name=e['path'].name, start=e['start']))

    sections, merged = propose_sections(entries, rows, gap_minutes * 60 * TICKS)
    boundaries = [dict(title=s['title'], starts=s['anchors']) for s in sections[1:]]
    timed = [e for e in entries if e['capture'] is not None]
    for s in sections:
        members = [e for e in timed if e['kind']=='video' and e['id'] in s['ids']]
        s['label'] = span_label(min(e['capture'] for e in members),
                                max(e['capture'] + float(e['seconds']) for e in members)) if members else '时间未知'
        s['files'] = sum(e['kind']=='video' and e['id'] in s['ids'] for e in entries)
        del s['ids'], s['anchors']
    plan = dict(version=2, source=dict(scope='timeline', folder=str(root),
                                       range=dict(timebase=str(int(Fraction(TICKS) / fps)), end=str(max(e['end'] for e in entries))),
                                       items=items),
                segmentAnchors=boundaries, firstSection=sections[0]['title'],
                fileStamps={str(e['path']): stamp(e['path']) for e in entries})
    if selected is not None: plan['source']['selectedFolders']=list(selected)
    return dict(folder=str(root), name=root.name, fps=str(fps), cameras=len({e['path'].parent for e in pictures}),
                recorders=len({e['path'].parent for e in entries if e['kind'] == 'audio'}),
                files=len(entries), noCaptureTime=len(entries) - len(timed), mergedSections=merged,
                otherFolders=other_folders(root, derived), skipped=skipped, cameraAudioOmitted=camera_audio_omitted, sections=sections, plan=plan)


def other_folders(root, derived):
    """Group generated copies by folder: listed as 'other', never checked by default."""
    groups = {}
    for p in derived:
        folder = str(p.parent.relative_to(root)) if p.parent != root else '.'
        groups.setdefault(folder, []).append(p.name)
    return [dict(name=name, files=len(names), checked=False, reason='software_output')
            for name, names in sorted(groups.items())]


def propose_sections(entries, rows, gap):
    """Cut where every timed picture source stops for at least `gap` ticks.

    Each cut must be reproducible by chronology.segment_rows; a cut it
    cannot represent exactly is merged into the previous section.
    """
    timed = sorted((e for e in entries if e['kind']=='video' and e['capture'] is not None), key=lambda e: (e['start'], e['id']))
    groups = []
    for e in timed:
        if groups and e['start'] - groups[-1]['end'] < gap:
            groups[-1]['end'] = max(groups[-1]['end'], e['end'])
            groups[-1]['members'].append(e)
        else:
            groups.append(dict(end=e['end'], members=[e]))
    if len(groups) > MAX_SECTIONS:
        raise FolderError(f'按当前间隔会分出 {len(groups)} 段，最多 {MAX_SECTIONS} 段；请调大停拍间隔。')
    accepted = [set(e['id'] for e in entries)]  # section 0 holds everything at first
    anchors = [[]]
    merged = 0
    for g in groups[1:]:
        cut = g['members'][0]['start']
        later = {e['id'] for e in entries if e['capture'] is not None and e['start'] >= cut}
        pics = [e for e in g['members'] if e['kind'] == 'video']
        anchor = min(pics, key=lambda e: (e['start'], e['id']), default=None)
        if anchor is None:
            merged += 1
            continue
        # Only timed pictures must match the proposed cut. Recorder association is separate.
        trial = accepted[:-1] + [accepted[-1] - later, later]
        expected = [s for s in trial if s]
        bounds = [dict(title='', starts=a) for a in anchors[1:] + [[anchor['id']]]]
        try:
            got, _ = segment_rows(rows, bounds)
        except ValueError:
            merged += 1
            continue
        got_sets = [{r['id'] for r in rs} for _, rs in got]
        untimed = {e['id'] for e in entries if e['capture'] is None or e['kind']!='video'}
        if [s - untimed for s in got_sets] != [s - untimed for s in expected]:
            merged += 1
            continue
        accepted = got_sets
        anchors.append([anchor['id']])
    sections = []
    for n, ids in enumerate(accepted):
        sections.append(dict(title=f'时段 {n + 1:02d}', ids=ids, anchors=anchors[n] if n < len(anchors) else []))
    return sections, merged


def mark_review_media(xml_path, report):
    """Mark all A/V occurrences of sources the folder results list for review."""
    xml_path = Path(xml_path)
    tree = ET.parse(xml_path)
    root = tree.getroot()
    sequences = root.findall("./project/children/sequence")
    if not sequences:
        return []
    sources = {element.get("id"): unquote(urlsplit(element.findtext("pathurl")).path)
               for element in root.iter("file") if element.findtext("pathurl")}
    main = sequences[0]
    graph_aligned=report.get("graph_aligned_paths")
    aligned = {row["path"] for row in report.get("recorder_coverage", [])
               if row.get("placed_seconds", 0) > 0}
    if graph_aligned is not None:
        aligned.update(graph_aligned)
    pictures = []
    for lane, track in enumerate(main.findall("media/video/track")):
        for clip in track.findall("clipitem"):
            path = sources.get(clip.find("file").get("id"))
            if path:
                pictures.append((int(clip.findtext("start")), int(clip.findtext("end")), lane, path))
    active = []
    for start, end, lane, path in sorted(pictures):
        active = [row for row in active if row[0] > start]
        for _, other_lane, other_path in active:
            if graph_aligned is None and lane != other_lane and path != other_path:
                aligned.update((path, other_path))
        if end > start:
            active.append((end, lane, path))
    # Orange means one thing: this one needs your eyes. A clip no other camera could have heard does not.
    different = set(report.get("different_sound_paths", [])) - aligned
    review = set(sources.values()) - aligned - different
    marked = review - set(report.get("alone_paths", []))
    for clip in root.iter("clipitem"):
        source = clip.find("file")
        path = sources.get(source.get("id")) if source is not None else None
        if path not in marked and path not in different:
            continue
        labels = clip.find("labels")
        if labels is None:
            labels = ET.SubElement(clip, "labels")
        label = labels.find("label2")
        if label is None:
            label = ET.SubElement(labels, "label2")
        label.text = "Cerulean" if path in different else "Mango"
    if review or different:
        out = tempfile.NamedTemporaryFile(dir=xml_path.parent, delete=False)
        pending = Path(out.name)
        try:
            with out:
                out.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n')
                tree.write(out, encoding="utf-8")
            pending.replace(xml_path)
        finally:
            pending.unlink(missing_ok=True)
    return sorted(review)


def build(plan, out, report=None, export=chronology_export, *, cache_path=DEFAULT_CACHE, progress=None, result_cache=None):
    source=plan['source']; selected=source.get('selectedFolders')
    if selected is not None:
        root=Path(source['folder']).resolve()
        allowed=set(str(p.resolve()) for p in media_files(root, selected, allow_existing_derived=True))
        if any(i.get('path') not in allowed for i in source.get('items',[])):
            raise SafeExportRefusal('素材不属于已选机位，请重新扫描。')
    for path, expected in (plan.get('fileStamps') or {}).items():
        p = Path(path)
        if not p.is_file() or stamp(p) != expected:
            raise SafeExportRefusal('文件夹里的素材在扫描后有变化，请重新拖入文件夹。')
    token=output_suffix(out,'chronology')
    plan={**plan,'source':{**source,'folderRecorderPolicy':True},
          'folderGraph':plan.get('folderGraph',True)}
    if export is not chronology_export:
        return export(plan,out,output_here=True)

    def build_fresh():
        paths=list(dict.fromkeys(Path(i["path"]).resolve() for i in source.get("items",[]) if i.get("path")))
        infos={}
        if progress: progress("probe",1,4,0,len(paths),"")
        for index,(path,info) in enumerate(probe_files(paths,media_info,cache_path),1):
            infos[path]=info
            if progress: progress("probe",1,4,index,len(paths),path.name)
        def cached_probe(path):
            value=infos[path.resolve()]
            if isinstance(value,Exception):raise value
            return value
        options={} if progress is None else dict(progress=progress)
        result = export(plan,out,probe=cached_probe,output_here=True,**options)
        result["review_label_paths"] = mark_review_media(out, result)
        return result

    if result_cache and not plan.get("enhancedAudioReview"):
        from export.folder_result_cache import restore_or_build
        return restore_or_build(result_cache,plan,out,token,build_fresh,progress)
    return build_fresh()


def write_new(path, payload):
    with Path(path).open('x', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False)
        f.write('\n')


def publish_build(staged, out, target, result):
    previews = []
    for candidate in result.get("candidate_diagnostics", {}).get("review_candidates", []):
        review = candidate.get("jointReview", {})
        if review.get("audio_preview"):
            preview = Path(review["audio_preview"])
            final = out.with_name(preview.name)
            previews.append((preview, final))
            review["audio_preview"] = str(final)
    linked = []
    try:
        for source, destination in [*previews, (staged, out)]:
            os.link(source, destination)
            linked.append(destination)
        write_new(target, result)
    except OSError:
        for path in linked:
            path.unlink(missing_ok=True)
        raise


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('scan')
    s.add_argument('folder', type=Path)
    s.add_argument('--output', type=Path, required=True)
    s.add_argument('--gap-minutes', type=int, default=30)
    s.add_argument('--include-dir', action='append')
    b = sub.add_parser('build')
    b.add_argument('plan', type=Path)
    b.add_argument('output', type=Path)
    b.add_argument('--report', type=Path, required=True)
    for cmd in (s,b):
        cmd.add_argument("--progress", type=Path)
        cmd.add_argument("--cancel", type=Path)
    z = p.parse_args(argv)
    target = z.output if z.command == 'scan' else z.report
    from export.job_progress import JobCancelled, Progress
    workspace = (tempfile.TemporaryDirectory(prefix=".timesync-build-", dir=z.output.parent)
                 if z.progress else nullcontext())
    with workspace as tmp:
        reporter = Progress(z.progress, z.cancel, temporary=tmp) if z.progress else None
        emit = reporter.update if reporter else None
        stage = None
        try:
            try:
                if reporter:
                    reporter.stop_if_cancelled()
                if z.command == 'scan':
                    result = scan(z.folder, z.gap_minutes, cache_path=DEFAULT_CACHE,
                                  selected=z.include_dir, progress=emit)
                else:
                    plan = json.loads(z.plan.read_text(encoding="utf-8"))
                    stage = Path(tmp) / z.output.name if reporter else None
                    result = build(plan, stage or z.output, progress=emit, result_cache=RESULT_CACHE)
            except (FolderError, SafeExportRefusal) as exc:
                result = dict(error=str(exc))
                result["diagnostic"] = exception_fields(exc)
            except FileNotFoundError as exc:
                result = dict(error="缺少 FFprobe 或素材文件：" + str(exc))
                result["diagnostic"] = exception_fields(exc)
            with reporter.publish() if reporter else nullcontext():
                if stage is not None and "error" not in result:
                    publish_build(stage, z.output, target, result)
                else:
                    write_new(target, result)
        except JobCancelled:
            raise SystemExit(1) from None
        finally:
            if reporter:
                reporter.close()



if __name__ == '__main__':
    main()
