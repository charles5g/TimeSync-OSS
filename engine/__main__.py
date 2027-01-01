"""Run the multi-day workflow with frozen-reference validation, emitting JSON to stdout."""
import argparse
import json
from pathlib import Path
import tempfile

from .audit import audit
from .cache import Windows
from .measure import survey
from .solve import solve


def summarize(frozen, audited):
    primary = {r['id']:r for r in audited['checks'] if r['selected']}
    result = []
    for group in frozen['groups']:
        check = primary.get(group['id'])
        row = {k:v for k,v in group.items() if k not in ('matches','holdouts')}
        if check:
            if (check['ref'],check['frozen_offset_samples']) != (row['ref'],row['offset_samples']):
                raise ValueError('Attempted to audit a different model')
            row.update(audit_usable=check['usable'],audit_max_ms=check['max_ms'])
            row['max_residual_ms']=max(row['max_residual_ms'],check['max_ms'] or 0)
        if row['status'] == 'verified_waveform' and (not check or not check['consistent']):
            row['status']='review'
            row['reasons']=[*row['reasons'],'independent_audit_failed']
        result.append(row)
    return dict(sample_rate=frozen['sample_rate'],convention=frozen['convention'],
                policy=frozen['policy'],groups=result)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root')
    p.add_argument('inventory',type=Path)
    p.add_argument('--cache')
    args=p.parse_args()
    inv=json.loads(args.inventory.read_text())
    with tempfile.TemporaryDirectory(prefix='timesync-') as tmp:
        store=Windows(args.root,args.cache or tmp)
        result=solve(store, inv, survey(store, inv))
        print(json.dumps(summarize(result,audit(store, inv, result)),ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
