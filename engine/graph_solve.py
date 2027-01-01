"""Solve picture placement from direct audio evidence without I/O."""

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter
from heapq import heappop, heappush
from itertools import pairwise
from math import ceil, isfinite, sqrt
import re
from statistics import median

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import lsqr


TICKS_PER_SECOND = 254_016_000_000
PAIR_TOLERANCE = Fraction(1, 2)
STRONG_WINDOWS = 6
STRONG_SUPPORT_SECONDS = 20
STRONG_NCC = .40
DENSE_RETEST_WINDOWS = 5    # a weak single edge re-measured densely needs this many agreeing windows
RECORDER_WEIGHT = .25   # only ranks edges when choosing which rounding to keep
ANCHOR_SUPPORT_SECONDS = 3     # windows>=3 within 8 ms; short takes are only a few seconds long
# The sparse numerical solve uses binary floats. Exact pair and triangle
# comparisons stay in Fraction; use this slack only on the solver residual.
RESIDUAL_EPSILON = 1e-8


@dataclass(frozen=True)
class AudioEdge:
    """Offset is b's start minus a's start, measured on the actual excerpts."""

    a: str
    b: str
    offset_ticks: int | Fraction
    support_ticks: tuple[tuple[int, int], ...]
    ncc: float
    windows: int
    method: str
    repeat_checked: bool = False
    refined_max_residual_ms: float | None = None
    clip_seconds: float | None = None   # sound the two clips share (overlap), when known
    receipt: tuple = ()                 # (key, value) pairs describing a dense re-measurement


@dataclass(frozen=True)
class Pair:
    a: str
    b: str
    offset_frames: Fraction
    observations: tuple[AudioEdge, ...]

    @property
    def key(self):
        return self.a, self.b

    @property
    def weight(self):
        # Overlapping excerpts may observe the very same windows.
        return max(edge.windows * edge.ncc for edge in self.observations)

    @property
    def strong(self):
        # Require one witness to meet all criteria. Do not stack the window
        # count of one excerpt onto the span or score of a different excerpt.
        for edge in self.observations:
            span = max(hi for _, hi in edge.support_ticks) - min(lo for lo, _ in edge.support_ticks)
            if not edge.repeat_checked:
                continue
            if edge.method == "channel_windows":
                # Every window passed the normal global peak uniqueness test.
                # A short overlap cannot supply 20 s of sound, so scale its
                # required temporal coverage and count to the actual overlap.
                if (edge.clip_seconds is not None and edge.clip_seconds >= 4
                        and edge.windows >= min(6, max(3, ceil(edge.clip_seconds / 10)))
                        and span >= min(STRONG_SUPPORT_SECONDS, .45 * edge.clip_seconds)*TICKS_PER_SECOND
                        and edge.ncc >= .22 and edge.refined_max_residual_ms is not None
                        and 0 <= edge.refined_max_residual_ms <= 5):
                    return True
                continue
            if edge.method == "onepass":
                return True         # threshold measured on this project's own decoys
            if edge.method == "anchor-refined":
                # Recorder-to-camera edge, measured locally on that clip's own
                # span (no speed change), with unique coarse placement.
                if (edge.windows >= 3 and span >= ANCHOR_SUPPORT_SECONDS*TICKS_PER_SECOND
                        and edge.refined_max_residual_ms is not None
                        and 0 <= edge.refined_max_residual_ms <= 8):
                    return True
                continue
            if edge.method == "dense-retest":
                # Re-measured on many independent windows at a higher sample rate.
                needed = (min(DENSE_RETEST_WINDOWS, max(3, ceil(edge.clip_seconds / 5)))
                          if edge.clip_seconds is not None else DENSE_RETEST_WINDOWS)
                if (edge.windows >= needed and edge.refined_max_residual_ms is not None
                        and 0 <= edge.refined_max_residual_ms <= 8):
                    return True
                continue
            if edge.method == "fullspan-refined":
                # A long overlap needs 20 s of support; a shorter shared stretch needs
                # 60 % of itself (still >= 3 windows within 8 ms).
                need = STRONG_SUPPORT_SECONDS
                if edge.clip_seconds is not None and edge.clip_seconds < STRONG_SUPPORT_SECONDS:
                    need = .6*edge.clip_seconds
                if (edge.windows >= 3 and span >= need*TICKS_PER_SECOND
                        and edge.refined_max_residual_ms is not None
                        and 0 <= edge.refined_max_residual_ms <= 8):
                    return True
                continue
            # Full-source, unique prefix verification can corroborate short
            # takes using dense, high-correlation evidence.
            if edge.method == "short_full_waveform":
                if edge.windows >= 5 and edge.ncc >= .8 and span >= 4*TICKS_PER_SECOND:
                    return True
                continue
            # Long-source project evidence already checks unique coarse peaks
            # across the entire take before 8 kHz refinement. Its signed NCC
            # is measured through a different filter and has a separate floor.
            if edge.method == "unique_project_waveform":
                if edge.windows >= 3 and edge.ncc >= .085:
                    return True
                continue
            if edge.windows >= STRONG_WINDOWS and edge.ncc >= STRONG_NCC and span >= STRONG_SUPPORT_SECONDS*TICKS_PER_SECOND:
                return True
        return False


