"""One-pass audio evidence for multicam placement.

1. Every source is decoded once to 8 kHz mono (kept in a per-file cache).
2. All clip pairs vote for one clock offset per pair of clock units. A wrong peak votes
   for a random offset; the right one is shared by dozens of pairs.
3. Only clips that overlap on those clocks are compared, within SEARCH seconds.
4. The same comparison at deliberately wrong clocks (decoys) measures how high a
   coincidence scores in this very project, and sets the acceptance threshold.

Nothing here places a clip: the result is AudioEdge evidence for graph_solve.
Capture times only nominate; every accepted offset is measured on sound.
"""
from collections import defaultdict, OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import chain, combinations
import hashlib
import os
import re
from pathlib import Path
import sys
import tempfile
from threading import Event
import time

import numpy as np
from scipy import fft, signal

from . import direct_pcm, live
from .graph_solve import AudioEdge, Pair, TICKS_PER_SECOND
from .manual_sync import Unavailable, media_signature, read_pcm, read_channel, partitioned_channel_match
from .runtime import cache_dir as platform_cache_dir

RATE = 8000
VOTE_RATE = 2000
BAND = (150., 1800.)
MIN_SECONDS = 1.5             # shortest shared sound worth comparing
CLOCK_WINDOW = 1500.          # how far apart two camera clocks may be
TRIAL_PAIRS = 80       # comparisons spent on one possible clock
FEW_PAIRS = 300        # up to this many clip pairs, clocks are proven by comparison, not voted
CLOCK_BATCH = 32
CLOCK_PAIRS = 400             # per camera pair, most informative first
CLOCK_MIN_VOTES = 3
DIRECT = 14.                  # minimum wide-peak score for direct proof
SEARCH = 2.5                  # capture stamps are whole seconds and start late
SEGMENT = 12.
MAX_SEGMENTS = 24
LEANS = (0., -3e-5, 3e-5, -6e-5, 6e-5, -1e-4, 1e-4)
AGREE = .004                  # segments within 4 ms name the same position
NOISE_FLOOR = 3.              # a peak below this says nothing
# Measured on a real 1064-clip, five-camera day: with these two limits no triangle
# of cameras (0 of 33) and no camera flash (0 of 27) contradicted the sound.
ACCEPT = 7.
UNIQUE = 1.4
DECOYS = (-61., 53.)
RECORDER_MIN_CLIP = 8.        # seconds; shorter clips are placed once the clock is known
RECORDER_PIECE = 30           # seconds of a clip looked for in the whole recording
RECORDER_PEAK = 9.
RECORDER_AGREE = 1.5          # camera stamps are whole seconds
RECORDER_ENOUGH = 6
RECORDER_WORK = 900 * 3600    # clips times recorder seconds
LONG_OVERLAP = 300.           # seconds
CACHE_BYTES = 2 * 1024 ** 3
WORKERS = max(2, min(9, (os.cpu_count() or 4) - 1))
_FIR = signal.firwin(97, .92 / 6).astype(np.float32)
_VOTE_SOS = signal.butter(4, [150, 900], "bandpass", fs=VOTE_RATE, output="sos")


@dataclass
class Evidence:
    edges: list = field(default_factory=list)
    clocks: dict = field(default_factory=dict)       # clip id -> seconds on one common clock
    report: dict = field(default_factory=dict)
    usable: bool = False
    different_sound: set = field(default_factory=set)
    alone: set = field(default_factory=set)          # clip ids no other camera was rolling with


# ---------------------------------------------------------------- decoding

def cache_dir():
    root = platform_cache_dir() if sys.platform in ("darwin", "win32") else Path.home() / ".cache/TimeSync"
    default = root / "pcm8k"
    return Path(os.environ.get("TIMESYNC_PCM8K_CACHE", default))


def _decode(path, seconds):
    """Whole first audio stream, 8 kHz mono int16."""
    before = media_signature(path.stat())
    samples = None
    if path.suffix.lower() in (".mp4", ".mov", ".m4v"):
        try:
            _, table = direct_pcm.layout(path)
            if table:
                raw = direct_pcm.read_mono(path, table)
                step = table["rate"] // RATE
                samples = (signal.resample_poly(raw, 1, step, window=_FIR) if step == 6
                           else signal.resample_poly(raw, 1, step))
        except (OSError, ValueError, KeyError, IndexError, direct_pcm.struct.error):
            samples = None                               # unusual container: let ffmpeg decide
    if samples is None:
        return read_pcm(path, 0, seconds + 1, RATE, "s16le", before)
    if media_signature(path.stat()) != before:
        raise Unavailable("source_changed_during_decode")
    return np.clip(np.rint(samples * 32767), -32768, 32767).astype(np.int16)


def load(path, seconds, folder):
    stat = path.stat()
    key = hashlib.sha256(repr((str(path), *media_signature(stat), RATE, 1)).encode()).hexdigest()
    target = folder / (key + ".npy") if folder else None
    if target is not None:
        try:
            samples = np.load(target, allow_pickle=False)
            os.utime(target)
            return samples, True
        except (OSError, ValueError, EOFError):
            pass
    samples = _decode(path, seconds)
    if target is not None:
        try:
            with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as out:
                np.save(out, samples, allow_pickle=False)
            os.replace(out.name, target)
        except OSError:
            pass                                         # a full disk must not stop the sync
    return samples, False


def prune(folder):
    try:
        files = sorted(((s.st_mtime, s.st_size, p) for p in folder.glob("*.npy") for s in (p.stat(),)), reverse=True)
        used = 0
        for _, size, path in files:
            used += size
            if used > CACHE_BYTES:
                path.unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------- signal

def _level(x, half, floor):
    """Even out loudness so one door slam cannot decide a comparison."""
    n = len(x)
    c = np.concatenate(([0.], np.cumsum(x.astype(np.float64) ** 2)))
    k = np.arange(n)
    lo, hi = np.maximum(k - half, 0), np.minimum(k + half + 1, n)
    return (x / np.sqrt((c[hi] - c[lo]) / (hi - lo) + floor)).astype(np.float32)


