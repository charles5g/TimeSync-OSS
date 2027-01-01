"""Find independently supported camera excerpts inside a separate recorder.
Comparisons use temporary mono audio only; exports reference the original channels.
"""
from pathlib import Path
from collections import defaultdict
from functools import lru_cache
from itertools import zip_longest
from time import monotonic
import subprocess
import numpy as np
from scipy import signal
from .manual_sync import (Audio, RATE, TICKS_PER_SECOND as TICKS, TICKS_PER_SAMPLE,
                          RECORDER_SUFFIXES, ffmpeg_executable, estimate_with_evidence, Unavailable)

HOP=160
SIZE=512
FRAME_BLOCK=4096
MAX_RECORDER_SECONDS=3600
MAX_CAMERA_SECONDS=45
RECORDER_WINDOW_SECONDS=720
RECORDER_WINDOW_OVERLAP_SECONDS=60
WINDOWED_MAX_RECORDER_SECONDS=4*3600
FIRST_PASS_RECORDERS=8
FIRST_PASS_CAMERAS=12
MIN_FOLDER_CAMERA_SECONDS=13
DEEP_CAMERA_LIMIT=160
FOLDER_RECORDER_COMPARISONS=192
FOLDER_SHORT_RECORDER_CAMERAS=24
FOLDER_SHORT_RECORDER_COMPARISONS=144