@dataclass(frozen=True)
class UsedEdge:
    pair: Pair
    grade: str
    residual_frames: float
    placed_residual_frames: Fraction


@dataclass(frozen=True)
class DroppedEdge:
    a: str
    b: str
    reason: str
    observations: tuple[AudioEdge, ...]


@dataclass(frozen=True)
class Component:
    items: tuple[str, ...]
    start_frame: int
    end_frame: int
    clock_ordered: bool


@dataclass(frozen=True)
class Solution:
    positions: dict[str, int]
    component_by_item: dict[str, int]
    components: tuple[Component, ...]
    main_component: int | None
    used: tuple[UsedEdge, ...]
    dropped: tuple[DroppedEdge, ...]
    deferred_component_order: tuple[tuple[str, str], ...]
    clock_placements: dict[str, str] = field(default_factory=dict)

    @property
    def camera_rejections(self):
        return {reason: tuple(edge for edge in self.dropped if edge.reason == reason)
                for reason in ("camera_overlap", "camera_source_order", "component_source_order_cycle")}


def _validate_edge(edge, rows):
    if edge.a == edge.b or edge.a not in rows or edge.b not in rows:
        return "invalid_endpoints"
    a, b = rows[edge.a], rows[edge.b]
    # An audio-only recording may be one endpoint (the anchor recorder);
    # two audio-only endpoints never form a picture-placement edge.
    if a["kind"] not in ("video", "audio") or b["kind"] not in ("video", "audio") \
            or (a["kind"] == "audio" and b["kind"] == "audio"):
        return "non_picture_edge"
    if a["camera"] == b["camera"]:
        return "same_camera_edge"
    if (not isinstance(edge.offset_ticks, (int, Fraction)) or
            not isfinite(edge.ncc) or not 0 < edge.ncc <= 1 or edge.windows <= 0 or
            not edge.support_ticks or any(not 0 <= lo < hi for lo, hi in edge.support_ticks)):
        return "invalid_audio_evidence"
    return None


def _merge(rows, edges, fps, dropped):
    by_pair = defaultdict(list)
    for edge in edges:
        reason = _validate_edge(edge, rows)
        if reason:
            dropped.append(DroppedEdge(edge.a, edge.b, reason, (edge,)))
        else:
            by_pair[tuple(sorted((edge.a, edge.b)))].append(edge)
    result = {}
    for (a, b), evidence in sorted(by_pair.items()):
        offsets = [Fraction(edge.offset_ticks, TICKS_PER_SECOND) * fps *
                   (1 if edge.a == a else -1) for edge in evidence]
        if max(offsets) - min(offsets) > PAIR_TOLERANCE:
            dropped.append(DroppedEdge(a, b, "conflicted", tuple(evidence)))
        else:
            result[a, b] = Pair(a, b, median(offsets), tuple(evidence))
    return result


