"""Estimate constant offsets. Never assume waveform measurement equals lip sync."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import itertools
import json
from pathlib import Path
import statistics
import tempfile

from .cache import RATE, WIDTH, Windows
from .measure import measure, survey


TOL = RATE // 200  # 5 ms
VALIDATION = (0.13, 0.425, 0.87)


def quality(o):
    return o['peak'] >= 0.14 and o['peak'] >= 1.25 * o['alternative']


def residual(o, offset):
    return round((o['offset_samples'] - offset) * 1000 / RATE, 5)


def fit(row, frames):
    """Estimate on training windows only. Retain competing peaks and outliers."""
    observations = row['observations']
    eligible = [o for o in observations if quality(o)]
    if len(eligible) < 2:
        return dict(**row, offset_samples=None, status='unmatched', drift_ppm=None, score=0,
                    max_residual_ms=None, valid_windows=len(eligible), coverage=0)
    offset = round(statistics.median(o['offset_samples'] for o in eligible))
    inliers = [o for o in eligible if abs(o['offset_samples'] - offset) <= TOL]
    residuals = [abs(residual(o, offset)) for o in eligible]
    coverage = ((inliers[-1]['center']-inliers[0]['center'])/frames if inliers else 0.)
    # Estimate slope of candidate offset against source (mix) sample index.
    slopes = [(b['offset_samples']-a['offset_samples']) /
              ((b['center']-b['offset_samples'])-(a['center']-a['offset_samples']))
              for a,b in itertools.combinations(eligible, 2)
              if b['center'] - a['center'] > 20*RATE]
    drift = round(statistics.median(slopes)*1e6, 3) if len(eligible)>=4 and slopes else None
    status = 'candidate' if len(inliers)>=4 and max(residuals)<=5 else 'review'
    score = sum(min(o['peak'],.8) for o in inliers)*min(1., coverage/.6)
    return dict(**row, offset_samples=offset, drift_ppm=drift, status=status,
                max_residual_ms=max(residuals), valid_windows=len(eligible),
                coverage=round(coverage,4), score=round(score,5))


def rank(match):
    return (match['status']=='candidate',match['offset_samples'] is not None,match['score'])


def check(match, validation, aligned=True):
    """Never replace a reference after seeing its holdout measurements."""
    offset = match['offset_samples']
    reasons = []
    usable = [o for o in validation if quality(o)]
    if match['status'] != 'candidate':
        reasons.append('training_inconsistent_or_weak')
    if match['coverage'] < 0.6:
        reasons.append('partial_recording')
    if len(usable) < 2:
        reasons.append('insufficient_holdouts')
    errors = [abs(residual(o, offset)) for o in usable] if offset is not None else []
    if errors and max(errors)>5:
        reasons.append('holdout_error_over_5ms')
    if not aligned:
        reasons.append('inconsistent_group_headers')
    return dict(status=('unmatched' if offset is None else 'review' if reasons else 'verified_waveform'),
                reasons=reasons, valid_holdouts=len(errors),
                max_holdout_ms=max(errors,default=None), holdouts=validation)


def solve(store, inventory, rows):
    by_name = {f['path']:f for f in inventory['files']}
    by_group = defaultdict(list)
    for r in rows:
        by_group[Path(r['mix']).stem].append(fit(r, by_name[r['mix']]['audio'][4]))

    def group(key):
        batch = inventory['groups'][key]
        matches = sorted(by_group[key], key=rank, reverse=True)
        base = dict(id=key, mix=f'内录混合声道/{key}.wav', matches=matches)
        if not matches or matches[0]['offset_samples'] is None:
            return dict(**base, status='unmatched', ref=None, offset_samples=None,
                        max_residual_ms=None, drift_ppm=None, reasons=['no_reliable_overlap'])
        best = matches[0]
        c, m = by_name[best['ref']], by_name[best['mix']]
        positions = [round(c['audio'][4]*f)-WIDTH//2 for f in VALIDATION]
        validation = measure(store, c, m, best['prediction_samples'], positions)['observations']
        outcome = check(best, validation, batch['aligned_headers'])
        return dict(**base, **outcome, ref=best['ref'], offset_samples=best['offset_samples'],
                    drift_ppm=best['drift_ppm'], coverage=best['coverage'],
                    max_residual_ms=max(best['max_residual_ms'], outcome['max_holdout_ms'] or 0))

    with ThreadPoolExecutor(3) as pool:
        groups = list(pool.map(group, inventory['groups']))
    return dict(sample_rate=RATE, convention='mix_start_minus_ref_start',
                policy='constant_offset_only', groups=groups)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root')
    p.add_argument('inventory',type=Path)
    p.add_argument('--cache')
    args = p.parse_args()
    inv = json.loads(args.inventory.read_text())
    with tempfile.TemporaryDirectory(prefix='timesync-') as transient:
        store = Windows(args.root, args.cache or transient)
        print(json.dumps(solve(store, inv, survey(store, inv)), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