def vote_feature(pcm):
    x = signal.resample_poly(pcm.astype(np.float32), 1, RATE // VOTE_RATE)
    if len(x) > 40:
        x = signal.sosfiltfilt(_VOTE_SOS, x)
    y = np.clip(_level(np.asarray(x, dtype=np.float32), VOTE_RATE // 4, 100.), -3, 3)
    k = min(len(y) // 4, VOTE_RATE // 4)
    if k:
        fade = np.sin(np.linspace(0, np.pi / 2, k)) ** 2
        y[:k] *= fade
        y[-k:] *= fade[::-1]
    return y


def _wide_peaks(x, y, count=3, *, separation=.5, min_shared=2., x_fft=None, fft_size=None):
    """[(score, lag of y after x in seconds)] over every possible lag."""
    n = fft_size or fft.next_fast_len(len(x) + len(y), True)
    cross = (fft.rfft(x, n) if x_fft is None else x_fft) * np.conj(fft.rfft(y, n))
    size = np.abs(cross)
    c = fft.irfft(cross / (size + 1e-9 * float(size.max()) + 1e-12), n)
    c = np.concatenate((c[n - len(y) + 1:], c[:len(x)]))
    lag = np.arange(-len(y) + 1, len(x))
    shared = np.minimum(len(x), lag + len(y)) - np.maximum(0, lag)
    ok = shared >= round(min_shared * VOTE_RATE)
    if ok.sum() < 100:
        return []
    c, lag = c[ok] / np.sqrt(shared[ok]), lag[ok]
    c /= np.median(np.abs(c[::7])) / .6745 + 1e-12
    out = []
    radius = round(separation * VOTE_RATE)
    for _ in range(count):
        k = int(np.argmax(c))
        if c[k] == -np.inf:
            break
        out.append((float(c[k]), lag[k] / VOTE_RATE))
        c[max(0, k - radius):k + radius + 1] = -np.inf
    return out


def _piece_places(x, y):
    """Nominate starts of y by voting with short pieces of its feature."""
    size = 40 * VOTE_RATE
    if len(x) < size // 2:
        return []
    count = min(5, (len(y) + size - 1) // size)
    starts = np.linspace(0, len(y) - size, count, dtype=int)
    x_fft = fft.rfft(x, fft.next_fast_len(len(x) + size, True))
    groups = []
    peaks = [(score, lag - start / VOTE_RATE, start) for start in starts
             for score, lag in _wide_peaks(x, y[start:start + size], separation=SEARCH,
                                           min_shared=20., x_fft=x_fft) if score >= DIRECT]
    for score, lag, start in sorted(peaks, reverse=True):
        for _, center, pieces in groups:
            if abs(lag - center) <= SEARCH:
                pieces.add(start)
                break
        else:
            groups.append((score, lag, {start}))
    groups.sort(key=lambda g: (len(g[2]), g[0]), reverse=True)
    return [lag for _, lag, _ in groups[:3]]


def _segments(lo, hi):
    n = max(1, int(round((hi - lo) / SEGMENT)))
    edges = np.linspace(lo, hi, n + 1)
    pick = np.arange(n) if n <= MAX_SEGMENTS else np.linspace(0, n - 1, MAX_SEGMENTS).astype(int)
    return [(edges[k], edges[k + 1]) for k in pick]


@dataclass(frozen=True)
class Measured:
    score: float          # summed evidence of the agreeing segments
    runner_up: float      # the same for the best other position
    offset: float         # seconds, y after x
    agree: int
    segments: int
    spread: float         # largest distance of an agreeing segment, seconds
    spans: tuple          # (start, stop) in y of the agreeing segments

    @property
    def unique(self):
        return self.score >= UNIQUE * self.runner_up


def compare(x, y, expected):
    """Measure where y starts after x, near `expected` seconds, or None.

    The shared sound is cut into segments. Each names its best positions with a
    score in units of its own noise; the position most segments agree on wins,
    and it must clearly beat the second best. An echo or a repeated beat can win
    one segment, but then two positions compete and `unique` is false.
    """
    lx, ly = len(x) / RATE, len(y) / RATE
    lo, hi = max(0., expected), min(lx, expected + ly)
    if hi - lo < MIN_SECONDS:
        return None
    pad = SEARCH + .5
    width = int(2 * pad * RATE)
    k = np.arange(width)
    peaks, spans = [], []                    # (offset, segment, evidence)
    for a, b in _segments(lo, hi):
        start = int((a - pad) * RATE)
        size = int((b - a) * RATE)
        near = x[max(0, start):max(0, start + width + size)].astype(np.float32)
        near = np.pad(near, (max(0, -start), 0))
        first = max(0, int((a - expected) * RATE))
        query = y[first:first + size].astype(np.float32)
        if len(query) < RATE // 2 or not near.any() or not query.any():
            continue
        n = fft.next_fast_len(len(near) + len(query), True)
        f0, f1 = (int(v * n / RATE) for v in BAND)
        cross = fft.rfft(_level(near, RATE // 8, 25.), n)[f0:f1] * np.conj(fft.rfft(_level(query, RATE // 8, 25.), n)[f0:f1])
        white = np.zeros(n // 2 + 1, dtype=np.complex64)
        white[f0:f1] = cross / (np.abs(cross) + 1e-3)
        c = fft.irfft(white, n)[:width]
        c = np.pad(c, (0, width - len(c)))
        # Near the ends of a take the query hangs over silence that was never
        # recorded. Judge each lag by the sound it really shares, and the noise
        # only by lags with at least half of it.
        shared = (np.minimum(k + len(query), len(x) - start) - np.maximum(k, -start)) / len(query)
        real = shared >= .5
        if real.sum() < RATE // 2:
            continue
        c = np.where(real, c / np.sqrt(np.clip(shared, .5, 1.)), 0.)
        noise = float(np.median(np.abs(c[real]))) / .6745
        if noise <= 0:
            continue
        c /= noise
        index = len(spans)
        spans.append((first / RATE, (first + len(query)) / RATE))
        for _ in range(8):
            top = int(np.argmax(c))
            at = (top + start - first) / RATE
            if c[top] <= NOISE_FLOOR:
                break
            if abs(at - expected) <= SEARCH:
                peaks.append((at, index, float(c[top]) - NOISE_FLOOR))
            c[max(0, top - 16):top + 16] = 0
    if not peaks:
        return None
    where = np.array([p[0] for p in peaks])
    segment = np.array([p[1] for p in peaks])
    value = np.array([p[2] for p in peaks])
    middle = np.array([(a + b) / 2 for a, b in spans])
    middle -= (middle[0] + middle[-1]) / 2
    best = None
    # Two devices may run up to 0.01 % apart, which moves the ends of a long take.
    for lean in LEANS if hi - lo > 40 else (0.,):
        at = where - lean * middle[segment]
        order = np.argsort(at, kind="stable")
        at, seg, val = at[order], segment[order], value[order]
        stop = np.searchsorted(at, at + AGREE, "right")
        totals = np.zeros(len(at))
        for i, j in enumerate(stop):
            voices = {}
            for q in range(i, j):
                voices[seg[q]] = max(voices.get(seg[q], 0.), val[q])
            totals[i] = sum(voices.values())
        top = int(np.argmax(totals))
        if best is None or totals[top] > 1.05 * best[0]:
            chosen = slice(top, stop[top])
            offset = float(np.average(at[chosen], weights=val[chosen]))
            runner = float(totals[np.abs(at - offset) > .012].max(initial=0.))
            best = float(totals[top]), runner, offset, set(seg[chosen].tolist()), float(np.abs(at[chosen] - offset).max())
    score, runner, offset, voices, spread = best
    return Measured(score, runner, offset, len(voices), len(spans), spread, tuple(spans[i] for i in sorted(voices)))


# ---------------------------------------------------------------- clocks

def _unit(clip):
    return clip.get("unit", clip["camera"])


def _assign_clock_units(clips):
    prefixes = defaultdict(set)
    for clip in clips:
        if clip["kind"] == "video":
            stem = re.sub(r"^(?:[0-9]{4}[-_]?[0-9]{2}[-_]?[0-9]{2}|[0-9]{6})[ _.-]*",
                          "", clip["path"].stem)
            prefix = re.match(r"[A-Za-z]+", stem)
            clip["prefix"] = prefix[0].casefold() if prefix else ""
            prefixes[clip["camera"]].add(clip["prefix"])
    for clip in clips:
        camera = clip["camera"]
        if clip["kind"] == "audio":
            clip["unit"] = clip["file"]
        elif len(prefixes[camera]) > 1:
            clip["unit"] = camera + "#" + clip["prefix"]


def _cross_camera(a, b):
    return a["camera"] != b["camera"] and a["source"] != b["source"] and not a["kind"] == b["kind"] == "audio"


def learn_clocks(clips, features, note):
    """One offset per pair of clock units by pooled voting -> connected clock groups."""
    units = sorted({_unit(c) for c in clips})
    by_unit = defaultdict(list)
    for c in clips:
        if c["time"] is not None and c["seconds"] >= 4:
            by_unit[_unit(c)].append(c)
    ballots, details = {}, []
    jobs = [(a, b) for i, a in enumerate(units) for b in units[i + 1:]]
    step = .25
    grid = np.arange(-CLOCK_WINDOW - 60, CLOCK_WINDOW + 60, step)

    def vote(pair):
        a, b = pair
        return [(z, b["time"] - a["time"] - lag, a, b) for z, lag in _wide_peaks(features[a["key"]], features[b["key"]])]

    # Richest pairs first; two cameras already tied to each other need no direct vote.
    jobs.sort(key=lambda j: -min(sum(c["seconds"] for c in by_unit[j[0]]), sum(c["seconds"] for c in by_unit[j[1]])))
    group = {c: {c: 0.} for c in units}
    with ThreadPoolExecutor(WORKERS) as pool:
        for number, (ca, cb) in enumerate(jobs):
            note(number, len(jobs))
            if group[ca] is group[cb]:
                continue
            pairs = [(a, b) for a in by_unit[ca] for b in by_unit[cb]
                     if b["time"] - a["time"] < a["seconds"] + CLOCK_WINDOW
                     and a["time"] - b["time"] < b["seconds"] + CLOCK_WINDOW and _cross_camera(a, b)]
            # Shared sound per unit of transform work: long against long, but not
            # an eight second take against a forty minute one first.
            pairs.sort(key=lambda p: -min(p[0]["seconds"], p[1]["seconds"], 90.)
                       / (p[0]["seconds"] + p[1]["seconds"]) ** .5)
            votes, choice = [], None
            for start in range(0, min(len(pairs), CLOCK_PAIRS), CLOCK_BATCH):
                for result in pool.map(vote, pairs[start:start + CLOCK_BATCH]):
                    votes.extend(v for v in result if v[0] > 6 and abs(v[1]) < CLOCK_WINDOW + 50)
                if not votes:
                    continue
                delta = np.array([v[1] for v in votes])
                weight = np.minimum(np.array([v[0] for v in votes]) - 6, 12)
                hist = np.bincount(((delta - grid[0]) / step).astype(int), weight, len(grid))
                hist = np.convolve(hist, np.ones(8), "same")
                top = int(np.argmax(hist))
                rest = hist.copy()
                rest[max(0, top - 12):top + 12] = 0
                near = np.abs(delta - grid[top]) < 1.5
                supporters = {(v[2]["id"], v[3]["id"]) for v, ok in zip(votes, near) if ok}
                peak = max(v[0] for v, ok in zip(votes, near) if ok) if near.any() else 0.
                choice = dict(a=ca, b=cb, seconds=float(np.median(delta[near])) if near.any() else 0.,
                              score=float(hist[top]), runnerUp=float(rest.max()), votes=len(supporters), peak=peak)
                if choice["votes"] >= 6 and choice["score"] > 4 * choice["runnerUp"]:
                    break
            if choice:
                details.append(choice)
                ballots[ca, cb] = [(v[1], min(v[0] - 6, 12.), v[2]["id"], v[3]["id"], v[0]) for v in votes]
                group = _join_clocks(units, ballots)
    return group, ballots, details


def _pool(ballots, camera, group):
    """Votes for `camera`'s clock, seen from every camera already in the group."""
    out = []
    for (a, b), votes in ballots.items():
        if a in group and b == camera:
            out += [(group[a] + d, w, i, j, z) for d, w, i, j, z in votes]
        elif b in group and a == camera:
            out += [(group[b] - d, w, i, j, z) for d, w, i, j, z in votes]
    return out


def _hypotheses(votes, count, width=2.):
    """[(support, seconds, pairs, clearest peak)] best first, at least 4 s apart."""
    if not votes:
        return []
    value = np.array([v[0] for v in votes])
    order = np.argsort(value)
    value = value[order]
    total = np.concatenate(([0.], np.cumsum(np.array([v[1] for v in votes])[order])))
    stop = np.searchsorted(value, value + width, "right")
    support = total[stop] - total[:len(value)]
    out = []
    for _ in range(count):
        top = int(np.argmax(support))
        if support[top] <= 0:
            break
        chosen = [votes[k] for k in order[top:stop[top]]]
        out.append((float(support[top]), float(np.median([v[0] for v in chosen])),
                    len({(v[2], v[3]) for v in chosen}), max(v[4] for v in chosen)))
        support[(value > value[top] - 2 * width) & (value < value[stop[top] - 1] + width)] = 0
    return out


def _elect(votes):
    """(margin, seconds) of the clock most pairs agree on, or None if it is not clear."""
    best = _hypotheses(votes, 2)
    if not best:
        return None
    support, seconds, pairs, _ = best[0]
    runner = best[1][0] if len(best) > 1 else 0.
    if support <= 1.5 * runner or pairs < CLOCK_MIN_VOTES:
        return None
    return support - runner, seconds


def _join_clocks(units, ballots):
    """Grow each group from its clearest pair; every member votes on the next camera."""
    group = {c: {c: 0.} for c in units}
    alone = set(units)
    while len(alone) > 1:
        seeds = [(found[0], a, b, found[1]) for (a, b), votes in ballots.items()
                 if a in alone and b in alone and (found := _elect(votes))]
        if not seeds:
            break
        _, a, b, delta = max(seeds)
        members = {a: 0., b: delta}
        alone -= {a, b}
        while alone:
            offers = [(found[0], c, found[1]) for c in sorted(alone) if (found := _elect(_pool(ballots, c, members)))]
            if not offers:
                break
            _, camera, seconds = max(offers)
            members[camera] = seconds
            alone.discard(camera)
        for camera in members:
            group[camera] = members
    return group


def prove_clocks(clips, features, sound, note, group=None, ballots=None, *, local_only=False):
    """learn_clocks for a handful of clips, where one freak peak can outvote the truth.

    Every plausible clock of every camera pair is tried out: the clips are laid
    on it and really compared. Only a clock their sound confirms counts, and no
    limit is put on how far a camera's clock may be off. With the outcome of a
    vote (group, ballots) only the cameras it left apart are tried.
    """
    units = sorted({_unit(c) for c in clips})
    timed = [c for c in clips if c["time"] is not None]
    jobs = [(ca, cb, [(a, b) for a in timed if _unit(a) == ca for b in timed if _unit(b) == cb
                      if _cross_camera(a, b) and (not local_only or
                          -b["seconds"] - CLOCK_WINDOW < b["time"] - a["time"] < a["seconds"] + CLOCK_WINDOW)])
            for i, ca in enumerate(units) for cb in units[i + 1:]]
    proven, details = [], []
    with ThreadPoolExecutor(WORKERS) as pool:
        def trial(pairs, seconds):
            laid = [(a, b, b["time"] - a["time"] - seconds) for a, b in pairs]
            shared = lambda p: min(p[0]["seconds"], p[2] + p[1]["seconds"]) - max(0., p[2])
            laid = sorted((p for p in laid if shared(p) >= MIN_SECONDS), key=shared, reverse=True)[:TRIAL_PAIRS]
            found = [m for m in pool.map(lambda p: compare(sound(p[0]), sound(p[1]), p[2]), laid)
                     if m and m.unique and m.score >= ACCEPT]
            return sum(m.score for m in found), len(found), seconds

        for number, (ca, cb, pairs) in enumerate(jobs):
            note(number, len(jobs))
            if group and group[ca] is group[cb]:
                continue
            votes = list((ballots or {}).get((ca, cb), ()))
            for (a, b), peaks in zip(pairs, pool.map(lambda p: _wide_peaks(features[p[0]["key"]], features[p[1]["key"]], 6),
                                                    () if ballots else pairs)):
                votes += [(b["time"] - a["time"] - lag, min(z - 5, 12.), a["id"], b["id"], z) for z, lag in peaks if z > 5]
            guesses = [h[1] for h in _hypotheses(votes, 12)]
            if all(abs(g) > SEARCH for g in guesses):
                guesses.append(0.)                 # cameras set to the same time are common
            tried = sorted((trial(pairs, g) for g in guesses), reverse=True)
            score, hits, seconds = tried[0]
            runner = max((t[0] for t in tried[1:] if abs(t[2] - seconds) > 2 * SEARCH), default=0.)
            sure = score > 2 * runner and (hits >= 2 or score >= 2 * ACCEPT)
            details.append(dict(a=ca, b=cb, seconds=seconds, score=round(score, 1), runnerUp=round(runner, 1), votes=hits, proven=sure))
            if sure:
                proven.append((score - runner, ca, cb, seconds))
    group = group or {c: {c: 0.} for c in units}
    for _, a, b, seconds in sorted(proven, reverse=True):
        left, right = group[a], group[b]
        if left is right:
            continue
        shift = left[a] + seconds - right[b]
        left.update({c: v + shift for c, v in right.items()})
        for c in right:
            group[c] = left
    return group, details


def _find_recorders(timed, group, features, sound, note):
    """Lay each recorder on the cameras by sound alone, whatever its clock says.

    The matching camera clip may rank low in the search list. Keep searching
    within the work budget until independently confirmed clips agree on a clock.
    """
    recorders = defaultdict(list)
    for c in timed:
        if c["kind"] == "audio":
            recorders[_unit(c)].append(c)
    clips = sorted((c for c in timed if c["kind"] == "video" and c["seconds"] >= RECORDER_MIN_CLIP),
                   key=lambda c: (-min(c["seconds"], 90.), c["id"]))
    details, piece = [], RECORDER_PIECE * VOTE_RATE
    if not recorders or not clips:
        return details
    plan = {}
    for unit, sources in recorders.items():
        seconds = max(r["seconds"] for r in sources)
        limit = max(256, int(RECORDER_WORK / seconds))
        plan[unit] = [c for c in clips if group[_unit(c)] is not group[unit]
                      and _cross_camera(sources[0], c)][:limit]
    total, done = sum(len(plan[u]) * len(rs) for u, rs in recorders.items()), 0
    cancelled = Event()

    def report():
        try:
            note(done, total)
        except BaseException:
            cancelled.set()
            raise

    pool = ThreadPoolExecutor(min(6, WORKERS))
    try:
        for unit, sources in sorted(recorders.items()):
            queries = [c for c in plan[unit] if group[_unit(c)] is not group[unit]]
            if not queries:
                continue
            clock_groups = {id(group[_unit(c)]): group[_unit(c)] for c in queries}
            report()
            settled = False
            settled_groups = set()
            confirmed = defaultdict(list)            # camera clock group -> [(clock, score, peak, clip source)]
            for rec in sources:
                x = features[rec["key"]]
                size = fft.next_fast_len(len(x) + piece, True)
                spectrum = _await_probe(pool.submit(fft.rfft, x, size), report)

                def locate(clip):
                    if cancelled.is_set():
                        return []
                    y = features[clip["key"]]
                    start = max(0, (len(y) - piece) // 2)
                    y = y[start:start + piece]
                    out = []
                    for peak, lag in _wide_peaks(x, y, 2, separation=SEARCH, min_shared=len(y) / (2 * VOTE_RATE),
                                                 x_fft=spectrum, fft_size=size):
                        if cancelled.is_set() or peak < RECORDER_PEAK:
                            break
                        m = compare(sound(rec), sound(clip), lag - start / VOTE_RATE)
                        if m and m.unique and m.score >= ACCEPT:
                            shared = group[_unit(clip)]
                            # seconds the recorder's clock runs ahead of the group's common clock
                            out.append((id(shared), rec["time"] + m.offset - (clip["time"] - shared[_unit(clip)]),
                                        m.score, peak, clip["source"]))
                    return out

                for at in range(0, len(queries), 24):
                    batch = [c for c in queries[at:at + 24] if id(group[_unit(c)]) not in settled_groups]
                    if not batch:
                        continue
                    futures = [pool.submit(locate, c) for c in batch]
                    for future in futures:
                        for key, *found in _await_probe(future, report):
                            confirmed[key].append(found)
                        done += 1
                        report()
                    clocks = {key: _recorder_clock(confirmed[key]) for key in clock_groups}
                    settled_groups.update(key for key, clock in clocks.items()
                                          if clock and clock["proven"] and clock["votes"] >= RECORDER_ENOUGH)
                    if settled_groups and all(clock and clock["proven"] for clock in clocks.values()):
                        settled = True
                        break
                if settled:
                    break
            for key, found in sorted(confirmed.items(), key=lambda e: -sum(f[1] for f in e[1])):
                best = _recorder_clock(found)
                if not best:
                    continue
                details.append(dict(best, unit=unit))
                shared = clock_groups[key]
                if not best["proven"] or shared is group[unit]:
                    continue
                own = group[unit]
                shift = best["seconds"] - own[unit]
                shared.update({u: v + shift for u, v in own.items()})
                for u in own:
                    group[u] = shared
    finally:
        # Running native FFTs can finish in the background. Their probes check
        # cancellation before comparing audio and never commit clock changes.
        pool.shutdown(wait=not cancelled.is_set(), cancel_futures=cancelled.is_set())
    return details


def _recorder_clock(found):
    """The clock most confirmed clips agree on, against the best other clock."""
    if not found:
        return None
    def cluster(items):
        return max(([f for f in items if abs(f[0] - c[0]) <= RECORDER_AGREE] for c in items),
                   key=lambda g: sum(f[1] for f in g))
    top = cluster(found)
    seconds = float(np.median([f[0] for f in top]))
    rest = [f for f in found if abs(f[0] - seconds) > 2 * RECORDER_AGREE]
    runner = sum(f[1] for f in cluster(rest)) if rest else 0.
    score, votes = sum(f[1] for f in top), len({f[3] for f in top})
    sure = score > 2 * runner and (votes >= 3 or votes == 2 and score >= 2 * ACCEPT
                                   or any(f[1] >= 3 * ACCEPT and f[2] >= 20. for f in top))
    return dict(seconds=round(seconds, 3), score=round(score, 1), runnerUp=round(runner, 1), votes=votes, proven=sure)


def _await_probe(future, report):
    while not future.done():
        try:
            return future.result(timeout=.1)
        except TimeoutError:
            report()
    return future.result()


def _find_distant_clocks(timed, main, group, features, sound, note):
    """Search across camera bodies with bounded, independently checked clock votes."""
    by_unit = defaultdict(list)
    for clip in timed:
        if clip["kind"] == "video" and len(features[clip["key"]]) >= 8 * VOTE_RATE:
            by_unit[_unit(clip)].append(clip)
    pending = sorted(by_unit.keys() - main.keys())
    budget, used, details = 104, 0, []
    if not pending:
        return details
    max_piece = 30 * VOTE_RATE
    information = {c["id"]: float(np.mean(features[c["key"]][::32] ** 2))
                   for clips in by_unit.values() for c in clips}
    cancelled = Event()

    def report():
        try:
            note(used, budget)
        except BaseException:
            cancelled.set()
            raise

    with ThreadPoolExecutor(min(4, WORKERS)) as pool:
        for unit in pending:
            if unit in main or used >= budget:
                continue
            pairs = [(a, b) for a in by_unit[unit] for u in main for b in by_unit.get(u, ()) if _cross_camera(a, b)]
            pairs.sort(key=lambda p: -min(30., p[0]["seconds"], p[1]["seconds"])
                       * min(information[c["id"]] for c in p))
            pairs = pairs[:min(48, budget - used)]
            data = []
            for a, b in pairs:
                reverse = b["seconds"] > a["seconds"]
                ref, query = (b, a) if reverse else (a, b)
                data.append((ref, query, reverse, a, b))

            def locate(job):
                if cancelled.is_set():
                    return
                ref, query, reverse, a, b = job
                x, y = features[ref["key"]], features[query["key"]]
                size = min(max_piece, len(y))
                start = (len(y) - size) // 2
                for score, lag in _wide_peaks(x, y[start:start + size], separation=SEARCH,
                                              min_shared=size / (2 * VOTE_RATE)):
                    if score >= 8:
                        offset = (lag - start / VOTE_RATE) * (-1 if reverse else 1)
                        seconds = a["time"] - b["time"] + main[_unit(b)] + offset
                        yield (seconds, min(score - 7, 20.), a["id"], b["id"], score)

            votes, tried = [], []
            for start in range(0, len(data), 8):
                batch = data[start:start + 8]
                report()
                futures = [pool.submit(lambda job: list(locate(job)), job) for job in batch]
                for future in futures:
                    votes.extend(_await_probe(future, report))
                    used += 1
                    report()
                guesses = _hypotheses(votes, 6, .75)
                if not guesses or (start + len(batch) < len(data) and guesses[0][2] < 2):
                    continue

                def verify(guess):
                    _, seconds, _, _ = guess
                    strong = {(a, b) for at, _, a, b, peak in votes
                              if abs(at - seconds) <= .75 and peak >= DIRECT}
                    laid = [(a, b, b["time"] - main[_unit(b)] - a["time"] + seconds) for a, b in pairs]
                    shared = lambda p: min(p[0]["seconds"], p[2] + p[1]["seconds"]) - max(0., p[2])
                    laid = sorted((p for p in laid if shared(p) >= MIN_SECONDS), key=shared, reverse=True)[:12]
                    found, direct = {}, False
                    for a, b, lag in laid:
                        if cancelled.is_set():
                            break
                        pair = a["source"], b["source"]
                        if pair not in found and (m := compare(sound(a), sound(b), lag)) and m.unique and m.score >= ACCEPT:
                            found[pair] = m.score
                            direct |= (a["id"], b["id"]) in strong
                    return sum(found.values()), len(found), seconds, direct

                futures = [pool.submit(verify, guess) for guess in guesses]
                tried = sorted((_await_probe(future, report) for future in futures), reverse=True)
                score, hits, seconds, direct = tried[0]
                runner = max((t[0] for t in tried[1:] if abs(t[2] - seconds) > 2 * SEARCH), default=0.)
                if score > 2 * runner and (hits >= 2 or
                        start + len(batch) == len(data) and score >= 2 * ACCEPT and direct):
                    previous = group[unit]
                    shift = seconds - previous[unit]
                    main.update({u: value + shift for u, value in previous.items()})
                    for u in previous:
                        group[u] = main
                    break
            if tried:
                details.append(dict(unit=unit, seconds=round(seconds, 3), score=round(score, 1),
                                    runnerUp=round(runner, 1), votes=hits, proven=unit in main))
    return details


# ---------------------------------------------------------------- entry point

def collect(rows, fps, *, progress=None, folder=None):
    """Audio evidence between clips of different cameras.

    rows: id, camera, path, kind, span (frames), trim_seconds, capture (epoch
    seconds of the source file start, or None), info. Offsets are clip start to
    clip start, trims included. progress(done, total, name).
    """
    began = time.monotonic()
    fps = Fraction(fps)
    clips = []
    for r in rows:
        if not (r.get("info") or {}).get("audio"):
            continue
        path = Path(r["path"])
        trim = float(r["trim_seconds"])
        clips.append(dict(id=r["id"], camera=r["camera"], path=path, file=str(path), kind=r["kind"],
                          source=r.get("identity") or str(path),
                          trim=trim, seconds=float(r["span"] / fps),
                          time=None if r.get("capture") is None else r["capture"] + trim,
                          key=(str(path), round(trim * RATE), round(float(r["span"] / fps) * RATE))))
    _assign_clock_units(clips)
    result = Evidence()
    files = {c["file"]: c["path"] for c in clips}
    if len(files) < 2 or len({c["camera"] for c in clips}) < 2:
        return result
    if folder is None:
        folder = cache_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        folder = None
    lengths = {c["file"]: 0. for c in clips}
    for r in rows:
        if str(r["path"]) in lengths:
            lengths[str(r["path"])] = float(r["info"].get("seconds") or 0)
    total_audio = sum(lengths.values()) or 1.
    note = progress or (lambda *args: None)
    # Reading is nearly all of a first run: 800 of 1000 units, by seconds of sound.
    units = 1000
    show = live.active()
    if show:
        names = sorted({c["camera"] for c in clips}, key=str)
        first = {n: min((c["time"] for c in clips if c["camera"] == n and c["time"] is not None), default=0.) for n in names}
        zero = min((v for v in first.values() if v), default=0.)
        index = {c["id"]: n for n, c in enumerate(clips)}
        live.send("clips", cameras=[Path(str(n)).name for n in names],
                  clips=[[names.index(c["camera"]), None if c["time"] is None else round(c["time"] - zero, 2),
                          round(c["seconds"], 2), c["path"].name, int(c["kind"] == "audio")] for c in clips])
        owners = defaultdict(list)
        for c in clips:
            owners[c["file"]].append(c)
    pcm, hits, failed, done = {}, 0, {}, 0.
    note(0, units, "")

    def sound(c):
        a = c["key"][1]
        return pcm[c["file"]][a:a + c["key"][2]]

    def fetch(name):
        try:
            return name, load(files[name], lengths[name], folder), None
        except (OSError, Unavailable) as exc:
            return name, None, str(exc) or type(exc).__name__

    # Files in directory order keep a spinning disk from seeking back and forth.
    with ThreadPoolExecutor(min(8, WORKERS)) as pool:
        for name, value, error in pool.map(fetch, sorted(files)):
            done += lengths[name]
            if error is None and len(value[0]) >= RATE * MIN_SECONDS:
                pcm[name] = value[0]
                hits += value[1]
                if show:
                    for c in owners[name]:
                        live.send("wave", i=index[c["id"]], w=live.envelope(sound(c), 96))
            else:
                failed[name] = error or "insufficient_audio"
            note(round(800 * done / total_audio), units, Path(name).name)
    decoded = time.monotonic()
    if folder is not None and hits < len(pcm):
        prune(folder)

    clips = [c for c in clips if c["file"] in pcm and len(sound(c)) >= RATE * MIN_SECONDS]
    timed = [c for c in clips if c["time"] is not None]
    with ThreadPoolExecutor(WORKERS) as pool:
        unique = list({c["key"]: c for c in clips}.values())
        features = dict(zip((c["key"] for c in unique), pool.map(lambda c: vote_feature(sound(c)), unique)))
    clock_progress = 800

    def tick(n, total):
        nonlocal clock_progress
        clock_progress = max(clock_progress, 800 + round(90 * n / max(total, 1)))
        note(clock_progress, units, "核对各机位时钟")

    crossings = sum(a["camera"] != b["camera"] for i, a in enumerate(timed) for b in timed[i + 1:]) \
        if len(timed) < 200 else FEW_PAIRS + 1
    if crossings <= FEW_PAIRS:
        ballots = {}
        group, details = prove_clocks(clips, features, sound, tick, local_only=True)
    else:
        group, ballots, details = learn_clocks([c for c in clips if c["kind"] == "video"], features, tick)
        for c in clips:
            group.setdefault(_unit(c), {_unit(c): 0.})
    # A camera with a handful of clips may not carry the vote. Try its likeliest
    # clocks for real and keep one only if the sound clearly prefers it.
    main = max(group.values(), key=lambda g: sum(_unit(c) in g for c in timed), default={})
    if len(main) > 1:
        for camera in [c for c in group if len(group[c]) == 1]:
            own = [c for c in timed if _unit(c) == camera]
            trials = []
            for _, seconds, _, _ in _hypotheses(_pool(ballots, camera, main), 6):
                pairs = [(a, b, b["time"] - main[_unit(b)] - a["time"] + seconds) for a in own for b in timed
                         if _unit(b) in main and _cross_camera(a, b)]
                pairs = [p for p in pairs if min(p[0]["seconds"], p[2] + p[1]["seconds"]) - max(0., p[2]) >= MIN_SECONDS]
                with ThreadPoolExecutor(WORKERS) as pool:
                    found = [m for m in pool.map(lambda p: compare(sound(p[0]), sound(p[1]), p[2]), pairs[:400])
                             if m and m.score >= ACCEPT and m.unique]
                trials.append((sum(m.score for m in found), len(found), seconds))
            trials.sort(reverse=True)
            if trials and (trials[0][1] >= 2 or trials[0][0] >= 2 * ACCEPT) \
                    and (len(trials) == 1 or trials[0][0] > 2 * trials[1][0]):
                main[camera] = trials[0][2]
                group[camera] = main
    if ballots and len({id(g) for g in group.values()}) > 1:
        group, tried = prove_clocks([c for c in clips if c["kind"] == "video"], features, sound, tick, group, ballots)
        details += tried
        main = max(group.values(), key=lambda g: sum(_unit(c) in g for c in timed), default={})
    distant_started = time.monotonic()
    distant = _find_recorders(timed, group, features, sound,
                              lambda n, total: note(890 + round(15 * n / total), units, "按声音找录音位置"))
    main = max(group.values(), key=lambda g: sum(_unit(c) in g for c in timed), default={})
    distant += _find_distant_clocks(timed, main, group, features, sound,
                                   lambda n, total: note(905 + round(15 * n / total), units, "按声音核对机身时钟"))
    clocked = time.monotonic()
    common = {}
    for c in timed:
        common[c["id"]] = c["time"] - group[_unit(c)][_unit(c)]
    if show:
        live.send("clocks", at=[None if c["time"] is None else round(common[c["id"]], 3) for c in clips])
    if len(main) > 1:
        result.clocks = {c["id"]: common[c["id"]] for c in timed if _unit(c) in main}

    def candidates(shift):
        out = []
        order = sorted(timed, key=lambda c: common[c["id"]])
        starts = np.array([common[c["id"]] for c in order])
        for i, a in enumerate(order):
            at = common[a["id"]]
            # Everything that starts before `a` ends (and after a, or the pair was seen).
            stop = int(np.searchsorted(starts, at + a["seconds"] + abs(shift) + 1, "right"))
            for b in order[i + 1:stop]:
                if a["camera"] == b["camera"] or a["source"] == b["source"] or a["kind"] == b["kind"] == "audio" \
                        or group[_unit(a)] is not group[_unit(b)] or len(group[_unit(a)]) < 2:
                    continue
                offset = common[b["id"]] - at + shift
                if min(a["seconds"], offset + b["seconds"]) - max(0., offset) >= MIN_SECONDS:
                    out.append((a, b, offset))
        return out

    real, decoys = candidates(0.), [p for s in DECOYS for p in candidates(s)[::2]]
    jobs = [*real, *decoys]
    if len(main) > 1:
        met = {c["id"] for a, b, _ in real for c in (a, b)}
        result.alone = {c["id"] for c in timed if _unit(c) in main and c["id"] not in met}
    loose = [c for c in clips if c["time"] is None]
    most = 30 if loose else 80                 # leave room on the bar for the wide search below
    measured, shown = [], 0.
    with ThreadPoolExecutor(WORKERS) as pool:
        for n, value in enumerate(pool.map(lambda p: compare(sound(p[0]), sound(p[1]), p[2]), jobs), 1):
            measured.append(value)
            if show and n <= len(real) and value and value.unique and value.score >= ACCEPT:
                a, b, guess = real[n - 1]
                extra = {}
                if time.monotonic() - shown > .25:
                    # Six seconds both cameras heard, each cut at its own measured place.
                    lo, hi = value.spans[len(value.spans) // 2]
                    at = max(lo, (lo + hi) / 2 - 3)
                    pieces = [sound(c)[max(0, round(s * RATE)):round((s + 6) * RATE)]
                              for c, s in ((a, at + value.offset), (b, at))]
                    if min(map(len, pieces)) >= 4 * RATE:
                        size = min(map(len, pieces))
                        extra = dict(wa=live.envelope(pieces[0][:size], 150), wb=live.envelope(pieces[1][:size], 150))
                        shown = time.monotonic()
                live.send("lock", a=index[a["id"]], b=index[b["id"]], moved=round(value.offset - guess, 4), **extra)
            if n % 20 == 0 or n == len(jobs):
                note(920 + round(most * n / len(jobs)), units, jobs[n - 1][1]["path"].name)
    chance = sorted((m.score for m in measured[len(real):] if m and m.unique), reverse=True)
    # The decoys amount to one complete run; tolerate one coincidence in it.
    accept = max(ACCEPT, chance[1] + .01 if len(chance) > 1 else 0.)

    def edge(a, b, m, trusted):
        # Two free-running clocks part by whole frames over a long overlap, so one
        # number cannot hold everywhere: short local measurements outrank it.
        long = m.spans[-1][1] - m.spans[0][0] > LONG_OVERLAP
        return AudioEdge(a["id"], b["id"], round(m.offset * TICKS_PER_SECOND),
                         tuple((round(lo * TICKS_PER_SECOND), round(hi * TICKS_PER_SECOND)) for lo, hi in m.spans),
                         min(1., m.score / 60) * (.01 if long else 1.), m.agree, "onepass", trusted, round(m.spread * 1000, 3))

    for (a, b, _), m in zip(real, measured):
        # Not unique: usable only if a third camera independently agrees.
        if m and m.score >= accept:
            result.edges.append(edge(a, b, m, m.unique))
    clock_heard = {i for e in result.edges if e.repeat_checked for i in (e.a, e.b)}
    vouched = {_unit(c) for c in timed if c["id"] in clock_heard}
    uncertain = {c["id"] for (a, b, _), m in zip(real, measured)
                 if m and m.score >= ACCEPT for c in (a, b)}
    for (a, b, _), m in zip(real, measured):
        if (a["kind"] == b["kind"] == "video" and _unit(a) in vouched and _unit(b) in vouched
                and _unit(a) in main and _unit(b) in main and (not m or m.score < ACCEPT)):
            result.different_sound.update((a["id"], b["id"]))
    result.different_sound -= uncertain

    # Sources without a usable time: let the segmented comparison decide between wide peaks.
    wide = []
    if loose:
        wide = [(a, b) for a in loose for b in clips if a["camera"] != b["camera"] and a["source"] != b["source"]
                and not a["kind"] == b["kind"] == "audio" and (b["time"] is not None or a["id"] < b["id"])][:20000]
        def search(pair):
            a, b = pair
            x, y = features[a["key"]], features[b["key"]]
            left, right = sound(a), sound(b)

            def measure(places):
                measured = sorted((m for lag in places if (m := compare(left, right, lag))),
                                  key=lambda m: m.score, reverse=True)
                if measured:
                    best = measured[0]
                    if best.unique and best.score >= accept and (len(measured) == 1 or best.score >= 2 * measured[1].score):
                        return best

            peaks = _wide_peaks(x, y, separation=SEARCH)
            if peaks and peaks[0][0] >= DIRECT:
                best = measure(lag for _, lag in peaks)
                if best:
                    return best
            reverse = b["kind"] == "audio" or (a["kind"] != "audio" and len(x) < len(y))
            reference, clip = (y, x) if reverse else (x, y)
            if len(clip) > 60 * VOTE_RATE:
                places = _piece_places(reference, clip)
                return measure(-lag for lag in places) if reverse else measure(places)
        with ThreadPoolExecutor(WORKERS) as pool:
            for n, ((a, b), m) in enumerate(zip(wide, pool.map(search, wide)), 1):
                if n % 10 == 0:
                    note(950 + round(50 * n / len(wide)), units, b["path"].name)
                if m:
                    if show:
                        live.send("lock", a=index[a["id"]], b=index[b["id"]], moved=0.)
                    result.edges.append(edge(a, b, m, True))
    # Missing short video pairs can use the same fixed discovery/holdout
    # matcher as the manual planner. They still face the ordinary graph gate.
    existing = {frozenset((e.a, e.b)) for e in result.edges if e.repeat_checked}
    channel_cache = OrderedDict()
    channel_attempts = 0
    def channels_for(clip):
        key = clip["key"]
        try:
            identity = media_signature(clip["path"].stat())
        except OSError as exc:
            raise Unavailable("decoder_or_media_unavailable") from exc
        if key not in channel_cache:
            row = dict(id=clip["id"], path=str(clip["path"]), kind=clip["kind"],
                       inPoint=str(round(clip["trim"] * TICKS_PER_SECOND)),
                       outPoint=str(round((clip["trim"] + clip["seconds"]) * TICKS_PER_SECOND)))
            values = []
            for index in range(2):
                try:
                    values.append(read_channel(row, "timeline", index))
                except Unavailable as exc:
                    if str(exc) == "source_changed_during_decode":
                        raise
                    values.append(None)
            try:
                current = media_signature(clip["path"].stat())
            except OSError as exc:
                raise Unavailable("source_changed_during_decode") from exc
            if current != identity:
                raise Unavailable("source_changed_during_decode")
            if len(channel_cache) >= 16:
                channel_cache.popitem(last=False)
            channel_cache[key] = (identity, values)
        previous, values = channel_cache[key]
        channel_cache.move_to_end(key)
        if previous != identity:
            raise Unavailable("source_changed_during_decode")
        return values
    unseen = ((a,b) for a,b in combinations(clips,2)
              if a["camera"] != b["camera"] and a["source"] != b["source"])
    for a, b in chain(((a,b) for a,b,_ in real), wide, unseen):
        if channel_attempts >= 32:
            break
        key = frozenset((a["id"], b["id"]))
        if (key in existing or a["kind"] != "video" or b["kind"] != "video"
                or max(a["seconds"], b["seconds"]) > 120):
            continue
        existing.add(key)
        channel_attempts += 1
        try:
            match, proof, ranges = partitioned_channel_match(channels_for(a), channels_for(b))
            channels_for(a)
            channels_for(b)
        except Unavailable:
            # The ordinary matcher can nominate a short take even when the
            # sparse partition has too few discovery windows. Apply the same
            # graph and dense-retet checks used by the fallback graph.
            from .manual_sync import plan_sync
            from .folder_graph import as_audio_edge
            from .dense_retest import ChannelCache, remeasure, _unique, retested_edge
            pair_rows = {}
            seeds = []
            try:
                source_signatures = [media_signature(clip["path"].stat()) for clip in (a,b)]
            except OSError:
                continue
            for clip in (a,b):
                seed = dict(id=clip["id"], kind="video", path=str(clip["path"]),
                            inPoint=str(round(clip["trim"]*TICKS_PER_SECOND)),
                            outPoint=str(round((clip["trim"]+clip["seconds"])*TICKS_PER_SECOND)))
                seeds.append(seed)
                pair_rows[clip["id"]] = dict(id=clip["id"],kind="video",seed=seed,
                                              span=round(clip["seconds"]*fps))
            execution = plan_sync(dict(version=2,referenceId=a["id"],
                                       source=dict(scope="timeline",items=seeds)))["execution"]
            candidate = as_audio_edge(execution["matches"][0],pair_rows,fps) if execution["matches"] else None
            if candidate is None or not Pair(candidate.a,candidate.b,0,(candidate,)).strong:
                continue
            if candidate.windows <= 3:
                try:
                    receipt = dict(candidate.receipt)
                    pcm = ChannelCache(pair_rows[a["id"]],pair_rows[b["id"]],
                                       (receipt["referenceChannel"],receipt["itemChannel"]))
                    measured = remeasure(pcm,pair_rows[a["id"]],pair_rows[b["id"]],
                                         float(candidate.offset_ticks)/TICKS_PER_SECOND,fps)
                    if not measured or not measured["passed"] or not _unique(pcm,pair_rows[a["id"]],pair_rows[b["id"]],measured["median"],fps):
                        continue
                    candidate = retested_edge(candidate,measured)
                except (Unavailable,OSError,ValueError,KeyError):
                    continue
            try:
                if source_signatures != [media_signature(clip["path"].stat()) for clip in (a,b)]:
                    continue
            except OSError:
                continue
        else:
            candidate = AudioEdge(a["id"], b["id"], match[0] * (TICKS_PER_SECOND // RATE),
                                  tuple((int(lo), int(hi)) for lo, hi in ranges), match[1],
                                  match[3], "channel_partitioned", True)
        if Pair(candidate.a, candidate.b, 0, (candidate,)).strong:
            result.edges.append(candidate)
    # A clock nobody's sound confirmed is a guess; it may not place or explain clips.
    heard = {i for e in result.edges if e.repeat_checked for i in (e.a, e.b)}
    result.different_sound -= heard
    if result.clocks:
        doubtful = {c["id"] for c in timed if _unit(c) not in vouched}
        result.clocks = {k: v for k, v in result.clocks.items() if k not in doubtful}
        result.alone -= doubtful
        same_camera = {}
        for c in timed:
            if c["id"] in result.clocks and c["kind"] == "video":
                same_camera.setdefault(c["camera"], set()).add(_unit(c))
        for c in timed:
            known = same_camera.get(c["camera"], set())
            if c["id"] not in result.clocks and c["kind"] == "video" and len(known) == 1:
                result.clocks[c["id"]] = c["time"] - main[next(iter(known))]
    note(units, units, "")
    ended = time.monotonic()
    trusted = [e for e in result.edges if e.repeat_checked]
    result.usable = bool(trusted)
    result.report = dict(
        files=len(files), audioHours=round(total_audio / 3600, 3), cacheHits=hits, failed=failed,
        clocks=[{k: round(v, 3) for k, v in g.items()} for g in {id(g): g for g in group.values()}.values()],
        clockVotes=details, distantClocks=distant, pairs=len(real), decoyPairs=len(decoys), acceptScore=round(accept, 2),
        decoyTop=[round(v, 1) for v in chance[:5]],
        accepted=len(trusted), needCorroboration=len(result.edges) - len(trusted), channelAttempts=channel_attempts,
        seconds=dict(decode=round(decoded - began, 2), clocks=round(clocked - decoded, 2),
                     distantClocks=round(clocked - distant_started, 2),
                     match=round(ended - clocked, 2), total=round(ended - began, 2)))
    return result


def place(rows, edges, fps, *, anchor=None, clocks=None, pack_source_order=True, clock_only=()):
    """graph_solve.solve with recorders attached after the cameras are settled.

    A recorder drifts against the cameras (0.2 s an hour is ordinary) but has to
    stay one unbroken piece. So it never votes on how cameras sit against each
    other: each settled group of cameras hangs on it by one measurement.
    """
    from .graph_solve import solve
    kinds = {r["id"]: r["kind"] for r in rows}
    cameras = [e for e in edges if kinds.get(e.a) == kinds.get(e.b) == "video"]
    recorder = [e for e in edges if e.repeat_checked and (kinds.get(e.a) == "audio") != (kinds.get(e.b) == "audio")]
    options = dict(trusted_clocks=clocks, pack_source_order=pack_source_order, clock_only=clock_only)
    if not recorder:
        return solve(rows, cameras, fps, anchor=anchor, **options)
    first = solve([r for r in rows if r["kind"] == "video"], cameras, fps, **options)
    settled = [o for u in first.used for o in u.pair.observations]
    hang = defaultdict(list)
    for e in recorder:
        rec, clip = (e.a, e.b) if kinds[e.a] == "audio" else (e.b, e.a)
        origin = Fraction(e.offset_ticks, TICKS_PER_SECOND) * fps * (1 if e.a == rec else -1) - first.positions[clip]
        hang[rec, first.component_by_item[clip]].append((origin, e))
    chosen = []
    for values in hang.values():
        values.sort(key=lambda v: v[0])
        # The measurement in the middle of the group splits the drift evenly.
        chosen.append(values[len(values) // 2][1])
    return solve(rows, settled + chosen, fps, anchor=anchor, **options)


def arrange(rows, edges, fps, **options):
    """(solution, recorders nothing could place). A recorder without evidence is not laid out."""
    rows = list(rows)
    loose = []
    while True:
        solution = place(rows, edges, fps, **options)
        held = {k for u in solution.used for k in (u.pair.a, u.pair.b)}
        idle = {r["id"] for r in rows if r["kind"] == "audio" and r["id"] not in held}
        if not idle:
            return solution, loose
        loose += [r for r in rows if r["id"] in idle]
        rows = [r for r in rows if r["id"] not in idle]
        edges = [e for e in edges if e.a not in idle and e.b not in idle]
