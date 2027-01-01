"""Get fresh waveform evidence for review-only groups without changing the primary verdict."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse, json, tempfile

from .cache import RATE, WIDTH, Windows, centers
from .measure import measure
from .audit import fresh_positions
from .solve import VALIDATION, quality, residual


def unused(c):
    """At most one new six-second window per twelfth of the clip, clear of prior tests."""
    n = c['audio'][4]
    seen = centers(c) + fresh_positions(c) + [round(n*f)-WIDTH//2 for f in VALIDATION]
    result = []
    for i in range(12):
        lo,hi = n*i//12, n*(i+1)//12-WIDTH
        if lo>hi: continue
        pool = range(lo,hi+1,RATE//2)
        p = max(pool,key=lambda t:min(abs(t-u) for u in seen))
        if all(abs(p-u)>=WIDTH for u in seen):
            result.append(p)
    return result


def describe_spans(parts, total):
    """Use mixer samples as origin for start/stop clips. Report all missing intervals."""
    missing=[]
    end=0
    for lo,hi in sorted(parts):
        if hi<=0 or lo>=total: continue
        if lo>end: missing.append([end,lo])
        end=max(end,min(hi,total))
    if end<total: missing.append([end,total])
    return dict(uncovered_samples=missing,overlap_fraction=round(1-sum(b-a for a,b in missing)/total,6))


def investigate(store, inv, first, audit):
    media={r['path']:r for r in inv['files']}
    previous={(r['id'],r['ref']):r for r in audit['checks']}
    def inspect(pair):
        g,m=pair
        ref=m['ref']
        frozen=m['offset_samples']
        prior=previous[g['id'],ref]
        if frozen!=prior['frozen_offset_samples']: raise ValueError(ref)
        c=media[ref]
        extra=measure(store,c,media[g['mix']],m['prediction_samples'],unused(c))['observations']
        old=m['observations']+prior['observations']+(g['holdouts'] if ref==g['ref'] else [])
        for x in extra:
            x.update(usable=quality(x),error_ms=residual(x,frozen))
        valid=[x for x in extra if x['usable']]
        all_valid=[x for x in old+extra if quality(x)]
        maximum=max((abs(residual(x,frozen)) for x in all_valid),default=None)
        span=(max(x['center'] for x in valid)-min(x['center'] for x in valid))/c['audio'][4] if valid else 0
        usable=(m['status']=='candidate' and prior['consistent'] and len(valid)>=5 and
                span>=.6 and maximum is not None and maximum<=5)
        return dict(ref=ref,primary=g['ref']==ref,offset_samples=frozen,
                    mixer_interval=[-frozen,c['audio'][4]-frozen],
                    previous_and_new_max_ms=maximum,new_valid=len(valid),span=round(span,5),
                    supported_clip=usable,windows=extra)
    rows=[]
    with ThreadPoolExecutor(3) as pool:
        for g in first['groups']:
            if g['id'] not in audit['review']: continue
            group=inv['groups'][g['id']]
            refs=list(pool.map(inspect,[(g,m) for m in g['matches'] if m['offset_samples'] is not None]))
            segments=defaultdict(list)
            for r in refs:
                if r['supported_clip'] and group['aligned_headers']:
                    segments[Path(r['ref']).parts[0].split(' ')[0]].append(r['mixer_interval'])
            rows.append(dict(id=g['id'],status='review',refs=refs,
                coverage={k:describe_spans(v,group['samples']) for k,v in segments.items()}))
    return dict(sample_rate=RATE,policy='supplement_only',groups=rows)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root')
    parser.add_argument('--evidence',type=Path,default=Path('evidence'))
    args=parser.parse_args()
    inputs=[json.loads((args.evidence/(n+'.json')).read_text()) for n in ('inventory','engine','engine_audit')]
    with tempfile.TemporaryDirectory(prefix='timesync-review-') as tmp:
        print(json.dumps(investigate(Windows(args.root,tmp),*inputs),ensure_ascii=False,indent=2))