def _triangles(pairs):
    forward = defaultdict(set)
    for a, b in pairs:
        forward[a].add(b)
    corroborated, inconsistent = Counter(), Counter()
    for a, b in sorted(pairs):
        for c in forward[a] & forward[b]:
            keys = (a, b), (b, c), (a, c)
            ab, bc, ac = (pairs[key].offset_frames for key in keys)
            (corroborated if abs(ab + bc - ac) <= 1 else inconsistent).update(keys)
    return corroborated, inconsistent


def _components(items, pairs):
    neighbors = {item: set() for item in items}
    for a, b in pairs:
        neighbors[a].add(b)
        neighbors[b].add(a)
    seen = set()
    groups = []
    for root in sorted(items):
        if root in seen:
            continue
        pending = [root]
        group = []
        seen.add(root)
        while pending:
            item = pending.pop()
            group.append(item)
            for peer in neighbors[item] - seen:
                seen.add(peer)
                pending.append(peer)
        groups.append(tuple(sorted(group)))
    return groups, neighbors


def _solve_group(group, pairs, anchor, kinds=None):
    root = anchor if anchor in group else group[0]
    index = {item: i for i, item in enumerate(item for item in group if item != root)}
    if not index:
        return {root: 0.0}
    entries, columns, values, target = [], [], [], []
    for i, pair in enumerate(pairs):
        scale = sqrt(pair.weight)
        for item, sign in ((pair.a, -1), (pair.b, 1)):
            if item in index:
                entries.append(i)
                columns.append(index[item])
                values.append(sign * scale)
        target.append(float(pair.offset_frames) * scale)
    if len(group) <= 32:
        matrix = np.zeros((len(target), len(index)))
        matrix[entries, columns] = values
        solved = np.linalg.lstsq(matrix, target, rcond=None)[0]
    else:
        matrix = coo_matrix((values, (entries, columns)), shape=(len(target), len(index))).tocsr()
        solved = lsqr(matrix, target, atol=1e-13, btol=1e-13,
                      iter_lim=8 * len(index))[0]
    return {root: 0.0, **{item: float(solved[i]) for item, i in index.items()}}


def _own_pair(pair, fps):
    """The pair as its own evidence sees it, ignoring camera pairs derived from the recorder
    (None when the recorder alone is behind it)."""
    own = tuple(e for e in pair.observations if e.method != "anchor-pair")
    if not own:
        return None
    offset = median(Fraction(e.offset_ticks, TICKS_PER_SECOND) * fps * (1 if e.a == pair.a else -1) for e in own)
    return Pair(pair.a, pair.b, offset, own)


