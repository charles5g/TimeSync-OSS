"""Clock-learned, time-windowed extra evidence on top of the 16D flow.

The full 16D evidence flow (prefix match, near neighbours, landmark, project
full length, graph expansion budget) runs first and is never reduced. This
module then:

1. estimates every clip's rough clock position: the camera's capture time is
   the main basis; a timecode is used only when it agrees with the capture
   time-of-day (< 2 h), rises with the file number and never resets;
2. learns each camera card's clock offset from the blue (verified) pairs and
   from the recorder: it needs at least 3 independent, mutually consistent
   (+-1 s) pairs before an offset is adopted;
3. for each clip still without a verified pair, shifts it to its corrected
   time and compares it, whole clip, only with other-camera clips overlapping
   within +-30 s; new edges are added to the graph. Nothing is removed.
"""
from collections import defaultdict, deque
from dataclasses import dataclass
from math import ceil
from statistics import median
import re

import numpy as np
from scipy import signal

from .anchor_recorder import fit_observations
from .graph_solve import AudioEdge
from .manual_sync import RATE, TICKS_PER_SECOND, Unavailable, media_signature, read_pcm
from .waveform_refine import bandpass, match_window, valid_ncc

KNOWN_WINDOW = 30.       # seconds either side once the clock offset is learned
MIN_CLIP_SECONDS = 4.
CAP_SECONDS = 1200.      # audio read per clip
COARSE = 2000
PROBE = 5.
REFINE_WIDTH, REFINE_RADIUS = 4., .25
CACHE_BYTES = 1536 * 1024 * 1024
BUDGET_SECONDS = 30.     # the whole extra step, shared by all sections of a job
MAX_PARTNERS = 3         # other-camera clips tried per orange clip
LEARN_MIN_PAIRS = 3      # independent, consistent pairs per card pair
LEARN_TOLERANCE = 1.0    # seconds
TIMECODE_AGREEMENT = 7200.


def parse_timecode(text, fps):
    m = re.fullmatch(r"(\d{1,2})[:;](\d{2})[:;](\d{2})[:;.](\d{2,3})", (text or "").strip())
    if not m:
        return None
    h, mi, s, f = (int(x) for x in m.groups())
    return h * 3600 + mi * 60 + s + f / float(round(fps))


def natural(name):
    return tuple((0, int(k)) if k.isdigit() else (1, k.casefold()) for k in re.split(r"(\d+)", name))


def _wrap(seconds):
    return (seconds + 43200) % 86400 - 43200


def timecode_usable(clips, tcs):
    """A camera timecode is used only if it is a time of day, not a record-run counter."""
    if not all(t is not None for t in tcs) or not all(r.get("capture") is not None for r in clips):
        return False
    if any(b < a for a, b in zip(tcs, tcs[1:])):
        return False                                   # reset to zero / not rising with the numbering
    for r, t in zip(clips, tcs):
        tod = (r["capture"] + r.get("zone_offset", 0)) % 86400
        if abs(_wrap(t - tod)) >= TIMECODE_AGREEMENT:
            return False
    return True


def estimate_positions(rows, fps):
    """Rough clock position (seconds) and clock segment for each clip.

    Capture time first; timecode only for spacing when it passes
    timecode_usable(); file-name order fills in for clips with neither.
    Order inside one camera follows the numbering; a clock that jumps
    backwards starts a new segment.
    """
    by_camera = defaultdict(list)
    for r in rows:
        by_camera[r["camera"]].append(r)
    est, group = {}, {}
    for camera, clips in by_camera.items():
        clips.sort(key=lambda r: (natural(r["name"]), r["id"]))
        tcs = [parse_timecode(r.get("timecode"), fps) for r in clips]
        values = []
        if timecode_usable(clips, tcs):
            base = median(r["capture"] + r["trim_seconds"] - t for r, t in zip(clips, tcs))
            values = [t + base for t in tcs]
        else:
            previous_end = None
            for r in clips:
                v = r.get("capture")
                if v is None:
                    v = previous_end if previous_end is not None else 0.
                else:
                    v = v + r["trim_seconds"]
                values.append(v)
                previous_end = v + float(r["span"] / fps)
        generation, last = 0, None
        for r, v in zip(clips, values):
            if last is not None:
                if v < last - 300:
                    generation += 1
                elif v < last:
                    v = last                     # sequence order wins small inversions
            est[r["id"]] = v
            group[r["id"]] = (camera, generation)
            last = v
    return est, group


