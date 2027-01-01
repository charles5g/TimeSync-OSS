"""Test frozen estimates at fresh times with no parameter updates, including alternate tracks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile

from .cache import RATE, WIDTH, Windows, centers
from .measure import measure
from .solve import VALIDATION, quality, residual

AUDIT = (0.025, 0.275, 0.575, 0.725, 0.975)


def fresh_positions(c):
    total = c['audio'][4]
    used = centers(c) + [round(total*f)-WIDTH//2 for f in VALIDATION]
    result = []
    for f in AUDIT:
        p = min(max(round(total*f)-WIDTH//2, 0), total-WIDTH)
        if all(abs(p-t)>=WIDTH for t in used):
            result.append(p)
    return result


def audit(store, inventory, frozen):
    media = {r['path']:r for r in inventory['files']}

    def task(pair):
        g, model = pair
        m, c = media[g['mix']], media[model['ref']]
        observations = measure(store, c, m, model['prediction_samples'], fresh_positions(c))['observations']
        errors = []
        for obs in observations:
            obs['usable'] = quality(obs)
            obs['error_ms'] = residual(obs, model['offset_samples'])
            if obs['usable']:
                errors.append(abs(obs['error_ms']))
        return dict(id=g['id'], ref=model['ref'], selected=g['ref']==model['ref'],
                    frozen_offset_samples=model['offset_samples'], usable=len(errors),
                    max_ms=max(errors,default=None), consistent=len(errors)>=3 and max(errors)<=5,
                    observations=observations)

    pairs = [(g,m) for g in frozen['groups'] for m in g['matches'] if m['offset_samples'] is not None]
    with ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(task,pairs))
    by_id = {r['id']:r for r in rows if r['selected']}
    accepted = [g['id'] for g in frozen['groups'] if g['status']=='verified_waveform'
                and by_id.get(g['id'],{}).get('consistent',False)]
    return dict(sample_rate=RATE, verified_primary=accepted,
                review=[g['id'] for g in frozen['groups'] if g['id'] not in accepted],
                checks=rows)


if __name__=='__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root')
    p.add_argument('inventory',type=Path)
    p.add_argument('frozen',type=Path)
    p.add_argument('--cache')
    args=p.parse_args()
    with tempfile.TemporaryDirectory(prefix='timesync-audit-') as tmp:
        result=audit(Windows(args.root,args.cache or tmp),json.loads(args.inventory.read_text()),
                     json.loads(args.frozen.read_text()))
        print(json.dumps(result,ensure_ascii=False,indent=2))