def _round_along_tree(groups, active, precise, rows, anchor, fps):
    """Integer frames, with direct camera pairs keeping their own rounding.

    A clip pair that has a direct edge gets the frame difference of that
    edge's own rounding, whether or not a recorder is present. The joint
    solve (which also uses recorder edges) only decides where each direct
    cluster sits and where clips without a direct edge go: inside a cluster
    positions come from a solve of the direct edges alone (anchored to the
    joint solution), rounded, and then nudged by single frames, never further
    than 0.99 frame from that position, until every direct pair shows its own
    rounded offset (as far as that is possible).
    """
    direct = [own for pair in active.values()
              if rows[pair.a]["kind"] == rows[pair.b]["kind"] == "video" and (own := _own_pair(pair, fps))]
    parent = {}
    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for pair in direct:
        parent[find(pair.a)] = find(pair.b)
    clusters = defaultdict(list)
    for pair in direct:
        clusters[find(pair.a)].append(pair)
    starts = {item: _round_frames(offset) for item, offset in precise.items()}
    for pairs in clusters.values():
        members = sorted({k for pair in pairs for k in (pair.a, pair.b)})
        # The inside of a cluster comes from its own direct edges only, so it is the same
        # with or without a recorder; the recorder only decides where the cluster sits.
        target = _solve_group(tuple(members), pairs, None)
        inner = {k: _round_frames(target[k]) for k in members}
        wanted = [(pair.a, pair.b, _round_frames(float(pair.offset_frames))) for pair in pairs]
        def misses(item=None):
            return sum(inner[b] - inner[a] != want for a, b, want in wanted if item is None or item in (a, b))
        for _ in range(4):
            moved = False
            for item in members:
                if not misses(item):
                    continue
                current = (misses(item), 0)
                for step in (-1, 1):
                    if abs(inner[item] + step - target[item]) >= .99:
                        continue
                    inner[item] += step
                    current = min(current, (misses(item), step), key=lambda x: (x[0], abs(x[1])))
                    inner[item] -= step
                if current[1]:
                    inner[item] += current[1]
                    moved = True
            if not moved:
                break
        base = _round_frames(median(precise[k] - inner[k] for k in members))
        best = min((0, -1, 1), key=lambda d: (max(abs(inner[k] + base + d - precise[k]) for k in members), abs(d)))
        for k in members:
            starts[k] = inner[k] + base + best
    return starts


def _numbered_cameras(rows):
    """{(camera, card, prefix): [(number, id)]} sorted; only numbers that are unique."""
    numbered = defaultdict(list)
    for key, row in rows.items():
        if row["kind"] != "video":
            continue
        match = re.fullmatch(r"(.*?)(\d+)(?:\.[^.]+)?", row["name"])
        if match:
            numbered[row["camera"], row.get("card"), match[1].casefold()].append((int(match[2]), key))
    result = {}
    for k, entries in numbered.items():
        count = Counter(n for n, _ in entries)
        result[k] = sorted(e for e in entries if count[e[0]] == 1)
    return result


def _plan_floating(groups, group_of, starts, rows, numbered, clocks=None):
    """Place unmatched single clips between their own camera's numbered neighbours.

    Returns ({group index: (host group index, start in `starts` coordinates)}, squeeze) where squeeze
    is (previous, next) when a clip belongs between two clips of one component
    that leave no room for it: the caller must split that component.
    """
    where = {}                                  # clip -> (group index, start) for placed clips
    for i, group in enumerate(groups):
        if len(group) > 1:
            for k in group:
                where[k] = i, starts[k]
    floating = {}
    for entries in numbered.values():
        singles = [(n, k) for n, k in entries if len(groups[group_of[k]]) == 1]
        for n, k in singles:
            lower = [(m, x) for m, x in entries if m < n and x in where]
            higher = [(m, x) for m, x in entries if m > n and x in where]
            if not lower or not higher:
                continue
            prev, nxt = lower[-1][1], higher[0][1]
            if where[prev][0] != where[nxt][0]:
                continue
            span = rows[k]["span"]
            prev_end = where[prev][1] + rows[prev]["span"]
            gap = where[nxt][1] - prev_end
            if gap < span:
                return {}, (prev, nxt)
            start = prev_end
            if clocks and k in clocks:
                # Nothing was heard for this clip, but its camera clock is known:
                # show it where it was shot, not glued to the clip before it.
                shift = [starts[m] - clocks[m] for m in groups[where[prev][0]] if m in clocks]
                if shift:
                    start = min(max(prev_end, round(clocks[k] + median(shift))), where[nxt][1] - span)
            floating[group_of[k]] = where[prev][0], start
            where[k] = where[prev][0], start
    return floating, None


