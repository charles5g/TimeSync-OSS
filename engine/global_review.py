"""Whole-reference search for held-out short audio, advisory only.

No returned value authorizes an edit. Chunked reads bound memory, and the
results state explicitly when the reference cannot be searched completely.
"""
from pathlib import Path
import math
import subprocess
import numpy as np
from scipy import signal
from .recorder_locator import read_audio

RATE=8000
MAX_REFERENCE_SECONDS=4*3600
MAX_AUDITS=4

def _identity(row):
    s=Path(row['path']).stat()
    return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns

def audit(reference,item,expected,*,reader=read_audio,check_identity=True,chunk_seconds=60):
    duration=float(reference['duration']);qdur=float(item['duration'])
    if duration>MAX_REFERENCE_SECONDS:return {'status':'reference_too_long','searched_all':False}
    if expected+qdur<=0 or expected>=duration:return {'status':'outside_overlap','searched_all':False}
    # The existing detector consumes [.3,3.3] and [duration-3.3,duration-.3].
    # Divide the untouched middle into two disjoint excerpts, with margins.
    middle=qdur-6.6
    if middle<.5:return {'status':'insufficient_holdout','searched_all':False}
    width=min(.8,(middle-.1)/2)
    if width<.2:return {'status':'insufficient_holdout','searched_all':False}
    positions=(3.35,3.35+width+.05)
    if any(expected+p<0 or expected+p+width>duration for p in positions):
        return {'status':'holdout_outside_overlap','searched_all':False}
    try:
        ids=(_identity(reference),_identity(item)) if check_identity else None
        query=reader(item,0,qdur)
        if query is None or len(query)<round(qdur*RATE)-RATE//20:return {'status':'query_unavailable','searched_all':False}
        sos=signal.butter(4,[200,1400],btype='bandpass',fs=RATE,output='sos')
        y=signal.sosfiltfilt(sos,query.astype(float));y=np.diff(y,prepend=y[0]);n=round(width*RATE)
        needles=[]
        for pos in positions:
            x=y[round(pos*RATE):round(pos*RATE)+n].copy();x-=x.mean();e=float(np.dot(x,x))
            if e<1e-12:return {'status':'insufficient_audio','searched_all':False}
            needles.append((pos,x,e))
        results=[{'item_start':p,'duration':width,'candidate_score':0.,'candidate_offset':None,'remote_score':0.,'remote_offset':None,'best_score':0.,'best_offset':None} for p in positions]
        for start in range(0,int(np.ceil(duration)),chunk_seconds):
            length=min(chunk_seconds+2,duration-start)
            if length<=width:break
            raw=reader(reference,start,length)
            if raw is None or len(raw)<round(length*RATE)-RATE//20:return {'status':'reference_unavailable','searched_all':False}
            x=signal.sosfiltfilt(sos,raw.astype(float));x=np.diff(x,prepend=x[0])
            sums=np.r_[0.,np.cumsum(x)];sq=np.r_[0.,np.cumsum(x*x)]
            var=np.maximum(sq[n:]-sq[:-n]-(sums[n:]-sums[:-n])**2/n,1e-20)
            for (pos,q,energy),res in zip(needles,results):
                corr=np.abs(signal.correlate(x,q,'valid',method='fft'))/np.sqrt(var*energy)
                off=start+np.arange(len(corr))/RATE-pos
                local=np.abs(off-expected)<=.05
                if local.any():
                    inds=np.flatnonzero(local);k=int(inds[np.argmax(corr[local])])
                    if corr[k]>res['candidate_score']:res['candidate_score']=float(corr[k]);res['candidate_offset']=float(off[k])
                remote=np.abs(off-expected)>.4
                if remote.any():
                    inds=np.flatnonzero(remote);k=int(inds[np.argmax(corr[remote])])
                    if corr[k]>res['remote_score']:res['remote_score']=float(corr[k]);res['remote_offset']=float(off[k])
                k=int(np.argmax(corr))
                if corr[k]>res['best_score']:res['best_score']=float(corr[k]);res['best_offset']=float(off[k])
        if check_identity and ids!=(_identity(reference),_identity(item)):return {'status':'source_changed','searched_all':False}
        offsets=[w['candidate_offset'] for w in results if w['candidate_offset'] is not None]
        spread=max(offsets)-min(offsets) if len(offsets)==len(results) else None
        return {'status':'complete','searched_all':True,'reference_seconds':duration,'expected_offset':expected,
                'holdoutOffsetSpreadSeconds':spread,'windows':results,'decision':'review_only'}
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):return {'status':'unavailable','searched_all':False}

def audit_candidates(candidates,rows,fps,*,budget=MAX_AUDITS,auditor=audit):
    """Annotate only review candidates, never change placement proposals."""
    byid={r['id']:r for r in rows}
    for index,c in enumerate(candidates):
        if index>=budget:
            c['globalReview']={'status':'not_searched_budget','searched_all':False}
            continue
        ref=byid.get(c.get('referenceId'));item=byid.get(c.get('itemId'))
        if not ref or not item:
            c['globalReview']={'status':'source_not_found','searched_all':False};continue
        try:
            seconds=float(c['relativeSeconds'])
            if not math.isfinite(seconds):raise ValueError('invalid offset')
            # Candidate offsets are in original source coordinates; the
            # search operates on the two selected, possibly trimmed ranges.
            rtrim=float(ref['trim_seconds']);itrim=float(item['trim_seconds'])
            a={'path':ref['path'],'duration':float(ref['span']/fps),'trim':rtrim}
            b={'path':item['path'],'duration':float(item['span']/fps),'trim':itrim}
            def trimmed_reader(row,start,length):return read_audio(row,start+row['trim'],length)
            c['globalReview']=auditor(a,b,seconds-rtrim+itrim,reader=trimmed_reader)
            c['globalReview']['offsetCorrectionSeconds']=rtrim-itrim
        except (KeyError,TypeError,ValueError,ZeroDivisionError):
            c['globalReview']={'status':'invalid_candidate','searched_all':False}
