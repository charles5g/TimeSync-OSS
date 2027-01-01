"""Use capture times to nominate comparisons, never as sync evidence."""
from functools import lru_cache
from bisect import bisect_left, bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path
from threading import Lock
from .manual_sync import (decode, estimate_with_evidence, read_channel, partitioned_channel_match, media_signature, Unavailable,
                          TICKS_PER_SAMPLE, RATE)

def nearby_camera_pairs(rows, fps, baseline, diagnostics=None, decode_fn=None, *,
                        calibrated=None, include=None, compared=None):
    decode_fn=decode_fn or decode
    from export.chronology import organize
    from .manual_sync import TICKS_PER_SECOND
    ordered, _, edges=organize(rows,baseline,TICKS_PER_SECOND)
    # Only the validated clock edges can correct capture metadata. Locations
    # without a correction can still nominate an ordinary same-clock comparison.
    eligible=[r for r in rows if r['kind']=='video' and r['info'].get('audio') and r['capture'] is not None]
    by_id={r['id']:r for r in eligible}
    clocks={}
    ordered_ids={r["id"] for r in ordered}
    for r in eligible:
        if calibrated is not None:
            if r['id'] in calibrated:
                clocks[r['id']]=calibrated[r['id']]
            continue
        cam_corrections={value for (cam,epoch),value in edges.items() if cam==r['camera']}
        delta=next(iter(cam_corrections)) if r["id"] in ordered_ids and len(cam_corrections)==1 else 0
        clocks[r['id']]=r['capture']+delta+r['trim_seconds']
    ids=sorted(clocks,key=lambda p:(clocks[p],p))
    # Search each other camera around each time; inspect a bounded number per
    # camera on each side, independent of the total number of clips.
    cameras=defaultdict(list)
    for key in ids:cameras[by_id[key]["camera"]].append((clocks[key],key))
    times={c:[t for t,_ in seq] for c,seq in cameras.items()}
    def candidates():
        for a in ids:
            ar=by_id[a]; at=clocks[a]; a_len=min(float(ar["span"]/fps),120)
            for cam,seq in cameras.items():
                if cam==ar["camera"]:continue
                ts=times[cam]; mid=bisect_left(ts,at)
                raw_lo=bisect_left(ts,at-120);raw_hi=bisect_right(ts,at+a_len+4)
                lo=max(raw_lo,mid-8);hi=min(raw_hi,mid+8)
                if diagnostics is not None:diagnostics["nearby_window_excluded"]=diagnostics.get("nearby_window_excluded",0)+(lo-raw_lo)+(raw_hi-hi)
                for bt,b in seq[lo:hi]:
                    if (at,a)>=(bt,b):continue
                    br=by_id[b]; b_len=min(float(br["span"]/fps),120)
                    if min(at+a_len,bt+b_len)-bt>=3:yield a,b
    @lru_cache(maxsize=20)
    def audio(i):
        try:return decode_fn(by_id[i]['seed'],'timeline')
        except Unavailable:return None
    @lru_cache(maxsize=20)
    def channels(i, signature):
        values=[]
        for index in range(2):
            try:values.append(read_channel(by_id[i]['seed'],'timeline',index))
            except Unavailable as exc:
                if str(exc)=='source_changed_during_decode':raise
                values.append(None)
        if media_signature(Path(by_id[i]['seed']['path']).stat()) != signature:
            raise Unavailable('source_changed_during_decode')
        return values
    fallback_lock=Lock()
    fallback_count=0
    def compare(pair):
        nonlocal fallback_count
        a,b=pair
        first,second=audio(a),audio(b)
        if first is None or second is None:return None
        support=[]
        try:
            (lag,score,_,windows),details=estimate_with_evidence(first,second,support)
        except Unavailable:
            details = {"mode":"unavailable"}
        if not details and support:
            return dict(referenceId=a,itemId=b,relativeStartTicks=str(lag*TICKS_PER_SAMPLE),evidenceMethod="timeline",
                       verifiedItemRanges=support,score=score,validWindows=windows)
        with fallback_lock:
            if fallback_count>=32:return None
            fallback_count+=1
        try:
            signatures=[media_signature(Path(by_id[k]['seed']['path']).stat()) for k in (a,b)]
            evidence, details, ranges=partitioned_channel_match(channels(a,signatures[0]),channels(b,signatures[1]))
            if signatures != [media_signature(Path(by_id[k]['seed']['path']).stat()) for k in (a,b)]:
                return None
        except (Unavailable,OSError):return None
        return dict(referenceId=a,itemId=b,relativeStartTicks=str(evidence[0]*TICKS_PER_SAMPLE),
                    verifiedItemRanges=ranges,score=evidence[1],validWindows=evidence[3],waveformEvidence=details)

    def selected():
        for a,b in candidates():
            if include is not None and not include(a,b):
                continue
            if compared is not None:
                compared.add(tuple(sorted((a,b))))
            yield a,b

    if calibrated is None:
        yield from filter(None,map(compare,selected()))
    else:
        pairs=selected()
        with ThreadPoolExecutor(max_workers=4) as pool:
            while batch:=list(islice(pairs,8)):
                yield from filter(None,pool.map(compare,batch))