def _source_order(rows, *, consecutive=True):
    numbered = defaultdict(list)
    for key, row in rows.items():
        if row["kind"] != "video":
            continue
        match = re.fullmatch(r"(.*?)(\d+)(?:\.[^.]+)?", row["name"])
        if match:
            numbered[row["camera"], row.get("card"), match[1].casefold()].append((int(match[2]), key))
    for entries in numbered.values():
        ordered = sorted(entries)
        count = defaultdict(int)
        for n, _ in ordered:
            count[n] += 1
        for (n, a), (m, b) in pairwise(ordered):
            if m > n and (not consecutive or m == n + 1) and count[n] == count[m] == 1:
                yield a, b


def _main_group(groups, group_of, anchor):
    if anchor is not None:
        return group_of[anchor]
    return max(range(len(groups)), key=lambda i: len(groups[i]), default=None)


def _camera_overlap(group, starts, rows):
    cameras = defaultdict(list)
    for item in group:
        row = rows[item]
        if row["kind"] == "video":
            cameras[row["camera"]].append((starts[item], item))
    for clips in cameras.values():
        for (start, a), (following, b) in pairwise(sorted(clips)):
            if following < start + rows[a]["span"] - RESIDUAL_EPSILON:
                return a, b
    return None


def _path_edges(a, b, neighbors):
    previous = {a: None}
    pending = deque([a])
    while b not in previous:
        current = pending.popleft()
        for peer in sorted(neighbors[current] - previous.keys()):
            previous[peer] = current
            pending.append(peer)
    while previous[b] is not None:
        parent = previous[b]
        yield tuple(sorted((b, parent)))
        b = parent


def _round_frames(offset):
    # A least-squares result infinitesimally below a half frame must behave
    # like the exact half frame (round-to-even, as elsewhere in TimeSync).
    doubled = round(offset * 2)
    return round(doubled / 2 if abs(offset * 2 - doubled) <= RESIDUAL_EPSILON else offset)


def _order_groups(groups, starts, predecessors, rows, clocks):
    """Apply source order first, using already trusted clocks as priority."""
    rank = {item: i for i, item in enumerate(rows)}
    clock_starts = {}
    priorities = {}
    for i, group in enumerate(groups):
        first = min(starts[item] for item in group)
        clock = [clocks[k] - (starts[k] - first) for k in group if k in clocks]
        if clock:
            clock_starts[i] = median(clock)
        priorities[i] = (not clock, clock_starts.get(i, 0), min(rank[k] for k in group), i)
    sorter = TopologicalSorter(predecessors)
    sorter.prepare()
    ready = []
    ordered = []
    while sorter.is_active():
        for i in sorter.get_ready():
            heappush(ready, priorities[i])
        i = heappop(ready)[-1]
        ordered.append(i)
        sorter.done(i)
    return ordered, clock_starts


