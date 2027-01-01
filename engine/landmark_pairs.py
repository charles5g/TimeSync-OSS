"""Find camera candidates with no common time-of-day clock, then verify PCM."""
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
import subprocess
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import numpy as np
from scipy import ndimage, signal
from .manual_sync import RATE,TICKS_PER_SAMPLE,Unavailable
from .recorder_locator import read_audio

HOP=160
SIZE=512
BANDSTOP=220  # FFT bin, not Hz; upper limit ~3.4kHz.
MIN_VOTES=6

def landmarks(x):
    if len(x)<3*RATE:return []
    # Use local spectral maxima instead of comparing recording levels.
    frames=np.lib.stride_tricks.sliding_window_view(x,SIZE)[::HOP]
    spectrum=np.abs(np.fft.rfft(frames*np.hanning(SIZE)))[:,9:BANDSTOP]
    maxima=spectrum==ndimage.maximum_filter(spectrum,size=(5,5))
    means=np.maximum(np.mean(spectrum,axis=1),.001)
    peaks=[]
    for t in range(0,len(spectrum),1):
        candidates=np.flatnonzero(maxima[t] & (spectrum[t]>means[t]*3.5))
        for f in sorted(candidates,key=lambda i:-spectrum[t,i])[:3]:
            peaks.append((t,int(f)+9))
    out=set()
    for i,(t,f) in enumerate(peaks):
        added=0
        for tt,ff in peaks[i+1:i+36]:
            dt=tt-t
            if dt<5:continue
            if dt>30:break
            out.add(((f//2,ff//2,dt//2),t))
            added+=1
            if added>=4:break
    return sorted(out)

def verify(reference,item,proposed):
    # Correlation is only local around a candidate. Require independent
    # time windows, unique peaks and consistent signed residual.
    shift=round(proposed*RATE)
    # Fingerprint nomination is coarse; search beyond its bucket error while
    # keeping the same peak, uniqueness and cross-window agreement gates.
    radius=round(.40*RATE)
    width=RATE
    lo=max(0,radius-shift)+RATE//2
    hi=min(len(reference)-radius-width-shift,len(item)-width)-RATE//2
    if hi-lo<3*RATE:return None
    probes=np.unique(np.round(np.linspace(lo,hi,min(22,1+(hi-lo)//(2*RATE)))).astype(int))
    seen=[]
    for p in probes:
        a=reference[p+shift-radius:p+shift+width+radius].astype(float)
        b=item[p:p+width].astype(float);b-=b.mean()
        if np.std(b)<.0003:continue
        sums=np.r_[0,np.cumsum(a)];sq=np.r_[0,np.cumsum(a*a)]
        den=np.sqrt(np.maximum((sq[width:]-sq[:-width]-(sums[width:]-sums[:-width])**2/width)*np.dot(b,b),1e-14))
        c=np.abs(signal.correlate(a,b,'valid',method='fft'))/den
        k=int(c.argmax());pk=float(c[k]);g=round(.018*RATE)
        other=max(np.max(c[:max(0,k-g)],initial=0),np.max(c[k+g+1:],initial=0))
        if pk>=.33 and pk>=1.16*other and pk-other>=.055 and g<k<len(c)-g:
            seen.append((int(p),k-radius,pk))
    if len(seen)<3:return None
    clusters=[]
    for _,j,_ in seen:
        q=[e for e in seen if abs(e[1]-j)<=.008*RATE]
        if len(q)>=3 and q[-1][0]-q[0][0]>=3*RATE:clusters.append(q)
    if not clusters:return None
    best=max(clusters,key=lambda q:(len(q),sum(e[2] for e in q)))
    off=round(np.median([q[1] for q in best]))
    if any(abs(np.median([v[1] for v in q])-off)>.020*RATE for q in clusters):return None
    blocks=[]
    for p,_,_ in best:
        if not blocks or p-blocks[-1][-1]>12*RATE:blocks.append([])
        blocks[-1].append(p)
    support=[(b[0],b[-1]+RATE) for b in blocks if len(b)>=3 and b[-1]-b[0]>=3*RATE]
    if not support:return None
    return shift+off,support,float(np.median([q[2] for q in best])),len(best)

def source_match(reference, item, verified):
    """Convert one verified excerpt pair into trimmed clip coordinates."""
    lag,support,quality,windows=verified
    a,b=reference["window_offset"],item["window_offset"]
    return dict(referenceId=reference["origin_id"],itemId=item["origin_id"],
                relativeStartTicks=str((lag+(a-b)*RATE)*TICKS_PER_SAMPLE),
                verifiedItemRanges=[[str((lo+b*RATE)*TICKS_PER_SAMPLE),str((hi+b*RATE)*TICKS_PER_SAMPLE)]
                                    for lo,hi in support],
                score=quality,validWindows=windows,evidenceMethod="landmark")


def nominate(rows, fps, reader=read_audio, diagnostics=None, observe=None, compared=None, targets=None):
    # Disk-backed global index keeps cross-window candidates without retaining
    # all PCM or landmark postings in memory. Common motifs remain rejected.
    videos=[];original_duration={}
    for r in rows:
        if r["kind"]!="video" or not r["info"].get("audio") or r["span"]/fps<5:continue
        duration=float(r["span"]/fps)
        original_duration[r["id"]]=duration
        # Bounded excerpts overlap, covering arbitrary offsets across long takes.
        for offset in range(0,min(int(duration),4*3600),50):
            remaining=duration-offset
            if remaining<5:break
            videos.append({**r,"id":r["id"]+"#"+str(offset),"origin_id":r["id"],
                           "window_offset":offset,"trim_seconds":r["trim_seconds"]+offset,
                           "span":min(55,remaining)*fps})
        if duration>4*3600 and diagnostics is not None:
            diagnostics["landmark_duration_excluded"]=diagnostics.get("landmark_duration_excluded",0)+1
    video={r["id"]:r for r in videos}
    priority={r["id"]: (0 if original_duration[r["origin_id"]]<20 else 1,r["id"]) for r in videos}
    started=time.monotonic()
    out=[]; review=[]; review_pairs=set()
    with tempfile.TemporaryDirectory(prefix="timesync-landmarks-") as tmp:
        pcm_paths={}
        pcm_used=0
        # Keep the working excerpts for a full wedding section on disk.
        # Rereading uncached excerpts can revisit the source on every candidate.
        pcm_cap=768 * 1024 * 1024
        def read_excerpt(key):
            r=video[key]
            try:return reader(r,r["trim_seconds"],min(float(r["span"]/fps),55))
            except (OSError,subprocess.SubprocessError,Unavailable):return None

        @lru_cache(maxsize=4)
        def audio(key):
            stored=pcm_paths.get(key)
            return np.load(stored,allow_pickle=False) if stored else read_excerpt(key)

        db=sqlite3.connect(str(Path(tmp)/"index.sqlite"))
        try:
            # This index is scratch data rebuilt from scratch on every call.
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA cache_size=-65536")
            db.execute("CREATE TABLE features (feature INTEGER, item TEXT, t INTEGER)")
            def extract(r):
                x=audio(r['id'])
                return x, (landmarks(x) if x is not None and len(x)>=RATE*5 else [])
            # Keep both queued excerpts and concurrent decoders bounded. The
            # main thread alone writes SQLite in original deterministic order.
            with ThreadPoolExecutor(max_workers=2) as pool:
                for i in range(0,len(videos),4):
                    batch=videos[i:i+4]
                    for r,(samples,features) in zip(batch,pool.map(extract,batch)):
                        if features and pcm_used+samples.nbytes<=pcm_cap:
                            dst=Path(tmp)/f"pcm-{len(pcm_paths)}.npy"
                            np.save(dst,samples,allow_pickle=False)
                            pcm_paths[r["id"]]=dst
                            pcm_used+=samples.nbytes
                        # The second bin fits in seven bits and the lag in four.
                        # Keep the index compact without changing feature equality.
                        db.executemany("INSERT INTO features VALUES (?,?,?)",
                                       (((f1*128+f2)*16+lag,r["id"],int(t))
                                        for (f1,f2,lag),t in features))
            extracted=time.monotonic()
            # Common features cannot produce a vote. Determine their counts
            # once, avoiding millions of LIMIT 257 queries on dense material.
            db.execute("CREATE INDEX feature_idx ON features(feature,item,t)")
            db.execute("CREATE INDEX item_idx ON features(item,feature,t)")
            rejected={key for key, in db.execute(
                "SELECT feature FROM features GROUP BY feature HAVING COUNT(*)>256")}
            db.commit()

            @lru_cache(maxsize=16384)
            def postings(feature):
                batch=db.execute("SELECT item,t FROM features WHERE feature=?",(feature,)).fetchall()
                counts=Counter(item for item,_ in batch)
                common=len(counts)>16
                widespread=common and len({video[key]['origin_id'] for key in counts})>16
                return common,widespread,tuple((item,t) for item,t in batch if counts[item]<=16)
            indexed=time.monotonic()
            for r in videos:
                if observe: observe(r["path"])
                a=r["id"]; votes=defaultdict(lambda:defaultdict(set))
                for feature,t in db.execute("SELECT feature,t FROM features WHERE item=?",(a,)):
                    # Reject features common across many windows, but do not
                    # let repetitions within one noisy excerpt suppress a
                    # distinct, otherwise rare feature everywhere else.
                    if feature in rejected:
                        if diagnostics is not None:diagnostics["feature_postings_excluded"]=diagnostics.get("feature_postings_excluded",0)+1
                        continue
                    common,widespread,batch=postings(feature)
                    if common:
                        if diagnostics is not None:diagnostics["feature_common_excluded"]=diagnostics.get("feature_common_excluded",0)+1
                        if widespread or original_duration[r["origin_id"]]>=20:continue
                    for b,st in batch:
                        if priority[a]>=priority[b] or video[a]["camera"]==video[b]["camera"] or video[a]["origin_id"]==video[b]["origin_id"]:continue
                        votes[b][round((t-st)/4)].add(t)
                candidates=[]
                for b,h in votes.items():
                    if diagnostics is not None:diagnostics['landmark_pairs_nominated']=diagnostics.get('landmark_pairs_nominated',0)+1
                    # Even a union of every bucket cannot qualify here.
                    if sum(map(len,h.values())) < MIN_VOTES:
                        if diagnostics is not None:diagnostics['landmark_insufficient_votes']=diagnostics.get('landmark_insufficient_votes',0)+1
                        continue
                    scores=[(len(set().union(*(h.get(k+i,set()) for i in (-1,0,1)))),k) for k in h]
                    n,k=max(scores)
                    if n<MIN_VOTES:
                        if diagnostics is not None:diagnostics['landmark_insufficient_votes']=diagnostics.get('landmark_insufficient_votes',0)+1
                        continue
                    near=set().union(*(h.get(k+i,set()) for i in (-1,0,1)))
                    if max(near)-min(near)<RATE/HOP*3:
                        if diagnostics is not None:diagnostics['landmark_votes_too_close']=diagnostics.get('landmark_votes_too_close',0)+1
                        continue
                    if max((v for v,z in scores if abs(k-z)>4),default=0)>=n*.86:
                        if diagnostics is not None:diagnostics['landmark_ambiguous_peaks']=diagnostics.get('landmark_ambiguous_peaks',0)+1
                        continue
                    candidates.append((-n,b,k*4*HOP/RATE))
                if diagnostics is not None:diagnostics["landmark_candidates_excluded"]=diagnostics.get("landmark_candidates_excluded",0)+max(0,len(candidates)-8)
                for _,b,guess in sorted(candidates)[:8]:
                    if targets is not None and video[a]['origin_id'] not in targets and video[b]['origin_id'] not in targets:
                        continue   # fallback search: only pairs that involve an unplaced clip
                    if compared is not None:
                        compared.add(tuple(sorted((video[a]["origin_id"],video[b]["origin_id"]))))
                    aa,bb=audio(a),audio(b)
                    if aa is None or bb is None:continue
                    got=verify(aa,bb,guess)
                    if not got:
                        if diagnostics is not None:diagnostics['landmark_waveform_rejected']=diagnostics.get('landmark_waveform_rejected',0)+1
                        # This independent path is advisory only: it never
                        # contributes to `out` or places an unverified clip.
                        pair=tuple(sorted((video[a]['origin_id'],video[b]['origin_id'])))
                        if diagnostics is not None and pair not in review_pairs:
                            long_id,short_id=(a,b) if len(aa)>=len(bb) else (b,a)
                            long_audio,short_audio=(aa,bb) if len(aa)>=len(bb) else (bb,aa)
                            if 7*RATE<=len(short_audio)<=20*RATE and len(long_audio)>=len(short_audio)+RATE:
                                from .multiband_verify import inspect
                                check=inspect(long_audio,short_audio)
                                status=check.get('status','unknown')
                                diagnostics['review_second_'+status]=diagnostics.get('review_second_'+status,0)+1
                                if check.get('status')=='review_candidate':
                                    local=check['offset']
                                    expected=guess if long_id==a else -guess
                                    if abs(local-expected)<=.4:
                                        relative=local+video[long_id]['trim_seconds']-video[short_id]['trim_seconds']
                                        review.append(dict(referenceId=video[long_id]['origin_id'],itemId=video[short_id]['origin_id'],
                                            relativeSeconds=round(relative,6),status='review_only',scope='excerpt_only'))
                                        review_pairs.add(pair)
                                    else:
                                        diagnostics['review_disagreed_with_nomination']=diagnostics.get('review_disagreed_with_nomination',0)+1
                        continue
                    out.append(source_match(video[a],video[b],got))
            if diagnostics is not None:
                for key,seconds in (("fingerprintDecodeAndExtractSeconds",extracted-started),
                                    ("fingerprintIndexSeconds",indexed-extracted),
                                    ("fingerprintVoteAndVerifySeconds",time.monotonic()-indexed)):
                    diagnostics[key]=round(diagnostics.get(key,0.)+seconds,4)
                stats=postings.cache_info()
                diagnostics['postings_cache_hits']=stats.hits
                diagnostics['postings_cache_misses']=stats.misses
        finally: db.close()
    if diagnostics is not None:
        confirmed={tuple(sorted((m['referenceId'],m['itemId']))) for m in out}
        diagnostics.setdefault('review_candidates',[]).extend(m for m in review if tuple(sorted((m['referenceId'],m['itemId']))) not in confirmed)
    return out


def independent_span(ref,item,ref_in,item_in,frames,fps):
    """Second read at the actual frame-rounded source positions, not proposal probes."""
    sec=float(frames/fps)
    if sec<2:return False
    margin=.15
    ref_start=ref['trim_seconds']+float(ref_in/fps)
    item_start=item['trim_seconds']+float(item_in/fps)
    width=round(.55*RATE);radius=round(.13*RATE)
    interior=max(0,sec-(width+radius)/RATE)
    checks=(.13,.24,.34,.50,.66,.76,.87)
    good=[];opposing=0
    shared={}
    def pull(row,origin,at):
        # Read each short source interval once. For long matches explicitly
        # visit the middle and tail, instead of inspecting only the first minute.
        chunk=0. if sec<=60 else at
        token=(id(row),chunk)
        head=max(0.,origin+chunk-margin)
        if token not in shared:
            shared[token]=read_audio(row,head,sec+.3 if sec<=60 else 1.0)
        return shared[token],round((origin+at-head)*RATE)
    # Both files are independent reads; overlap their ffmpeg startup while
    # keeping at most two decoders in flight and retaining the same samples.
    if sec<=60 and ref is not item:
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures=(pool.submit(pull,ref,ref_start,0.),pool.submit(pull,item,item_start,0.))
                for future in futures:future.result()
        except (OSError,subprocess.SubprocessError,Unavailable):return False
    one_frame=round(RATE/float(fps))+8
    for portion in checks:
        at=interior*portion
        try:
            aa,ai=pull(ref,ref_start,at)
            bb,bi=pull(item,item_start,at)
        except (OSError,subprocess.SubprocessError,Unavailable):return False
        if aa is None or bb is None or ai<radius or ai+radius+width>len(aa) or bi<0 or bi+width>len(bb):continue
        x=aa[ai-radius:ai+radius+width].astype(float)
        y=bb[bi:bi+width].astype(float);y-=y.mean()
        if np.std(y)<.0003:continue
        v=np.r_[0.,np.cumsum(x)];q=np.r_[0.,np.cumsum(x*x)]
        den=np.sqrt(np.maximum((q[width:]-q[:-width]-(v[width:]-v[:-width])**2/width)*np.dot(y,y),1e-14))
        cc=np.abs(signal.correlate(x,y,'valid',method='fft'))/den
        i=int(cc.argmax()); delta=abs(i-radius); score=float(cc[i])
        if delta<=one_frame and score>=.28:good.append(portion)
        if delta>one_frame and score>=.38:opposing+=1
    return (len(good)>=3 and good[0]<=.34 and good[-1]>=.66
            and all(b-a<=.43 for a,b in zip(good,good[1:])) and opposing<2)
