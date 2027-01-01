"""Audio-only event search: nominations are review-only, never placements."""
import numpy as np
from scipy import signal
RATE=8000; HOP=400; NFFT=800

def features(audio,*,chunk_frames=2400):
    if len(audio)<NFFT:return np.empty((4,0))
    freq=np.fft.rfftfreq(NFFT,1/RATE);parts=[];previous=None
    for start in range(0,len(audio)-NFFT+1,chunk_frames*HOP):
        chunk=audio[start:min(len(audio),start+chunk_frames*HOP+NFFT-HOP)]
        _,_,z=signal.stft(chunk,fs=RATE,nperseg=NFFT,noverlap=NFFT-HOP,boundary=None,padded=False)
        power=np.abs(z);bands=[];last=[]
        for i,(lo,hi) in enumerate(((100,350),(350,800),(800,1800),(1800,3400))):
            p=np.log1p(200*np.mean(power[(freq>=lo)&(freq<hi)],axis=0))
            bands.append(np.maximum(np.diff(p,prepend=p[0] if previous is None else previous[i]),0));last.append(p[-1])
        previous=last;parts.append(np.asarray(bands,dtype='float32'))
    return np.concatenate(parts,axis=1)

def feature_search(reference,item,*,max_seconds=4*3600):
    if len(reference)>max_seconds*RATE or len(item)<5*RATE:return []
    a=features(reference);b=features(item)
    # Independent middle remains available for the later waveform audit.
    n=min(30,b.shape[1]//4)
    if n<15 or a.shape[1]<n:return []
    starts=sorted(set([0,n,b.shape[1]-2*n,b.shape[1]-n]))
    total=np.zeros(a.shape[1]+b.shape[1],dtype='float64');count=np.zeros_like(total)
    for start in starts:
        scores=[]
        for x,y in zip(a,b):
            q=y[start:start+n].astype(float);q-=q.mean();energy=np.dot(q,q)
            if energy<1e-16:continue
            sums=np.r_[0,np.cumsum(x,dtype=float)];sq=np.r_[0,np.cumsum(x*x,dtype=float)]
            den=np.sqrt(np.maximum((sq[n:]-sq[:-n]-(sums[n:]-sums[:-n])**2/n)*energy,1e-20))
            scores.append(signal.correlate(x,q,'valid',method='fft')/den)
        if not scores:continue
        values=np.mean(scores,axis=0);begin=b.shape[1]-start
        total[begin:begin+len(values)]+=values;count[begin:begin+len(values)]+=1
    valid=count>=2
    if not valid.any():return []
    score=np.full_like(total,-1.);score[valid]=total[valid]/count[valid]
    rank,_=signal.find_peaks(score,distance=round(2*RATE/HOP))
    if not len(rank):rank=np.array([int(np.argmax(score))])
    rank=sorted(rank,key=lambda j:-score[j])[:8];best=int(rank[0]);far=max((float(score[j]) for j in rank[1:] if abs(j-best)*HOP/RATE>.4),default=0.)
    return [{'offset':float((j-b.shape[1])*HOP/RATE),'score':float(score[j]),'remote_score':far if j==best else None,'ambiguous':bool(score[best]<.12 or far>=float(score[best])*.8)} for j in rank]

def fit_offsets(points):
    if len(points)<3:return {'status':'insufficient'}
    points=sorted(points);t=np.asarray([p[0] for p in points],float);y=np.asarray([p[1] for p in points],float)
    slopes=[(y[j]-y[i])/(t[j]-t[i]) for i in range(len(t)) for j in range(i+1,len(t)) if t[j]!=t[i]]
    if not slopes:return {'status':'insufficient'}
    slope=float(np.median(slopes));intercept=float(np.median(y-slope*t));res=float(np.max(np.abs(y-(intercept+slope*t))))
    return {'status':'jump' if res>.012 else 'stable','slope':slope,'intercept':intercept,'max_residual':res}

def usable_review(candidate):
    g=candidate.get('globalReview',{});w=g.get('windows',[]);spread=g.get('holdoutOffsetSpreadSeconds')
    return bool(g.get('searched_all') and spread is not None and spread<=.012 and len(w)==2 and all(z['candidate_score']>z['remote_score'] for z in w))

def search_rows(rows,fps,*,diagnostics,reader=None,check_identity=True):
    """Small-job preview only; never turns any proposal into a placement."""
    from .recorder_locator import read_audio
    from pathlib import Path
    import subprocess
    reader=reader or read_audio
    media=[r for r in rows if r.get('kind')=='video' and r.get('info',{}).get('audio') and float(r['span']/fps)>=5]
    from bisect import bisect_left
    from collections import defaultdict
    groups=defaultdict(list)
    for row in media:groups[row['camera']].append(row)
    def key(r):return (float(r.get('capture') or 0),str(r['id']))
    for group in groups.values():group.sort(key=key)
    group_times={cam:[key(r) for r in group] for cam,group in groups.items()}
    # Round-robin all sources, considering nearest time and the beginning/end
    # of each other camera before a second candidate for any one source.
    queues=[]
    cameras=sorted(groups,key=str)
    def spread(group):
        # Visit endpoints and recursive midpoints before nearby positions.
        from collections import deque
        if not group:return []
        order=[0];ranges=deque([(0,len(group)-1)])
        if len(group)>1:order.append(len(group)-1)
        while ranges:
            lo,hi=ranges.popleft();mid=(lo+hi)//2
            if mid<=lo or mid>=hi:continue
            order.append(mid);ranges.extend(((lo,mid),(mid,hi)))
        return [group[i] for i in order]
    spread_groups={cam:spread(groups[cam]) for cam in cameras}
    camera_index={cam:i for i,cam in enumerate(cameras)}
    for pos in range(max((len(g) for g in spread_groups.values()),default=0)):
        for cam in cameras:
            if pos>=len(spread_groups[cam]):continue
            row=spread_groups[cam][pos]
            q=[]
            ci=camera_index[cam]
            targets=cameras if len(cameras)<=8 else [cameras[j] for j in sorted({0,len(cameras)//2,len(cameras)-1,(ci+1)%len(cameras)})]
            for other in targets:
                if other==cam:continue
                g=groups[other];i=bisect_left(group_times[other],key(row))
                for j in (i,i-1,0,len(g)//2,len(g)-1):
                    if 0<=j<len(g):q.append((row,g[j]))
            queues.append(q)
    selected=[];seen=set()
    while queues and len(selected)<24:
        nxt=[]
        for q in queues:
            while q:
                a,b=q.pop(0);pair=tuple(sorted((str(a['id']),str(b['id']))))
                if pair not in seen:
                    seen.add(pair);selected.append((a,b));break
            if q:nxt.append(q)
            if len(selected)>=24:break
        queues=nxt
    total=(len(media)*(len(media)-1)-sum(len(g)*(len(g)-1) for g in groups.values()))//2
    out=[];searched=0;failed=0;deferred=max(0,total-len(selected))
    def identity(r):
        st=Path(r['path']).stat();return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)
    for a,b in selected:
        # Put the longer source on the reference side, preserving signed time.
        if float(a['span']/fps)<float(b['span']/fps):a,b=b,a
        da=float(a['span']/fps);db=float(b['span']/fps)
        if da>2400 or db>120:deferred+=1;continue
        try:
            stamp=identity(a) if check_identity else None;itemstamp=identity(b) if check_identity else None
            ref=reader(a,a['trim_seconds'],da);item=reader(b,b['trim_seconds'],db)
            if ref is None or item is None:raise ValueError('no audio')
            candidates=feature_search(ref,item);searched+=1
            if check_identity and (identity(a)!=stamp or identity(b)!=itemstamp):raise ValueError('source changed')
            if candidates:
                c=candidates[0]
                out.append({'referenceId':a['id'],'itemId':b['id'],'relativeSeconds':round(c['offset']+a['trim_seconds']-b['trim_seconds'],6),'status':'review_only','scope':'partial_overlap_coarse_event','coarseEvidence':c})
        except (OSError,ValueError,subprocess.SubprocessError):failed+=1
    diagnostics.update(anchorless_status='complete_with_deferred' if deferred else 'complete',anchorless_search_scope='partial_overlap_coarse_event',anchorless_pairs_searched=searched,anchorless_pairs_deferred=deferred,anchorless_failures=failed)
    return out

def drift_holdout(ref,item,offset,fps,*,reader=None):
    """Independent separated windows for advisory drift only; no time stretch."""
    from .recorder_locator import read_audio
    import subprocess
    reader=reader or read_audio;duration=float(item['span']/fps);rdur=float(ref['span']/fps)
    if duration<12:return {'status':'insufficient','reason':'short_item'}
    points=[];windows=[];width=.8;radius=.3
    for at in np.linspace(3.2,duration-4.,3):
        loc=offset+at
        if loc-radius<0 or loc+width+radius>rdur:return {'status':'insufficient','reason':'holdout_outside_overlap'}
        try:
            a=reader(ref,ref['trim_seconds']+loc-radius,width+2*radius);b=reader(item,item['trim_seconds']+at,width)
            if a is None or b is None or len(b)<round(width*RATE)-4 or len(a)<len(b):return {'status':'insufficient','reason':'decode'}
            b=b.astype(float);b-=b.mean();a=a.astype(float);n=len(b);energy=np.dot(b,b);s=np.r_[0,np.cumsum(a)];sq=np.r_[0,np.cumsum(a*a)]
            den=np.sqrt(np.maximum((sq[n:]-sq[:-n]-(s[n:]-s[:-n])**2/n)*energy,1e-20));corr=np.abs(signal.correlate(a,b,'valid',method='fft'))/den
            k=int(np.argmax(corr));peak=float(corr[k]);guard=round(.018*RATE);other=max(np.max(corr[:max(0,k-guard)],initial=0),np.max(corr[k+guard+1:],initial=0));observed=float(offset-radius+k/RATE)
            windows.append({'item_start':round(float(at),3),'offset':observed,'score':peak,'local_competitor':float(other)})
            if peak>=.33 and peak>=1.16*other and peak-other>=.055:points.append((float(at),observed))
        except (OSError,ValueError,subprocess.SubprocessError):return {'status':'insufficient','reason':'decode'}
    result=fit_offsets(points);result['windows']=windows;result['scope']='advisory_audio_delay_only';return result