def solve(rows, edges, fps, *, anchor=None, trusted_clocks=None, pack_source_order=True, clock_only=()):
    """Return a nonnegative frame layout, independent of capture-time guesses.

    Rows contain id, kind, camera, span (positive integer frames) and name.
    An optional card identity disambiguates numbering within a camera.
    trusted_clocks maps IDs to already validated common-clock seconds and
    only orders components. An AudioEdge must already pass the source method's
    verifier. repeat_checked attests a separate existing repetition gate;
    strong-single never infers that attestation from a score.
    Set pack_source_order=False when the caller places components separately
    and can preserve unresolved clips between members of a matched component.
    """
    rows = tuple(rows)
    by_id = {row["id"]: row for row in rows}
    fps = Fraction(fps)
    if (len(rows) != len(by_id) or fps <= 0 or
            any(type(row["span"]) is not int or row["span"] <= 0 for row in rows)):
        raise ValueError("Expected unique source IDs, positive frame spans and a positive frame rate")
    if anchor is not None and anchor not in by_id:
        raise ValueError("Anchor is not an input source")
    clocks = {k: float(seconds) * float(fps) for k, seconds in (trusted_clocks or {}).items()
              if k in by_id and isfinite(seconds)}
    dropped = []
    pairs = _merge(by_id, edges, fps, dropped)
    source_order = tuple(_source_order(by_id))
    numbered_cameras = _numbered_cameras(by_id)
    component_order = tuple(_source_order(by_id, consecutive=False))

    def discard(keys, reason):
        key = min(keys, key=lambda k: (pairs[k].weight, k))
        pair = pairs.pop(key)
        dropped.append(DroppedEdge(*key, reason, pair.observations))

    while True:
        corroborated, inconsistent = _triangles(pairs)
        if inconsistent:
            ranked = min(inconsistent, key=lambda key: (-inconsistent[key], corroborated[key]))
            votes = inconsistent[ranked], corroborated[ranked]
            discard((key for key in inconsistent if (inconsistent[key], corroborated[key]) == votes),
                    "inconsistent_triangle")
            continue
        active = {key: pair for key, pair in pairs.items() if key in corroborated or pair.strong}
        groups, neighbors = _components(by_id, active)
        group_of = {item: i for i, group in enumerate(groups) for item in group}
        grouped = defaultdict(list)
        for pair in active.values():
            grouped[group_of[pair.a]].append(pair)
        precise = {}
        for i, group in enumerate(groups):
            precise.update(_solve_group(group, grouped[i], anchor, {k: r['kind'] for k, r in by_id.items()}))
        starts = _round_along_tree(groups, active, precise, by_id, anchor, fps)
        residuals = {}
        placed_residuals = {}
        excessive = set()
        for key, pair in active.items():
            a, b = key
            residuals[key] = abs(precise[b] - precise[a] - float(pair.offset_frames))
            placed_residuals[key] = abs(starts[b] - starts[a] - pair.offset_frames)
            if residuals[key] > 1 + RESIDUAL_EPSILON or placed_residuals[key] > 1:
                excessive.add(key)
        if excessive:
            discard(excessive, "residual_exceeds_frame")
            continue
        no_overlap = {key for key in active for a, b in (key,)
                      if min(starts[a] + by_id[a]["span"], starts[b] + by_id[b]["span"])
                      <= max(starts[a], starts[b])}
        if no_overlap:
            discard(no_overlap, "no_picture_overlap")
            continue
        overlap = next((bad for group in groups
                        if (bad := _camera_overlap(group, precise, by_id)
                            or _camera_overlap(group, starts, by_id))), None)
        if overlap:
            discard(_path_edges(*overlap, neighbors), "camera_overlap")
            continue
        reversed_pair = None
        for a, b in source_order:
            if group_of[a] == group_of[b] and starts[a] > starts[b]:
                reversed_pair = a, b
                break
        if reversed_pair:
            discard(_path_edges(*reversed_pair, neighbors), "camera_source_order")
            continue
        main = _main_group(groups, group_of, anchor)
        floating, squeeze = ({}, None)
        if pack_source_order:
            floating, squeeze = _plan_floating(groups, group_of, starts, by_id, numbered_cameras, clocks)
        if squeeze:
            # No room between the neighbours: split the weakest link between them so
            # the lone clip can sit between the two halves (numbering is a hard rule).
            discard(_path_edges(*squeeze, neighbors), "camera_source_order")
            continue
        clock_placements = _place_by_clock(groups, starts, by_id, clocks, floating, clock_only) if clock_only else {}
        predecessors = {i: set() for i in range(len(groups))}
        source_links = defaultdict(list)
        for a, b in component_order if pack_source_order else ():
            ga, gb = group_of[a], group_of[b]
            if ga != gb and ga not in floating and gb not in floating:
                predecessors[gb].add(ga)
                source_links[ga, gb].append((a, b))
        deferred = []
        split = None
        while True:
            try:
                ordered, clock_starts = _order_groups(groups, starts, predecessors, by_id, clocks)
                break
            except CycleError as error:
                cycle = error.args[1]
            removable = [i for i in set(cycle) if i != main and grouped[i]]
            if removable:
                split = min(removable, key=lambda i: (
                    len(groups[i]), sum(pair.weight for pair in grouped[i]), groups[i]))
                break
            # A singleton between two takes of the same protected component
            # cannot satisfy both boundaries once that component is indivisible.
            # Keep the later continuity constraint and disclose the deferred one.
            a, b = next((a, b) for a, b in pairwise(cycle) if b == main)
            predecessors[b].remove(a)
            deferred.extend(source_links[a, b])
        if split is not None:
            for pair in grouped[split]:
                del pairs[pair.key]
                dropped.append(DroppedEdge(*pair.key, "component_source_order_cycle", pair.observations))
            continue
        break

    ordered = [i for i in ordered if i not in floating]
    guests = defaultdict(list)
    for i, (host, start) in floating.items():
        guests[host].append((groups[i][0], start))
    positions, components, membership = {}, [], {}
    cursor = 0
    for i in ordered:
        group = groups[i]
        start = min([starts[item] for item in group] + [at for _, at in guests[i]])
        for item in group:
            positions[item] = cursor + starts[item] - start
            membership[item] = len(components)
        end = max([positions[item] + by_id[item]["span"] for item in group] +
                  [cursor + at - start + by_id[item]["span"] for item, at in guests[i]])
        components.append(Component(group, cursor, end, i in clock_starts))
        cursor = end
    for i, (host, start) in sorted(floating.items(), key=lambda e: e[1][1]):
        item = groups[i][0]
        base = min(starts[k] for k in groups[host])
        origin = positions[groups[host][0]] - (starts[groups[host][0]] - base)
        positions[item] = origin + start - base
        membership[item] = len(components)
        components.append(Component(groups[i], positions[item], positions[item] + by_id[item]["span"], True))
    main_component = membership[groups[main][0]] if main is not None else None
    used = tuple(UsedEdge(pair, "corroborated" if key in corroborated else "strong-single",
                         residuals[key], placed_residuals[key])
                 for key, pair in active.items())
    dropped.extend(DroppedEdge(*key, "insufficient_independent_evidence", pair.observations)
                   for key, pair in pairs.items() if key not in active)
    return Solution(positions, membership, tuple(components), main_component, used, tuple(dropped), tuple(deferred), clock_placements)