class ClockGraph:
    """Relative clock offsets between camera groups (and the anchor)."""

    def __init__(self):
        self.values = {}                      # (g, h) -> delta_h - delta_g
        self.potential, self.component, self.dirty = {}, {}, True

    def set(self, g, h, value):
        if g != h:
            self.values[(g, h)] = value
            self.dirty = True

    add = set

    def _solve(self):
        adjacency = defaultdict(list)
        for (g, h), d in self.values.items():
            adjacency[g].append((h, d))
            adjacency[h].append((g, -d))
        self.potential, self.component = {}, {}
        for root in sorted(adjacency, key=str):
            if root in self.potential:
                continue
            self.potential[root] = 0.
            self.component[root] = root
            queue = deque([root])
            while queue:
                node = queue.popleft()
                for peer, d in adjacency[node]:
                    if peer not in self.potential:
                        self.potential[peer] = self.potential[node] + d
                        self.component[peer] = root
                        queue.append(peer)
        self.dirty = False

    def relative(self, g, h):
        """delta_h - delta_g, or None when the two clocks are not connected."""
        if self.dirty:
            self._solve()
        if g == h:
            return 0.
        if g in self.potential and h in self.potential and self.component[g] == self.component[h]:
            return self.potential[h] - self.potential[g]
        return None


def consistent_cluster(values, tolerance=LEARN_TOLERANCE):
    """Largest set of values within +-tolerance of their own median."""
    best = []
    for centre in dict.fromkeys(values):
        near = [v for v in values if abs(v - centre) <= tolerance]
        if not near:
            continue
        middle = median(near)
        near = [v for v in near if abs(v - middle) <= tolerance]
        if len(near) > len(best):
            best = near
            if len(best) == len(values):
                break
    return best


class ClockLearner:
    def __init__(self, rows, fps):
        self.fps = fps
        self.videos = [r for r in rows if r["kind"] == "video" and r["info"].get("audio")
                       and float(r["span"] / fps) >= MIN_CLIP_SECONDS]
        self.by_id = {r["id"]: r for r in self.videos}
        self.est, self.group = estimate_positions(self.videos, fps)
        self.graph = ClockGraph()
        self.samples = defaultdict(dict)          # (g, h) -> {(a, b): d}
        self.recorder = defaultdict(dict)         # g -> {clip id: delta vs recorder}
        self.spent = 0.                           # seconds the extra step has used so far

    # -- learning ---------------------------------------------------------
    def learn_from_recorder(self, results, anchor):
        for r in self.videos:
            res = results.get(r["id"])
            if res is not None and res.status == "placed":
                self.recorder[self.group[r["id"]]][r["id"]] = self.est[r["id"]] - res.offset_ticks / TICKS_PER_SECOND
        for g, found in self.recorder.items():
            self._adopt_recorder(g, found)

    def _adopt_recorder(self, g, found):
        cluster = consistent_cluster(list(found.values()))
        if len(cluster) >= LEARN_MIN_PAIRS:
            self.graph.set("ANCHOR", g, median(cluster))

    def add_pair(self, a, b, offset):
        """A verified pair: clip b starts `offset` s after clip a on the true timeline."""
        ga, gb = self.group[a], self.group[b]
        if ga == gb:
            return False
        d = (self.est[b] - self.est[a]) - offset
        key, sign = ((ga, gb), 1) if str(ga) <= str(gb) else ((gb, ga), -1)
        self.samples[key][(a, b)] = d * sign
        values = list(self.samples[key].values())
        cluster = consistent_cluster(values)
        # Independent evidence: >= 3 consistent pairs that share no clip.
        used, disjoint = set(), 0
        for (x, y), v in self.samples[key].items():
            if v in cluster and x not in used and y not in used:
                used.update((x, y))
                disjoint += 1
        if len(cluster) >= LEARN_MIN_PAIRS and disjoint >= LEARN_MIN_PAIRS:
            value = median(cluster)
            if self.graph.values.get(key) is None or abs(self.graph.values[key] - value) > .5:
                self.graph.set(key[0], key[1], value)
                return True
        return False

    def relative(self, ga, gb):
        return self.graph.relative(ga, gb)


