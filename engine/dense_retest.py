"""Dense re-measurement of weak single edges.

An edge that stands alone (no second, independent piece of evidence) and was
measured on three windows or fewer is neither trusted nor thrown away. Around
its measured offset (+-3 frames) the two clips' real overlap is cut into as many
independent windows as fit (4 s each, at most 16), every window is
cross-correlated at 16 kHz with sub-sample interpolation, and the edge is kept
only if at least 5 windows agree within 8 ms and they are at least 60 % of the
usable windows. The final offset is the median of the agreeing windows, never
the original three-window value.

Both the folder path (engine.folder_graph) and the current-sequence path
(engine.timeline_graph) call retest_weak_edges(); audio comes from the job's
shared PcmCache (engine.time_first).
"""
from dataclasses import dataclass, field, replace
from math import ceil, floor
from statistics import median
import time

import numpy as np
from scipy import signal

from .graph_solve import AudioEdge, Pair, TICKS_PER_SECOND
from .manual_sync import Unavailable, read_channel
from .waveform_refine import bandpass, valid_ncc

RATE = 16_000
SEARCH_FRAMES = 3            # +- frames around the original measurement
WINDOW_SECONDS = 4.
MIN_WINDOW_SECONDS = 1.5
MAX_WINDOWS = 16
AGREE_SECONDS = .008         # windows must agree within +-8 ms
MIN_AGREEING = 5
MIN_SHARE = .6
MIN_PEAK = .04               # a window's correlation peak must reach this to be eligible
WEAK_WINDOWS = 3             # edges with this many windows or fewer are retested


@dataclass
class RetestStats:
    attempts: int = 0
    accepted: int = 0
    rejected: int = 0
    unreadable: int = 0
    seconds: float = 0.
    details: list = field(default_factory=list)


def _peak(scores, rate):
    k = int(scores.argmax())
    peak = float(scores[k])
    delta = 0.
    if 0 < k < len(scores) - 1:
        left, right = float(scores[k - 1]), float(scores[k + 1])
        denominator = left - 2 * peak + right
        if denominator < 0:
            delta = max(-.5, min(.5, .5 * (left - right) / denominator))
    guard = round(.012 * rate)
    rival = max(scores[:max(0, k - guard)].max(initial=0), scores[k + guard + 1:].max(initial=0))
    return k + delta, peak, float(rival)


def remeasure(cache, a, b, offset_seconds, fps):
    """Dense windows for clip pair (a reference, b item); returns a result dict or None if unreadable."""
    la, lb = float(a["span"] / fps), float(b["span"] / fps)
    radius = SEARCH_FRAMES / float(fps) + .002
    low, high = max(0., -offset_seconds) + radius, min(lb, la - offset_seconds) - radius
    length = high - low
    if length < MIN_WINDOW_SECONDS:
        return dict(windows=0, valid=0, agreeing=0, median=None, spread_ms=None, reason="overlap_too_short",
                    overlap=max(0., length))
    width = min(WINDOW_SECONDS, max(MIN_WINDOW_SECONDS, length / MIN_AGREEING))
    count = max(1, min(MAX_WINDOWS, floor(length / width)))
    starts = np.linspace(low, high - width, count) if count > 1 else [low]
    lags, usable = [], 0
    for q in starts:
        ref_start = q + offset_seconds - radius
        try:
            reference = cache.window(a, ref_start, width + 2 * radius, RATE)
            item = cache.window(b, q, width, RATE)
        except (Unavailable, OSError, ValueError):
            return None
        reference, item = bandpass(reference, RATE), bandpass(item, RATE)
        if np.std(reference) < 1e-5 or np.std(item) < 1e-5:
            continue                                   # silence: not a usable window
        scores = valid_ncc(reference, item)
        if not len(scores):
            continue
        usable += 1
        k, peak, rival = _peak(scores, RATE)
        if peak >= MIN_PEAK and peak >= 1.1 * rival:
            lags.append((ref_start + k / RATE - q, peak, float(q), float(width)))
    best = []
    for centre, *_ in lags:
        near = [w for w in lags if abs(w[0] - centre) <= AGREE_SECONDS]
        near = [w for w in near if abs(w[0] - median(x[0] for x in near)) <= AGREE_SECONDS]
        if len(near) > len(best):
            best = near
    out = dict(windows=len(starts), valid=usable, agreeing=len(best), overlap=length)
    if best:
        centre = median(w[0] for w in best)
        out.update(median=centre, spread_ms=max(abs(w[0] - centre) for w in best) * 1000,
                   peak=float(median(w[1] for w in best)), members=best)
    else:
        out.update(median=None, spread_ms=None)
    needed = min(MIN_AGREEING, max(3, ceil(length / 5)))
    out["passed"] = bool(best) and len(best) >= needed and len(best) >= MIN_SHARE * usable
    return out


