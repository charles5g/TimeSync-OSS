"""Full-range project waveform nomination and local, high-rate verification."""
from dataclasses import dataclass

import numpy as np
from scipy import fft

from .waveform_pcm import COARSE_RATE
from .waveform_refine import rolling_variance, valid_ncc


def scan_positions(short, width):
    count = min(5, len(short) // width)
    return np.linspace(0, len(short) - width, count, dtype=int)


class CoarseSearch:
    def __init__(self):
        self.prepared = {}

    def observations(self, ref, item):
        # Orient each search along the longer source and map lags back to
        # reference time. Match only complete windows.
        hay, short, sign = (ref, item, 1) if len(ref.samples) >= len(item.samples) else (item, ref, -1)
        width = min(COARSE_RATE * 4, len(short.samples) // 4)
        size = fft.next_fast_len(len(hay.samples), real=True)
        key = (hay.item_id, width)
        prepared = self.prepared.get(key)
        if prepared is None:
            variance = rolling_variance(hay.samples, width)
            norm = np.sqrt(np.maximum(variance, 1e-10)).astype(np.float32)
            norm[variance < width * 1e-10] = np.inf
            prepared = (fft.rfft(hay.samples, size), norm)
            # Keep only the common reference and current working pair in RAM.
            if len(self.prepared) >= 2:
                del self.prepared[next(iter(self.prepared))]
            self.prepared[key] = prepared
        spectrum, norm = prepared
        rows = []
        for position in scan_positions(short.samples, width):
            needle = short.samples[position:position+width]
            centered = needle - needle.mean()
            energy = np.linalg.norm(centered)
            if energy < np.sqrt(width * 1e-10):
                continue
            cross = spectrum * np.conj(fft.rfft(centered, size))
            scores = fft.irfft(cross, size)[:len(norm)]
            np.abs(scores, out=scores)
            scores /= norm
            scores /= energy
            # Retain competing events for the cross-window uniqueness gate.
            for _ in range(4):
                dest = int(scores.argmax())
                peak = float(scores[dest])
                if peak < .045:
                    break
                start = position if sign == 1 else dest
                rows.append(((dest-position)*sign, int(start), int(position), peak))
                radius = round(.35 * COARSE_RATE)
                scores[max(0, dest-radius):dest+radius+1] = 0
        return rows


def cluster(rows, tolerance):
    """Count distinct probes even when one probe supplies multiple peaks."""
    groups = []
    for center, *_ in rows:
        by_probe = {}
        for row in rows:
            lag, _, probe, score = row
            if abs(center - lag) <= tolerance and (probe not in by_probe or by_probe[probe][3] < score):
                by_probe[probe] = row
        groups.append(list(by_probe.values()))
    return sorted(groups, key=lambda g: (len(g), sum(x[3] for x in g)), reverse=True)


# A fixed time tolerance corresponding to three 59.94 fps frames.
CLUSTER_RADIUS = round(3 * 1001 / 60000 * COARSE_RATE)


@dataclass
class Candidate:
    lag: int
    probes: list
    runner_up: int


def overlap_observations(ref, item, center):
    radius = round(.35 * COARSE_RATE)
    first = max(0, -center)
    stop = min(len(item.samples), len(ref.samples) - center)
    width = min(4 * COARSE_RATE, (stop - first) // 4)
    if width < COARSE_RATE:
        return []
    last = stop - width
    # Sample every 20 seconds or less, with at least four disjoint
    # probes for short clips and with probes near both overlap boundaries.
    count = max(4, int(np.ceil((last - first) / (20 * COARSE_RATE))) + 1)
    rows = []
    for start in np.linspace(first, last, count, dtype=int):
        nominal = start + center
        begin = max(0, nominal - radius)
        end = min(len(ref.samples), nominal + width + radius)
        scores = valid_ncc(ref.samples[begin:end], item.samples[start:start + width])
        if not len(scores):
            continue
        strongest = scores.max()
        for _ in range(3):
            i = int(scores.argmax())
            peak = float(scores[i])
            if peak < max(.065, .79 * strongest):
                break
            rows.append((begin + i - start, int(start), int(start), peak))
            guard = round(.018 * COARSE_RATE)
            scores[max(0, i - guard):i + guard + 1] = 0
    return rows


def coarse_candidate(search, ref, item):
    seeds = cluster(search.observations(ref, item), .4 * COARSE_RATE)
    hypotheses = []
    for seed in seeds:
        if len(seed) < 2:
            break
        center = int(round(np.median([x[0] for x in seed])))
        if any(abs(center - previous) <= .50 * COARSE_RATE for previous, _ in hypotheses):
            continue
        groups = cluster(overlap_observations(ref, item, center), CLUSTER_RADIUS)
        if groups:
            hypotheses.append((center, groups[0]))
    if not hypotheses:
        return None
    hypotheses.sort(key=lambda x: (len(x[1]), sum(p[3] for p in x[1])), reverse=True)
    _, best = hypotheses[0]
    lag = int(round(np.median([x[0] for x in best])))
    secondary = max((len(g) for _, g in hypotheses[1:]
                     if abs(np.median([x[0] for x in g]) - lag) > COARSE_RATE), default=0)
    return Candidate(lag, best, secondary)