def features(x):
    n=max(0, (len(x)-SIZE)//HOP + 1)
    if n<=4:return np.zeros((6,0),dtype=np.float32)
    edges=[120,250,475,900,1700,2900,3800]
    window=np.hanning(SIZE)
    log_bands=np.empty((6,n),dtype=np.float32)
    # Block the FFT intermediates, not the candidate search. Every hop
    # (including those spanning a boundary) sees the exact same samples.
    for first in range(0,n,FRAME_BLOCK):
        last=min(n,first+FRAME_BLOCK)
        w=np.lib.stride_tricks.sliding_window_view(x[first*HOP:(last-1)*HOP+SIZE],SIZE)[::HOP]
        p=np.abs(np.fft.rfft(w*window,axis=1))**2
        for k,(a,b) in enumerate(zip(edges,edges[1:])):
            log_bands[k,first:last]=np.log(np.maximum(p[:,int(a*SIZE/RATE):int(b*SIZE/RATE)].mean(1),1e-9))
    return log_bands[:,4:]-log_bands[:,:-4]

def index(rec):
    a=features(rec)
    if a.shape[1]<300:return None
    c=np.pad(np.cumsum(a,axis=1,dtype=np.float64),((0,0),(1,0)))
    e=np.pad(np.cumsum(np.square(a,dtype=np.float64),axis=1,dtype=np.float64),((0,0),(1,0)))
    variance={width:np.maximum(e[:,width:]-e[:,:-width]-(c[:,width:]-c[:,:-width])**2/width,1e-12)
              for width in (300,900) if a.shape[1]>=width}
    return a,variance

def propose(prepared, clip):
    a,variance=prepared
    b=features(clip)
    # Independent event windows. Matching windows only propose an audio
    # search bracket; waveform verification remains required for placement.
    usable=b.shape[1]
    width=900 if usable>=1800 else 300
    if usable<2*width or width not in variance:return None
    var=variance[width]
    starts=(0,usable-width) if usable<3*width else (0,(usable-width)//2,usable-width)
    offsets=[]
    for st in starts:
        f=b[:,st:st+width].copy(); f-=f.mean(axis=1)[:,None]
        denom=np.linalg.norm(f,axis=1)
        if np.count_nonzero(denom>.1)<4:return None
        cc=np.array([signal.correlate(A,F,mode='valid',method='fft') for A,F in zip(a,f)])
        # Reject nearly flat recording windows before normalization. Roundoff
        # on long silence can otherwise score above a real matching excerpt.
        valid=(var>=.01)&(denom[:,None]>.1)
        n_valid=valid.sum(axis=0)
        per_band=np.divide(cc,np.maximum(np.sqrt(var)*denom[:,None],1e-12))
        cc=np.divide(np.where(valid,per_band,0.).sum(axis=0),np.maximum(1,n_valid))
        cc[n_valid<4]=0.
        j=int(np.argmax(cc));peak=float(cc[j])
        alternative=np.max(np.r_[cc[:max(0,j-15)],cc[j+16:],0])
        if peak<.22 or peak-alternative<.09 or peak<1.3*alternative:return None
        offsets.append(j-st)
    if max(offsets)-min(offsets)>3:return None
    return float(np.median(offsets))*HOP/RATE


def match_excerpt(rec, prepared, cam, camera_start_samples=0):
    focus=propose(prepared,cam)
    if focus is None:return None
    lo=max(0,round((focus-1.5)*RATE));hi=min(len(rec),round((focus+len(cam)/RATE+1.5)*RATE))
    support=[]
    try:
        (lag,score,_,windows),details=estimate_with_evidence(
            Audio('recorder',0,rec[lo:hi]),Audio('camera',0,cam),support=support)
    except Unavailable:return None
    aligned=lo+lag
    if details or not support or abs(aligned/RATE-focus)>.15:return None
    # Recorder is the item. Translate verified camera ranges to recorder time.
    out=[[str(int(a)+aligned*TICKS_PER_SAMPLE),str(int(b)+aligned*TICKS_PER_SAMPLE)] for a,b in support]
    return dict(relativeStartTicks=str((camera_start_samples-aligned)*TICKS_PER_SAMPLE),
                verifiedItemRanges=out,score=score,validWindows=windows)

def read_audio(row, start, seconds):
    path=Path(row['path'])
    if not path.is_file():return None
    args=[ffmpeg_executable(),'-nostdin','-loglevel','error','-protocol_whitelist','file,pipe',
          '-ss',format(start,'.9f'),'-i',str(path),'-map','0:a:0','-vn','-sn','-dn',
          '-t',format(seconds,'.6f'),'-ac','1','-ar',str(RATE),'-f','f32le','pipe:1']
    p=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=45,check=False)
    if p.returncode or len(p.stdout)%4:return None
    samples=np.frombuffer(p.stdout,dtype='<f4')
    if not np.isfinite(samples).all():return None
    return samples

def recorder_windows(samples, enabled):
    """Overlapping windows in integer source samples, never output edits."""
    width=RECORDER_WINDOW_SECONDS*RATE
    if not enabled or samples<=width:
        yield 0,samples
        return
    stride=width-RECORDER_WINDOW_OVERLAP_SECONDS*RATE
    for start in range(0,samples,stride):
        end=min(samples,start+width)
        yield start,end-start
        if end==samples:return


def camera_windows(cam,rank,fps):
    seconds=float(cam['span']/fps)
    best=min(MAX_CAMERA_SECONDS,seconds)
    if not best:return
    last=round(max(0,seconds-best)*RATE)
    trials={0,last//2,last} if seconds>=100 else {0}
    if rank<12 and seconds>=120:
        trials.update(min(last,round(best*.75*k*RATE)) for k in range(1,5))
    if rank<18 and seconds>=100:
        trials.update(range(0,min(last,round(6*60*RATE))+1,round(best*.67*RATE)))
    for st in sorted(trials):yield st,best


def representative_cameras(videos, phase):
    # At most one long and one short representative per phase before taking
    # the next camera from that phase. Do not trust uncalibrated device clocks.
    buckets=defaultdict(list)
    for row in videos:buckets[phase.get(row['id'],0)].append(row)
    queues=[]
    for _,group in sorted(buckets.items()):
        short=[r for r in group if r['short_probe']]
        long=[r for r in group if not r['short_probe']]
        queues.append([r for pair in zip_longest(long,short) for r in pair if r is not None])
    return [r for batch in zip_longest(*queues) for r in batch if r is not None]


def recorder_pairs(rows, fps, *, windowed=False, phase=None, diagnostics=None, bounded=False,
                   progress=None):
    limit=WINDOWED_MAX_RECORDER_SECONDS if windowed else MAX_RECORDER_SECONDS
    report={} if diagnostics is None else diagnostics
    recs=[]
    for r in rows:
        if r['kind']!='audio' or not r['audio']:continue
        seconds=r['span']/fps
        if seconds<=36:continue
        reason=('unsupported_format' if r['path'].suffix.lower() not in RECORDER_SUFFIXES else
                'disabled' if r['audio'].get('disabled') or r['audio'].get('trackMuted') else
                'duration_limit' if seconds>limit else 'not_searched_budget')
        report[r['id']]=dict(status=reason,route='long',searched_windows=0,total_windows=0)
        if reason=='not_searched_budget':recs.append(r)
    if not recs:return []
    videos=sorted([dict(r,short_probe=r['span']/fps<37) for r in rows
                   if r['kind']=='video' and r['info'].get('audio')
                   and r['span']/fps>=(MIN_FOLDER_CAMERA_SECONDS if windowed else 37)],
                  key=lambda r:(-r['span'],r['start'],r['id']))
    if not videos:
        for rec in recs:report[rec['id']]['status']='no_eligible_camera'
        return []
    deep=[r for r in videos if not r['short_probe']][:DEEP_CAMERA_LIMIT]
    first=representative_cameras(videos,phase or {})[:FIRST_PASS_CAMERAS] if windowed else []
    by_id={r['id']:r for r in videos}
    @lru_cache(maxsize=24)
    def camera_pcm(cid,start,count):
        cam=by_id[cid]
        return read_audio(cam,cam['trim_seconds']+start/RATE,count)
    matches=[]
    deep_ids={r['id'] for r in sorted(recs,key=lambda r:(-r['span'],r['id']))[:2]}
    if windowed:
        # Round-robin source phases; within a phase prefer chronological order.
        grouped=defaultdict(list)
        for r in sorted(recs,key=lambda r:(r['start'],r['id'])):
            grouped[(phase or {}).get(r['id'],0)].append(r)
        chosen=[r for batch in zip_longest(*(g for _,g in sorted(grouped.items()))) for r in batch if r is not None]
        chosen=chosen[:FIRST_PASS_RECORDERS]
    else:
        chosen=[r for r in recs if r['id'] in deep_ids]
    windows_by_rec = {r['id']: list(recorder_windows(round(float(r['span']/fps)*RATE),windowed))
                      for r in chosen}
    # Compare a representative candidate against every recorder window;
    # omitting windows would hide duplicate audio elsewhere in the recording.
    allocation = (FOLDER_RECORDER_COMPARISONS // sum(map(len, windows_by_rec.values()))
                  if bounded and windows_by_rec else FIRST_PASS_CAMERAS)
    jobs=[]
    for rec in chosen:
        windows=windows_by_rec[rec['id']]
        full=deep if not bounded and rec['id'] in deep_ids else []
        if bounded:
            ordered = representative_cameras(videos,phase or {})
            candidates=ordered[:min(allocation,FIRST_PASS_CAMERAS)]
        else:
            test_ids={r['id'] for r in full}
            candidates=[*full,*(r for r in first if r['id'] not in test_ids)]
        plans=[(cam,list(camera_windows(cam,rank,fps)) if rank<len(full) else
                [(0,min(MAX_CAMERA_SECONDS,float(cam['span']/fps)))])
               for rank,cam in enumerate(candidates)]
        if plans:
            jobs.append((rec,windows,plans))
        elif not bounded:
            report[rec['id']]['status']='no_eligible_camera'

    steps = sum(len(windows)*(1+sum(len(excerpts) for _,excerpts in plans))
                for _,windows,plans in jobs)
    done=0
    if progress and steps:
        progress(0,steps,'外录解码与索引')

    for rec,windows,plans in jobs:
        found_by_excerpt=defaultdict(list)
        stats=report[rec['id']]
        stats['total_windows']=len(windows)
        stats['candidate_cameras']=len(plans)
        stats['eligible_cameras']=len(videos)
        stats['budget_limited']=len(plans)<len(videos)
        timing=defaultdict(float)
        scheduled_excerpts=sum(len(e) for _,e in plans)
        compared=set()
        for offset,length in windows:
            started=monotonic()
            try:
                recording=read_audio(rec,rec['trim_seconds']+offset/RATE,length/RATE)
            except (OSError,subprocess.SubprocessError,Unavailable):
                recording=None
            timing['recorder_decode']+=monotonic()-started
            started=monotonic()
            prepared=index(recording) if recording is not None else None
            timing['recorder_index']+=monotonic()-started
            done+=1
            if prepared is None:
                done+=scheduled_excerpts
            if progress:
                progress(done,steps,rec['path'].name)
            if prepared is None:
                continue
            delta=offset*TICKS_PER_SAMPLE
            tried=False
            for cam,excerpts in plans:
                for st,span in excerpts:
                    started=monotonic()
                    try:
                        samples=camera_pcm(cam['id'],st,span)
                    except (OSError,subprocess.SubprocessError,Unavailable):
                        samples=None
                    timing['camera_decode_or_cache']+=monotonic()-started
                    found=None
                    if samples is not None:
                        tried=True
                        compared.add(cam['id'])
                        started=monotonic()
                        found=match_excerpt(recording,prepared,samples,st)
                        timing['waveform_search']+=monotonic()-started
                    done+=1
                    if progress:
                        progress(done,steps,rec['path'].name+' · '+cam['path'].name)
                    if not found:continue
                    found=dict(found,referenceId=cam['id'],itemId=rec['id'],
                               relativeStartTicks=str(int(found['relativeStartTicks'])-delta),
                               verifiedItemRanges=[[str(int(a)+delta),str(int(b)+delta)]
                                                   for a,b in found['verifiedItemRanges']])
                    found_by_excerpt[cam['id'],st].append(found)
            stats['searched_windows']+=int(tried)
        stats['compared_cameras']=len(compared)
        stats['timings_seconds']=dict(timing)
        before=len(matches)
        for options in found_by_excerpt.values():
            offsets=[int(m['relativeStartTicks']) for m in options]
            # At overlapping windows the same excerpt should give the same
            # source position. Widely separated copies are ambiguous, not
            # permission to pick whichever copy happened to score highest.
            if max(offsets)-min(offsets)>round(.020*TICKS):continue
            matches.append(max(options,key=lambda m:(m['validWindows'],m['score'])))
        stats['status']=('proposed' if len(matches)>before else
                         'searched_no_evidence' if stats['searched_windows'] else 'not_compared')
    return matches

def short_recorder_pairs(rows, fps, *, diagnostics=None, bounded=False, progress=None):
    """Find short independent takes skipped by the long-recording index.

    Candidate ordering is deterministic and bounded; placement still needs
    the independent PCM check in chronology_export.
    """
    videos=[r for r in rows if r['kind']=='video' and r['audio'] and r['span']/fps>=5]
    recs=[r for r in rows if r['kind']=='audio' and r['audio']
          and 5<=r['span']/fps<=36 and not (r['disabled'] or r['audio'].get('trackMuted'))]
    candidates={r['id']:r for r in videos}
    @lru_cache(maxsize=24)
    def cam_audio(cid):
        cam=candidates[cid]
        seconds=float(cam['span']/fps)
        trim=cam['trim_seconds']
        # A bounded whole-sample pass for short takes and head/middle/tail for long ones.
        span=min(36,seconds)
        offsets=sorted({0,max(0,(seconds-span)/2),max(0,seconds-span)})
        return [(st,read_audio(cam,trim+st,span)) for st in offsets]
    result=[]
    report={} if diagnostics is None else diagnostics
    recs=sorted(recs,key=lambda r:(r['start'],r['id']))
    count=min(24,len(recs))
    camera_limit=(min(FOLDER_SHORT_RECORDER_CAMERAS,FOLDER_SHORT_RECORDER_COMPARISONS//(3*count))
                  if bounded and count else 80)
    plans={r['id']:sorted(videos,key=lambda v:(abs(v['start']-r['start']),v['start'],v['id']))[:camera_limit]
           for r in recs[:count]}
    before_all=0
    total=sum(1+len(cams) for cams in plans.values() if cams)
    if progress and total:
        progress(0,total,'短外录解码')
    for rec in recs:
        stats=report[rec['id']]=dict(route='short',status='not_searched_budget',
                                     searched_windows=0,total_windows=1,eligible_cameras=len(videos))
        if rec['id'] not in plans:continue
        if not videos:
            stats['status']='no_eligible_camera'
            continue
        best=plans[rec['id']]
        if not best:
            continue
        stats['status']='not_compared'
        before=len(result)
        compared=set()
        started=monotonic()
        try: rr=read_audio(rec,rec['trim_seconds'],float(rec['span']/fps))
        except (OSError,subprocess.SubprocessError,Unavailable):rr=None
        timing=dict(recorder_decode=monotonic()-started)
        before_all+=1 if rr is not None else 1+len(best)
        if progress:
            progress(before_all,total,rec['path'].name)
        stats['timings_seconds']=timing
        if rr is None:continue
        stats['candidate_cameras']=len(best)
        stats['budget_limited']=len(best)<len(videos)
        started=monotonic()
        for cam in best:
            try: trials=cam_audio(cam['id'])
            except (OSError,subprocess.SubprocessError,Unavailable):trials=[]
            for st, aa in trials:
                if aa is None or len(aa)<5*RATE or len(rr)<5*RATE:continue
                compared.add(cam['id'])
                support=[]
                try:
                    (lag,score,_,windows),details=estimate_with_evidence(
                        Audio('short recorder',0,rr),Audio('camera excerpt',0,aa),support=support)
                except Unavailable:
                    continue
                if details or not support:continue
                shift=round(st*RATE)-lag
                ranges=[[str(int(a)+lag*TICKS_PER_SAMPLE),str(int(b)+lag*TICKS_PER_SAMPLE)] for a,b in support]
                result.append(dict(referenceId=cam['id'],itemId=rec['id'],
                                   relativeStartTicks=str(shift*TICKS_PER_SAMPLE),
                                   verifiedItemRanges=ranges,score=score,validWindows=windows))
            before_all+=1
            if progress:
                progress(before_all,total,rec['path'].name+' · '+cam['path'].name)
        timing['camera_decode_and_search']=monotonic()-started
        stats['compared_cameras']=len(compared)
        stats['searched_windows']=int(bool(compared))
        if compared:stats['status']='proposed' if len(result)>before else 'searched_no_evidence'
    return result