class ChannelCache:
    """Retest the same original channels that nominated this edge."""
    def __init__(self, a, b, channels):
        self.samples = {}
        for row, channel in zip((a,b), channels):
            self.samples[row["id"]] = read_channel(row["seed"], "timeline", int(channel)).samples

    def window(self, row, start, seconds, rate):
        samples = self.samples[row["id"]]
        start_index = max(0, round(start * 8000))
        end_index = max(start_index, round((start + seconds) * 8000))
        return signal.resample_poly(samples[start_index:end_index], rate, 8000)

    def get(self, row, fps):
        samples = self.samples[row["id"]]
        return samples, signal.resample_poly(samples, 1, 4)


def retested_edge(edge, result):
    members = result["members"]
    receipt = (("windows", result["windows"]), ("valid", result["valid"]), ("agreeing", result["agreeing"]),
               ("originalOffsetTicks", str(edge.offset_ticks)), ("originalWindows", edge.windows),
               ("originalMethod", edge.method), ("medianSeconds", round(result["median"], 6)),
               ("spreadMs", round(result["spread_ms"], 3)))
    unit = TICKS_PER_SECOND // RATE
    return AudioEdge(edge.a, edge.b, round(result["median"] * RATE) * unit,
                     tuple(sorted((round(q * TICKS_PER_SECOND), round((q + w) * TICKS_PER_SECOND))
                                  for _, _, q, w in members)),
                     min(1., result["peak"]), result["agreeing"], "dense-retest", True,
                     result["spread_ms"], float(result["overlap"]), receipt)


def _unique(cache, a, b, offset, fps):
    """The agreeing sound must not also occur elsewhere in the clip (repeated chorus)."""
    from .time_first import unique_in_clip
    try:
        return unique_in_clip(cache.get(a, fps)[1], cache.get(b, fps)[1], offset)
    except (Unavailable, OSError, ValueError):
        return False


def weak_pairs(solution):
    """Used pairs that stand on a single piece of weak evidence (<= 3 windows each)."""
    for used in solution.used:
        if used.grade != "strong-single":
            continue
        observations = used.pair.observations
        if all(e.windows <= WEAK_WINDOWS and e.method != "dense-retest" for e in observations):
            yield used.pair


def retest_weak_edges(solution, evidence, rows, fps, cache, stats=None):
    """Replace each weak single pair's edges by its dense re-measurement, or drop them.

    `evidence` is the AudioEdge list that produced `solution`; returns the new list
    (the same list when nothing is weak). Rows are keyed by id.
    """
    stats = stats if stats is not None else RetestStats()
    started = time.monotonic()
    replaced = {}
    for pair in weak_pairs(solution):
        edges = [e for e in evidence if {e.a, e.b} == {pair.a, pair.b}]
        if not edges:
            continue
        best = max(edges, key=lambda e: (e.windows * e.ncc, e.windows))
        a, b = rows[best.a], rows[best.b]
        stats.attempts += 1
        began = time.monotonic()
        active_cache = cache
        if best.method == "channel_windows":
            try:
                proof = dict(best.receipt)
                active_cache = ChannelCache(a, b, (proof["referenceChannel"], proof["itemChannel"]))
            except (Unavailable, OSError, KeyError, ValueError):
                active_cache = None
        result = None if active_cache is None else remeasure(active_cache, a, b, float(best.offset_ticks) / TICKS_PER_SECOND, fps)
        record = dict(referenceId=best.a, itemId=best.b, method=best.method, originalWindows=best.windows,
                      originalNcc=round(best.ncc, 4), originalOffsetFrames=float(best.offset_ticks * fps / TICKS_PER_SECOND))
        if result is None:
            stats.unreadable += 1
            stats.rejected += 1
            record.update(accepted=False, reason="audio_unreadable")
            replaced[id(best)] = None
        else:
            record.update({k: (round(v, 4) if isinstance(v, float) else v) for k, v in result.items()
                           if k in ("windows", "valid", "agreeing", "median", "spread_ms", "reason", "peak")})
            if result["passed"] and not _unique(active_cache, a, b, result["median"], fps):
                result["passed"], result["reason"] = False, "repeated_sound"
                record["reason"] = "repeated_sound"
            if result["passed"]:
                new = retested_edge(best, result)
                record.update(accepted=True, offsetFrames=float(new.offset_ticks * fps / TICKS_PER_SECOND))
                stats.accepted += 1
                replaced[id(best)] = new
            else:
                record.update(accepted=False)
                stats.rejected += 1
                replaced[id(best)] = None
        record["seconds"] = round(time.monotonic() - began, 3)
        stats.details.append(record)
        for e in edges:
            if e is not best:
                replaced[id(e)] = None
    stats.seconds += time.monotonic() - started
    if not replaced:
        return evidence
    result = []
    for e in evidence:
        if id(e) not in replaced:
            result.append(e)
        elif replaced[id(e)] is not None:
            result.append(replaced[id(e)])
    return result


def receipt(stats):
    return dict(attempts=stats.attempts, accepted=stats.accepted, rejected=stats.rejected,
                unreadable=stats.unreadable, seconds=round(stats.seconds, 3), edges=stats.details)