def _place_by_clock(groups, starts, rows, clocks, floating, clock_only):
    """Place silent comparisons against clocked neighbors without adding audio edges."""
    hosted = defaultdict(list)
    for index, (host, at) in floating.items():
        hosted[host].append((groups[index][0], at))
    hosts = {i: median(starts[k] - clocks[k] for k in group if k in clocks)
             for i, group in enumerate(groups) if i not in floating and any(k in clocks for k in group)}
    placed = {}
    for i, group in enumerate(groups):
        if len(group) != 1 or group[0] not in clock_only or i not in hosts or i in hosted:
            continue
        item = group[0]
        span, camera = rows[item]["span"], rows[item]["camera"]
        choices = []
        for host, shift in hosts.items():
            if host == i:
                continue
            at = round(clocks[item] + shift)
            overlap = 0
            for k, start in [(k, starts[k]) for k in groups[host]] + hosted.get(host, []):
                shared = min(at + span, start + rows[k]["span"]) - max(at, start)
                if shared <= 0:
                    continue
                if rows[k]["camera"] == camera:
                    break
                if k in clocks and rows[k]["kind"] == "video":
                    overlap = max(overlap, shared)
            else:
                if overlap:
                    choices.append((overlap, host, at))
        if choices:
            _, host, at = max(choices)
            floating[i] = host, at
            hosted[host].append((item, at))
            del hosts[i]
            placed[item] = groups[host][0]
    return placed
