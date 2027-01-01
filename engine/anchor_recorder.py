"""Place every camera clip against one long audio-only recording (the anchor).

The recorder is the master clock. For each clip we first predict where it
sits in the recording from capture metadata (and from the clock offset already
confirmed for that camera), then search only +-KNOWN_RADIUS (learned clock) or +-WIDE_RADIUS (not yet learned) seconds there.
Only when no prediction exists do we search the whole recording. A coarse
feature search proposes a position, and a local high-rate pass then measures
the offset of *that clip's own span*: drift is fitted per clip and never
applied as a speed change to the recording.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from math import ceil
from statistics import median
import re

import numpy as np
from scipy import signal

from .manual_sync import (RATE, TICKS_PER_SECOND, TICKS_PER_SAMPLE, Unavailable,
                          media_signature, read_pcm)
from .recorder_locator import index, match_excerpt, recorder_windows
from .waveform_refine import match_window, bandpass, valid_ncc
from .graph_solve import AudioEdge

MIN_ANCHOR_SECONDS = 900          # "long recording" threshold (15 min)
MIN_CLIP_SECONDS = 13        # below this a clip is 'short': needs a predicted position
MIN_SHORT_SECONDS = 4        # shortest clip we try at all
KNOWN_RADIUS = 30.            # camera clock already learned for this card
WIDE_RADIUS = 1200.           # clock not learned yet (20 min)
WINDOW_RADIUS = WIDE_RADIUS
EXCERPT_SECONDS = 45.
BLOCK_SECONDS = 30
FULL_ATTEMPTS_PER_GROUP = 8   # early clips may predate the recording
REFINE_WIDTH = 4.
REFINE_RADIUS = .25
MAX_DRIFT = 5e-4              # 0.05 %; beyond this the fit is not drift
DERIVED = re.compile(r"pluraleyes|drift[_ -]?corrected", re.I)


def is_derived(path):
    return bool(DERIVED.search(path.name)) or any(DERIVED.search(p) for p in path.parts[:-1])


def pick_anchor(rows, explicit=None):
    """Longest audio-only source that is not a software-generated copy."""
    if explicit is not None:
        return next((r for r in rows if r["id"] == explicit and r["kind"] == "audio"), None)
    candidates = [r for r in rows if r["kind"] == "audio" and r["audio"] and not is_derived(r["path"])]
    return max(candidates, key=lambda r: (r["span"], r["id"]), default=None)


@dataclass
class ClipResult:
    id: str
    status: str                      # placed | not_found | too_short | no_audio
    offset_ticks: int = 0            # clip start minus recorder start
    support: tuple = ()
    ncc: float = 0.
    windows: int = 0
    residual_ms: float = 0.
    drift_ppm: float = 0.
    mode: str = ""                   # windowed | full
    reason: str = ""

    def edge(self, anchor_id):
        return AudioEdge(anchor_id, self.id, self.offset_ticks, self.support, min(1., self.ncc),
                         self.windows, "anchor-refined", True, self.residual_ms)


@dataclass
class Stats:
    recorder_seconds_decoded: float = 0.
    camera_seconds_decoded: float = 0.
    windowed_searches: int = 0
    full_searches: int = 0
    escalations: int = 0          # learned window missed, retried with the wide one
    full_fallbacks: int = 0      # windowed searches that fell back to the whole recording
    clock_jumps: int = 0


class Recorder:
    """Block cache over the recorder's decoded 8 kHz audio."""

    def __init__(self, row, fps, stats):
        self.row, self.stats = row, stats
        self.path = row["path"]
        self.trim = row["trim_seconds"]
        self.seconds = float(row["span"] / fps)
        self.blocks = {}
        self._indexes = {}

    def _decode(self, lo, hi):
        sig = media_signature(self.path.stat())
        self.stats.recorder_seconds_decoded += hi - lo
        return read_pcm(self.path, self.trim + lo, hi - lo, RATE, "f32le", sig)

    def samples(self, lo, hi):
        lo, hi = max(0., lo), min(self.seconds, hi)
        if hi <= lo:
            return np.zeros(0, np.float32), lo
        first, last = int(lo // BLOCK_SECONDS), int((hi - 1e-9) // BLOCK_SECONDS)
        missing = [b for b in range(first, last + 1) if b not in self.blocks]
        # One decoder run per contiguous range keeps seams sample-exact.
        runs = []
        for b in missing:
            if runs and runs[-1][1] == b:
                runs[-1][1] = b + 1
            else:
                runs.append([b, b + 1])
        for a, z in runs:
            start, stop = a * BLOCK_SECONDS, min(self.seconds, z * BLOCK_SECONDS)
            data = self._decode(start, stop)
            for b in range(a, z):
                s = (b - a) * BLOCK_SECONDS * RATE
                self.blocks[b] = data[s:s + BLOCK_SECONDS * RATE]
        joined = np.concatenate([self.blocks[b] for b in range(first, last + 1)])
        origin = first * BLOCK_SECONDS
        return joined[round((lo - origin) * RATE):round((hi - origin) * RATE)], lo

    def full_windows(self):
        total = round(self.seconds * RATE)
        for offset, length in recorder_windows(total, True):
            key = offset
            if key not in self._indexes:
                data, _ = self.samples(offset / RATE, (offset + length) / RATE)
                self._indexes[key] = (data, index(data))
            yield offset / RATE, *self._indexes[key]


def fit_observations(seen):
    """Robust per-clip offset from (centre, lag, score, start, width) windows.

    Fits lag = a + b*t so +-0.01 % drift does not break agreement; the
    reported offset is the fit at the centre of the supporting windows.
    """
    if len(seen) < 3:
        return None
    t = np.array([o[0] for o in seen]); lag = np.array([o[1] for o in seen])
    slopes = [(lag[j] - lag[i]) / (t[j] - t[i]) for i in range(len(t)) for j in range(i + 1, len(t))
              if t[j] - t[i] > 1.]
    slope = float(median(slopes)) if slopes else 0.
    if abs(slope) > MAX_DRIFT:
        return None
    intercept = float(median(lag - slope * t))
    residual = np.abs(lag - (intercept + slope * t))
    keep = residual <= .004
    if keep.sum() < 3 or keep.sum() < .5 * len(seen):
        return None
    kept = [o for o, k in zip(seen, keep) if k]
    centre = float(np.mean([o[0] for o in kept]))
    return dict(offset=intercept + slope * centre, drift=slope, residual_ms=float(residual[keep].max() * 1000),
                ncc=float(median(o[2] for o in kept)),
                support=tuple((round(o[3] * TICKS_PER_SECOND), round((o[3] + o[4]) * TICKS_PER_SECOND))
                              for o in sorted(kept, key=lambda o: o[3])))


def _excerpts(seconds):
    best = min(EXCERPT_SECONDS, seconds)
    if seconds >= 3 * best:
        return [0., (seconds - best) / 2, seconds - best], best
    return [0., max(0., seconds - best)] if seconds > best + 1 else [0.], best


class AnchorLocator:
    def __init__(self, anchor, fps, *, anchor_capture=None, stats=None):
        self.fps = fps
        self.stats = stats or Stats()
        self.recorder = Recorder(anchor, fps, self.stats)
        self.anchor = anchor
        self.anchor_capture = anchor_capture
        self.deltas = {}           # (camera, epoch) -> capture - recorder_position samples
        self.epoch = {}            # camera -> current clock segment (card)
        self.full_attempts = {}

    def group(self, clip):
        return clip["camera"], self.epoch.get(clip["camera"], 0)

    def radius(self, clip):
        """+-30 s only once >= 3 independent samples of this card agree within 1 s."""
        samples = self.deltas.get(self.group(clip), [])
        near = [d for d in samples if abs(d - median(samples)) <= 1.]
        return KNOWN_RADIUS if len(near) >= 3 else WIDE_RADIUS

    # -- prediction -----------------------------------------------------
    def predict(self, clip):
        capture = clip.get("capture")
        if capture is None:
            return None
        own = self.deltas.get(self.group(clip))
        if own:
            return capture - median(own)
        if self.anchor_capture is not None:
            return capture - self.anchor_capture
        pooled = [d for ds in self.deltas.values() for d in ds]
        return capture - median(pooled) if pooled else None

    # -- coarse -----------------------------------------------------------
    def _camera_excerpt(self, clip, start, length):
        sig = media_signature(clip["path"].stat())
        self.stats.camera_seconds_decoded += length
        return read_pcm(clip["path"], clip["trim_seconds"] + start, length, RATE, "f32le", sig)

    def _coarse(self, clip, seconds, prediction, radius=WIDE_RADIUS):
        starts, length = _excerpts(seconds)
        for st in starts:
            try:
                cam = self._camera_excerpt(clip, st, length)
            except Unavailable:
                continue
            if prediction is not None:
                lo, hi = prediction + st - radius, prediction + st + length + radius
                if hi <= 0 or lo >= self.recorder.seconds:
                    return None, "windowed", "prediction_outside_recording"
                data, origin = self.recorder.samples(lo, hi)
                prepared = index(data) if len(data) else None
                found = match_excerpt(data, prepared, cam, 0) if prepared else None
                if found:
                    return origin - int(found["relativeStartTicks"]) / TICKS_PER_SECOND - st, "windowed", ""
                continue
            hits = []
            for origin, data, prepared in self.recorder.full_windows():
                found = match_excerpt(data, prepared, cam, 0) if prepared else None
                if found:
                    hits.append(origin - int(found["relativeStartTicks"]) / TICKS_PER_SECOND - st)
            distinct = sorted(hits)
            clusters = [h for i, h in enumerate(distinct) if i == 0 or h - distinct[i - 1] > 1.]
            if len(clusters) == 1:
                return median(hits), "full", ""
            if len(clusters) > 1:
                return None, "full", "ambiguous_repeat"
        return None, "windowed" if prediction is not None else "full", "no_coarse_match"

    # -- local refinement ---------------------------------------------------
    def _refine(self, clip, seconds, offset):
        width = min(REFINE_WIDTH, seconds / 4)
        if width < 1.:
            return None
        count = min(24, max(5, 1 + ceil((seconds - width) / 20)))
        sig = media_signature(clip["path"].stat())

        def observe(i):
            start = (seconds - width) * i / (count - 1)
            ref_start = start + offset - REFINE_RADIUS
            if ref_start < 0 or ref_start + width + 2 * REFINE_RADIUS > self.recorder.seconds:
                return None
            ref, _ = self.recorder.samples(ref_start, ref_start + width + 2 * REFINE_RADIUS)
            try:
                cam = read_pcm(clip["path"], clip["trim_seconds"] + start, width, RATE, "f32le", sig)
            except Unavailable:
                return None
            result = match_window(ref, cam, ref_start, start, RATE)
            if result is None:
                return None
            lag, score, other = result
            if score >= .055 and score >= 1.03 * other and abs(lag - offset) <= REFINE_RADIUS - .0125:
                return start + width / 2, lag, score, start, width
            return None

        # Warm the recorder cache serially (it is not thread safe), then read
        # the clip windows in parallel.
        lo = max(0., offset - REFINE_RADIUS)
        self.recorder.samples(lo, min(self.recorder.seconds, offset + seconds + REFINE_RADIUS))
        self.stats.camera_seconds_decoded += width * count
        with ThreadPoolExecutor(max_workers=4) as pool:
            seen = [o for o in pool.map(observe, range(count)) if o]
        return fit_observations(seen)

    # -- public ---------------------------------------------------------------
    def _coarse_short(self, clip, seconds, prediction, radius):
        """Whole short clip against the recorder inside the predicted window only."""
        try:
            cam = self._camera_excerpt(clip, 0, seconds)
        except Unavailable:
            return None, "windowed", "decode_failed"
        lo, hi = prediction - radius, prediction + seconds + radius
        if hi <= 0 or lo >= self.recorder.seconds:
            return None, "windowed", "prediction_outside_recording"
        data, origin = self.recorder.samples(lo, hi)
        down = lambda x: signal.resample_poly(bandpass(x, RATE), 1, 4).astype(np.float32)
        scores = valid_ncc(down(data), down(cam))
        if not len(scores):
            return None, "windowed", "no_coarse_match"
        k = int(scores.argmax())
        peak = float(scores[k])
        guard = round(.5 * RATE / 4)
        rival = max(scores[:max(0, k - guard)].max(initial=0), scores[k + guard + 1:].max(initial=0))
        if peak >= .12 and peak >= 1.35 * rival:         # unique inside the window, else a repeat
            return origin + k / (RATE / 4), "windowed", ""
        return None, "windowed", "no_coarse_match"

    def _search(self, clip, seconds, prediction, radius):
        if seconds < MIN_CLIP_SECONDS:
            coarse, mode, reason = self._coarse_short(clip, seconds, prediction, radius)
        else:
            coarse, mode, reason = self._coarse(clip, seconds, prediction, radius)
        if coarse is None:
            return None, mode, reason
        refined = self._refine(clip, seconds, coarse)
        return (refined, mode, "") if refined else (None, mode, "refinement_rejected")

    def locate(self, clip):
        seconds = float(clip["span"] / self.fps)
        if not clip["info"].get("audio"):
            return ClipResult(clip["id"], "no_audio", reason="no_camera_audio")
        if seconds < MIN_SHORT_SECONDS:
            return ClipResult(clip["id"], "too_short", reason="shorter_than_4s")
        key = self.group(clip)
        prediction = self.predict(clip)
        if prediction is not None and (prediction + seconds < -WIDE_RADIUS
                                       or prediction > self.recorder.seconds + WIDE_RADIUS):
            # Shot well before or after the recording: nothing to decode.
            return ClipResult(clip["id"], "not_found", mode="windowed", reason="outside_anchor_range")
        try:
            refined = mode = None
            reason = ""
            if prediction is not None:
                radius = self.radius(clip)
                self.stats.windowed_searches += 1
                refined, mode, reason = self._search(clip, seconds, prediction, radius)
                if refined is None and radius < WIDE_RADIUS and reason != "prediction_outside_recording":
                    # The learned clock missed (new card / clock jump?): widen once.
                    self.stats.escalations += 1
                    refined, mode, reason = self._search(clip, seconds, prediction, WIDE_RADIUS)
            if refined is None and seconds < MIN_CLIP_SECONDS:
                # A short take is never searched across the whole recording.
                return ClipResult(clip["id"], "not_found", mode=mode or "", reason=reason or "short_needs_clock")
            if refined is None:
                if self.full_attempts.get(key[0], 0) >= FULL_ATTEMPTS_PER_GROUP:
                    return ClipResult(clip["id"], "not_found", mode=mode or "", reason=reason or
                                      "no_clock_and_full_search_budget_spent")
                self.full_attempts[key[0]] = self.full_attempts.get(key[0], 0) + 1
                self.stats.full_searches += 1
                if prediction is not None:
                    self.stats.full_fallbacks += 1
                refined, mode, reason = self._search(clip, seconds, None, WIDE_RADIUS)
        except (Unavailable, OSError):
            return ClipResult(clip["id"], "not_found", reason="decode_failed")
        if refined is None:
            return ClipResult(clip["id"], "not_found", mode=mode or "", reason=reason)
        if clip.get("capture") is not None:
            delta = clip["capture"] - refined["offset"]
            own = self.deltas.get(key)
            if own and abs(delta - median(own)) > KNOWN_RADIUS:
                # Clock segment changed (card swap): learn it as a new group.
                self.epoch[clip["camera"]] = max(e for c, e in self.deltas if c == clip["camera"]) + 1
                key = self.group(clip)
                self.stats.clock_jumps += 1
            self.deltas.setdefault(key, []).append(delta)
        return ClipResult(clip["id"], "placed",
                          offset_ticks=round(refined["offset"] * RATE) * TICKS_PER_SAMPLE,
                          support=refined["support"], ncc=refined["ncc"], windows=len(refined["support"]),
                          residual_ms=refined["residual_ms"], drift_ppm=refined["drift"] * 1e6, mode=mode)


def locate_all(anchor, clips, fps, *, anchor_capture=None, progress=None, stats=None):
    """Locate every clip in capture order so clock predictions accumulate."""
    locator = AnchorLocator(anchor, fps, anchor_capture=anchor_capture, stats=stats)
    ordered = sorted(clips, key=lambda r: (r.get("capture") is None, r.get("capture") or 0, r["id"]))
    results = {}
    if progress:
        progress(0, len(ordered), anchor["path"].name)
    for done, clip in enumerate(ordered, 1):
        if progress and done > 1:
            progress(done - 1, len(ordered), clip["path"].name)
        results[clip["id"]] = locator.locate(clip)
        if progress:
            progress(done, len(ordered), clip["path"].name)
    return results, locator.stats


CAMERA_PAIR_SECONDS = 40.
MAX_PAIRS_PER_CLIP = 6


def camera_edges(clips, results, fps, *, progress=None, base=0, total=None):
    """Direct camera-to-camera edges for pairs the recorder says overlap.

    The recorder only nominates the pair and the expected lag; the offset is
    measured again from the two cameras' own audio, so it is independent
    evidence for triangle corroboration. progress(done, total, name) counts
    from `base` (done so far in the surrounding stage).
    """
    from .manual_sync import Audio, BANDPASS, estimate_with_evidence
    from scipy import signal
    placed = [c for c in clips if results[c["id"]].status == "placed"]
    start = {c["id"]: results[c["id"]].offset_ticks / TICKS_PER_SECOND for c in placed}
    length = {c["id"]: float(c["span"] / fps) for c in placed}
    pairs = []
    for i, a in enumerate(sorted(placed, key=lambda c: start[c["id"]])):
        count = 0
        for b in sorted(placed, key=lambda c: start[c["id"]]):
            if start[b["id"]] <= start[a["id"]] and (start[b["id"]], b["id"]) <= (start[a["id"]], a["id"]):
                continue
            if b["camera"] == a["camera"]:
                continue
            lo = max(start[a["id"]], start[b["id"]])
            hi = min(start[a["id"]] + length[a["id"]], start[b["id"]] + length[b["id"]])
            if hi - lo >= 5. and count < MAX_PAIRS_PER_CLIP:
                pairs.append((a, b, lo, hi)); count += 1
    edges = []
    total = base + len(pairs) if total is None else total
    for n, (a, b, lo, hi) in enumerate(pairs, 1):
        if progress:
            progress(min(total, base + n - 1), total, b["path"].name)
        width = min(CAMERA_PAIR_SECONDS, hi - lo)
        mid = (lo + hi) / 2 - width / 2          # overlap window, anchor time
        expected = start[b["id"]] - start[a["id"]]
        ta0 = max(0., mid - start[a["id"]] - 1.)  # clip-a time of the first sample
        tb0 = mid - start[b["id"]]
        try:
            pa = read_pcm(a["path"], a["trim_seconds"] + ta0, width + 2., RATE, "f32le",
                          media_signature(a["path"].stat()))
            pb = read_pcm(b["path"], b["trim_seconds"] + tb0, width, RATE, "f32le",
                          media_signature(b["path"].stat()))
            filt = lambda x: signal.sosfilt(BANDPASS, x).astype(np.float32)
            support = []
            (lag, score, _, windows), details = estimate_with_evidence(
                Audio(a["id"], 0, filt(pa)), Audio(b["id"], 0, filt(pb)), support)
        except (Unavailable, OSError, ValueError):
            continue
        if details or not support:
            continue
        measured = ta0 + lag / RATE - tb0
        if abs(measured - expected) > 1.:
            continue
        shift = round(tb0 * TICKS_PER_SECOND)
        ranges = tuple((int(lo_) + shift, int(hi_) + shift) for lo_, hi_ in support)
        edges.append(AudioEdge(a["id"], b["id"], round(measured * RATE) * TICKS_PER_SAMPLE,
                               ranges, min(1., float(score)), int(windows), "anchor-pair", True))
        if progress:
            progress(min(total, base + n), total, b["path"].name)
    return edges, len(pairs)
