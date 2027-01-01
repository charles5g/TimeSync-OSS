"""Bounded clock-guided nominations; clocks are never placement evidence."""
from bisect import bisect_left
from collections import defaultdict

def predicted_pairs(rows, clocks, fps, *, limit_per_item=16, diagnostics=None):
    cameras=defaultdict(list)
    for r in rows:
        if r.get('kind')!='video' or r['id'] not in clocks:continue
        start=float(clocks[r['id']]);end=start+float(r['span']/fps)
        cameras[r['camera']].append((start,end,r['id']))
    for group in cameras.values():group.sort()
    output=[];excluded=0
    for cam in sorted(cameras):
        for start,end,rid in cameras[cam]:
            candidates=[]
            for other in sorted(cameras):
                if other<=cam:continue
                group=cameras[other]; stop=bisect_left(group,(end-float(3),))
                for bstart,bend,bid in group[:stop]:
                    overlap=min(end,bend)-max(start,bstart)
                    if overlap>=3:candidates.append((-overlap,bid,bstart-start))
            candidates.sort();excluded+=max(0,len(candidates)-limit_per_item)
            output.extend((rid,bid,offset) for _,bid,offset in candidates[:limit_per_item])
    if diagnostics is not None:diagnostics['joint_clock_candidates_excluded']=excluded
    return output

from .manual_sync import RATE,TICKS_PER_SAMPLE,Unavailable
from .landmark_pairs import verify
from .recorder_locator import read_audio
from .global_review import audit
import subprocess

def globally_unique(ref,item,offset,fps,*,reader=read_audio):
    a={'duration':float(ref['span']/fps),'trim':ref['trim_seconds']}
    b={'duration':float(item['span']/fps),'trim':item['trim_seconds']}
    def trimmed(row,start,length):
        source=ref if row is a else item
        return reader(source,start+row['trim'],length)
    result=audit(a,b,offset,reader=trimmed,check_identity=False)
    if not result.get('searched_all') or result.get('status')!='complete':return False
    if result.get('holdoutOffsetSpreadSeconds') is None or result['holdoutOffsetSpreadSeconds']>.012:return False
    windows=result.get('windows',[])
    return len(windows)==2 and all(w['candidate_score']>=.33 and w['candidate_score']>=1.3*w['remote_score'] for w in windows)

def corroborate(rows,proposals,fps,*,reader=read_audio,diagnostics=None,max_audits=4):
    """Verify locally; returned ranges still require downstream independent recheck."""
    ix={r['id']:r for r in rows};out=[];audits=0
    for a,b,offset in proposals:
        ref,item=ix[a],ix[b]
        ra=max(0.,offset-5.);ib=max(0.,-offset-5.)
        try:
            x=reader(ref,ref['trim_seconds']+ra,min(55.,float(ref['span']/fps)-ra))
            y=reader(item,item['trim_seconds']+ib,min(55.,float(item['span']/fps)-ib))
        except (OSError,subprocess.SubprocessError,Unavailable):x=y=None
        if x is None or y is None:
            if diagnostics is not None:diagnostics['joint_clock_decode_failed']=diagnostics.get('joint_clock_decode_failed',0)+1
            continue
        got=verify(x,y,offset-ra+ib)
        if got is None:
            if diagnostics is not None:diagnostics['joint_clock_waveform_rejected']=diagnostics.get('joint_clock_waveform_rejected',0)+1
            continue
        lag,ranges,score,windows=got
        relative=lag+round((ra-ib)*RATE)
        if audits>=max_audits:
            if diagnostics is not None:diagnostics['joint_clock_audit_budget_excluded']=diagnostics.get('joint_clock_audit_budget_excluded',0)+1
            continue
        audits+=1
        if not globally_unique(ref,item,relative/RATE,fps,reader=reader):
            if diagnostics is not None:diagnostics['joint_clock_global_rejected']=diagnostics.get('joint_clock_global_rejected',0)+1
            continue
        out.append({'referenceId':a,'itemId':b,'relativeStartTicks':str(relative*TICKS_PER_SAMPLE),'verifiedItemRanges':[[str((lo+round(ib*RATE))*TICKS_PER_SAMPLE),str((hi+round(ib*RATE))*TICKS_PER_SAMPLE)] for lo,hi in ranges], 'score':score,'validWindows':windows})
    if diagnostics is not None:diagnostics['joint_clock_verified']=len(out)
    return out
