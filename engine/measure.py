"""Build candidate overlaps from recording patterns. No dates or pairs are hardcoded."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import itertools
import json
from pathlib import Path

import numpy as np
from scipy import signal
import soundfile as sf

from .cache import RATE, WIDTH, Windows, centers, videos

FILTER = signal.butter(4, [160, 3400], fs=RATE, btype='bandpass', output='sos')


def starts(row):
    # Mixer time has unknown timezone. Differences to camera clocks are estimated.
    timestamp = row['creation_time'] if 'length' in row else row['date'] + 'T' + row['creation_time'] + 'Z'
    return datetime.fromisoformat(timestamp).timestamp()


def infer_clock(cameras, mixes):
    # Near-duration takes vote on clock offset across all dates.
    votes = np.array([starts(m) - starts(c) for m, c in itertools.product(mixes, cameras)
                      if abs(c['length']-m['audio'][4]/RATE) < 20])
    if not votes.size:
        return None
    center = max(votes, key=lambda t: (np.abs(votes-t) < 12).sum())
    cluster = votes[np.abs(votes-center) < 12]
    if cluster.size < 2:
        return None
    return float(np.median(cluster))


def candidates(inventory):
    cameras, mixes = defaultdict(list), defaultdict(list)
    for c in videos(inventory):
        cameras[c['path'].split('/')[0].split(' ')[0]].append(c)
    for m in inventory['files']:
        if m['path'].startswith('内录混合声道/') and m.get('audio'):
            mixes[m['date']].append(m)
    for day in mixes.values():
        for device in cameras.values():
            correction = infer_clock(device, day)
            if correction is None:
                continue
            for m, c in itertools.product(day, device):
                delta = starts(m)-starts(c)-correction
                overlap = min(c['length'], delta+m['audio'][4]/RATE) - max(0, delta)
                if overlap > 40:
                    yield c, m, round(delta*RATE)


def ncc(x, y):
    """Absolute normalized cross-correlation for complete overlaps, with DC removal."""
    x = x-x.mean()
    n = len(x)
    def rolling(a):
        z = np.cumsum(np.r_[0., a], dtype=np.float64)
        return z[n:]-z[:-n]
    energy = rolling(y*y) - rolling(y)**2/n
    denom = np.sqrt(np.sum(x*x)*np.maximum(energy, 0))
    corr = signal.correlate(y, x, mode='valid', method='fft')
    return np.clip(np.abs(corr)/np.maximum(denom, 1e-12), 0, 1)


def localize(camera, mix):
    """Search at 8 kHz then refine around the winner at 48 kHz."""
    if len(mix) < len(camera):
        raise ValueError("Search range too short")
    x, y = (signal.sosfilt(FILTER, z) for z in (camera, mix))
    broad = ncc(x[::6], y[::6])
    i = int(np.argmax(broad))
    broad[max(i-40,0):i+41] = 0  # suppress ±5ms around chosen lag
    start = max(i*6-80, 0)
    fine = ncc(x, y[start:i*6+len(x)+81])
    j = int(np.argmax(fine))
    peak, other = float(fine[j]), float(np.max(broad))
    # Large clock errors smear a six-second peak. If the peak is isolated but
    # weak, independently re-search the central two seconds. Do not promote
    # a high peak found at a different event.
    if len(camera) == WIDTH and .10 <= peak < .14 and peak >= 3*other:
        pad = 2*RATE
        k, short_peak, alternate = localize(camera[pad:-pad], mix[pad:-pad])
        if abs(k-start-j) <= RATE//500 and short_peak > peak:
            return k, short_peak, alternate
    return start+j, peak, other


def measure(store, c, m, prediction, positions=None):
    observations = []
    mix_path = (store.root / m['path']).resolve(strict=True)
    if not mix_path.is_relative_to(store.root):
        raise ValueError("WAV outside selected folder")
    with sf.SoundFile(mix_path) as source:
        if source.samplerate != RATE or source.frames != m['audio'][4]:
            raise ValueError('Mixer metadata changed')
        for j, t in enumerate(positions if positions is not None else centers(c)):
            lo = max(t-prediction-8*RATE, 0)
            hi = min(t-prediction+WIDTH+8*RATE, source.frames)
            if hi-lo < WIDTH:
                continue
            source.seek(lo)
            y = source.read(hi-lo, dtype='float32', always_2d=True).mean(axis=1)
            x = store.read(c['path'], t, WIDTH)
            lag, peak, alt = localize(x, y)
            observations.append(dict(index=j, center=t+WIDTH//2, offset_samples=t-lo-lag,
                                     peak=round(peak, 6), alternative=round(alt, 6)))
    return dict(ref=c['path'], mix=m['path'], prediction_samples=prediction, observations=observations)


def survey(store, inventory):
    with ThreadPoolExecutor(3) as pool:
        for row in pool.map(lambda task: measure(store, *task), candidates(inventory)):
            yield row


if __name__ == '__main__':
    import sys
    root, cache_dir, inventory = sys.argv[1:]
    for result in survey(Windows(root, cache_dir), json.loads(Path(inventory).read_text())):
        print(json.dumps(result, ensure_ascii=False), flush=True)