@dataclass
class SupplementStats:
    orange_before: int = 0
    orange_after: int = 0
    pairs_compared: int = 0
    pairs_matched: int = 0
    rescans: int = 0
    clocks_learned: int = 0
    skipped_unlearned: int = 0
    budget_exhausted: int = 0
    reverted: int = 0
    audio_seconds_decoded: float = 0.
    seconds: float = 0.


class PcmCache:
    """One LRU for every audio read of a job: whole clips (8 kHz, plus a 2 kHz copy for the
    coarse search) and short high-rate windows used by the dense re-measurement."""

    def __init__(self, stats, limit=CACHE_BYTES):
        self.stats, self.limit, self.used = stats, limit, 0
        self.items = {}                         # key -> (payload, bytes)
        self.window_hits = self.window_reads = 0

    def _store(self, key, payload, size):
        self.items[key] = payload, size
        self.used += size
        while len(self.items) > 1 and self.used > self.limit:
            oldest = next(iter(self.items))
            self.used -= self.items.pop(oldest)[1]

    def get(self, row, fps):
        key = row["id"]
        hit = self.items.pop(key, None)
        if hit is None:
            seconds = min(float(row["span"] / fps), CAP_SECONDS)
            sig = media_signature(row["path"].stat())
            samples = read_pcm(row["path"], row["trim_seconds"], seconds, RATE, "f32le", sig)
            self.stats.audio_seconds_decoded += seconds
            coarse = signal.resample_poly(bandpass(samples, RATE), 1, RATE // COARSE).astype(np.float32)
            payload, size = (samples, coarse), samples.nbytes + coarse.nbytes
        else:
            payload, size = hit[0], hit[1]
            self.used -= size
        self._store(key, payload, size)
        return payload

    def window(self, row, start, seconds, rate):
        """`seconds` of the clip from `start` (clip time) at `rate` Hz, read once and kept."""
        key = (row["id"], round(start, 4), round(seconds, 4), rate)
        hit = self.items.pop(key, None)
        if hit is not None:
            self.window_hits += 1
            self.used -= hit[1]
            self._store(key, *hit)
            return hit[0]
        sig = media_signature(row["path"].stat())
        samples = read_pcm(row["path"], row["trim_seconds"] + start, seconds, rate, "f32le", sig)
        self.window_reads += 1
        self.stats.audio_seconds_decoded += seconds
        self._store(key, samples, samples.nbytes)
        return samples


def coarse_offset(a2, b2, expected, window):
    """start_b - start_a (s) from probes of b searched in a within the window.

    Probes are placed only where b can actually overlap a inside the window;
    when that region is short (or only one probe fits) a single unique
    probe is accepted and the 8 kHz refinement does the verifying.
    """
    la, lb = len(a2) / COARSE, len(b2) / COARSE
    q_lo = max(0., -(expected + window))
    q_end = min(lb, la - (expected - window))
    length = q_end - q_lo
    if length < 2.:
        return None
    probe = min(PROBE, length)
    count = min(8, max(1, int(length // 6)))
    positions = [q_lo] if count == 1 or length <= probe else np.linspace(q_lo, q_end - probe, count)
    votes = []
    for q in positions:
        needle = b2[round(q * COARSE):round((q + probe) * COARSE)]
        lo = max(0., q + expected - window)
        hi = min(la, q + expected + window + probe)
        if hi - lo < probe:
            continue
        hay = a2[round(lo * COARSE):round(hi * COARSE)]
        scores = valid_ncc(hay, needle)
        if not len(scores):
            continue
        k = int(scores.argmax())
        peak = float(scores[k])
        guard = round(.5 * COARSE)
        rival = max(scores[:max(0, k - guard)].max(initial=0), scores[k + guard + 1:].max(initial=0))
        if peak >= .10 and peak >= 1.35 * rival:
            votes.append((lo + k / COARSE - q, peak))
    if not votes:
        return None
    best = max(([v for v in votes if abs(v[0] - c[0]) <= .2] for c in votes), key=len)
    if len(votes) - len(best) >= len(best):
        return None                                # a rival cluster as strong as the winner
    overlap = min(la, lb + expected) - max(0., expected)       # at the expected offset
    if len(best) < 2 and not ((count == 1 or overlap < 12.) and best[0][1] >= .15):
        return None                                # one vote is enough only for a short overlap
    return float(median(v[0] for v in best))


def refine_offset(a, b, offset):
    """Fit the local offset across the whole overlap from the 8 kHz audio."""
    la, lb = len(a) / RATE, len(b) / RATE
    lo = max(0., REFINE_RADIUS - offset) + .1
    hi = min(lb, la - offset - REFINE_RADIUS) - .1
    width = min(REFINE_WIDTH, (hi - lo) / 4)
    if width < 1.:
        return None
    count = min(24, max(5, 1 + ceil((hi - lo - width) / 20)))
    seen = []
    for i in range(count):
        start = lo + (hi - lo - width) * i / (count - 1)
        ref_start = start + offset - REFINE_RADIUS
        ref = a[round(ref_start * RATE):round((ref_start + width + 2 * REFINE_RADIUS) * RATE)]
        item = b[round(start * RATE):round((start + width) * RATE)]
        if len(ref) < len(item) or not len(item):
            continue
        result = match_window(ref, item, ref_start, start, RATE)
        if result is None:
            continue
        lag, score, other = result
        if score >= .055 and score >= 1.03 * other and abs(lag - offset) <= REFINE_RADIUS - .0125:
            seen.append((start + width / 2, lag, score, start, width))
    return fit_observations(seen)


def unique_in_clip(a2, b2, offset):
    """Repeated-sound check: probes from the middle of the overlap must not match
    equally well anywhere else in the whole of the other clip (not just the window)."""
    la, lb = len(a2) / COARSE, len(b2) / COARSE
    lo, hi = max(0., -offset), min(lb, la - offset)
    probe = min(PROBE, hi - lo)
    if probe < 2.:
        return True
    unique = 0
    positions = np.linspace(lo, hi - probe, 3) if hi - lo > 2 * probe else [lo + (hi - lo - probe) / 2]
    for q in positions:
        scores = valid_ncc(a2, b2[round(q * COARSE):round((q + probe) * COARSE)])
        if not len(scores):
            continue
        k = int(scores.argmax())
        guard = round(.5 * COARSE)
        rival = max(scores[:max(0, k - guard)].max(initial=0), scores[k + guard + 1:].max(initial=0))
        unique += float(scores[k]) >= 1.35 * rival
    return unique * 2 > len(positions)


def compare(cache, stats, a, b, expected, window, fps):
    """Verify one pair: whole-clip coarse search in the window, then the full-overlap fit."""
    stats.pairs_compared += 1
    try:
        sa, ca = cache.get(a, fps)
        sb, cb = cache.get(b, fps)
    except (Unavailable, OSError, ValueError):
        return None
    offset = coarse_offset(ca, cb, expected, window)
    if offset is None:
        return None
    fit = refine_offset(sa, sb, offset)
    if fit is None:
        return None
    if not unique_in_clip(ca, cb, fit["offset"]):
        return None                                  # the same sound occurs elsewhere: a repeat, not proof
    stats.pairs_matched += 1
    la, lb, off = len(sa) / RATE, len(sb) / RATE, fit["offset"]
    shared = min(la, lb + off) - max(0., off)        # the sound both clips actually share
    edge = AudioEdge(a["id"], b["id"], round(fit["offset"] * RATE) * (TICKS_PER_SECOND // RATE),
                     fit["support"], min(1., fit["ncc"]), len(fit["support"]),
                     "fullspan-refined", True, fit["residual_ms"], shared)
    return edge, fit["offset"]


def supplement(rows, solution, fps, learner, stats, *, cache=None, max_rounds=3,
               budget_seconds=BUDGET_SECONDS, max_partners=MAX_PARTNERS):
    """New edges for clips the seed left without a verified pair (section rows).

    Returns the list of new AudioEdges. Clock offsets are learned from the seed
    solution first. Each orange clip is tried against at most `max_partners`
    other-camera clips, ranked by the longest expected overlap and then the
    smallest time difference; clips of already-learned cards go first. The whole
    job may spend `budget_seconds` here (shared through the learner), after which
    the remaining clips simply stay orange.
    """
    import time
    started = time.monotonic()
    cache = cache or PcmCache(stats)
    here = {r["id"] for r in rows if r["id"] in learner.by_id}
    positions = solution.positions
    aligned = {k for used in solution.used for k in (used.pair.a, used.pair.b)}
    for used in solution.used:
        a, b = used.pair.a, used.pair.b
        if a in here and b in here:
            offset = (positions[b] - positions[a]) / float(fps)
            if learner.add_pair(a, b, offset):
                stats.clocks_learned += 1
    stats.orange_before += len(here - aligned)

    def time_left():
        return budget_seconds - learner.spent - (time.monotonic() - started)

    def partners(b_id):
        b = learner.by_id[b_id]
        lb = float(b["span"] / fps)
        found = []
        for a_id in here:
            a = learner.by_id[a_id]
            if a["camera"] == b["camera"] or a["path"] == b["path"]:
                continue
            rel = learner.relative(learner.group[a_id], learner.group[b_id])
            if rel is None:
                stats.skipped_unlearned += 1
                continue
            expected = (learner.est[b_id] - learner.est[a_id]) - rel
            la = float(a["span"] / fps)
            if expected - KNOWN_WINDOW >= la or expected + KNOWN_WINDOW + lb <= 0:
                continue
            overlap = min(la, expected + lb) - max(0., expected)
            found.append((-overlap, abs(learner.est[a_id] - learner.est[b_id]), a_id, expected))
        return sorted(found)

    new_edges, tried = [], set()
    for _ in range(max_rounds):
        learned_before = stats.clocks_learned
        # Cards whose clock is already known come first (their windows are the tightest).
        if learner.graph.dirty:
            learner.graph._solve()
        order = sorted(here - aligned, key=lambda i: (learner.group[i] not in learner.graph.potential,
                                                      learner.est[i], i))
        for b_id in order:
            if b_id in aligned:
                continue
            if time_left() <= 0:
                stats.budget_exhausted += 1
                break
            attempts = 0
            for _, _, a_id, expected in partners(b_id):
                if attempts >= max_partners or time_left() <= 0:
                    break
                if (a_id, b_id) in tried:
                    continue
                tried.add((a_id, b_id))
                attempts += 1
                found = compare(cache, stats, learner.by_id[a_id], learner.by_id[b_id], expected, KNOWN_WINDOW, fps)
                if found is None:
                    continue
                edge, offset = found
                new_edges.append(edge)
                aligned.update((a_id, b_id))
                if learner.add_pair(a_id, b_id, offset):
                    stats.clocks_learned += 1
                break
        else:
            if stats.clocks_learned > learned_before:
                stats.rescans += 1
                continue                     # new clock knowledge: partners that were unknown may exist now
        break
    stats.orange_after += len(here - aligned)
    elapsed = time.monotonic() - started
    stats.seconds += elapsed
    learner.spent += elapsed
    return new_edges
