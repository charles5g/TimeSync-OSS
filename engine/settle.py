"""Lay synced groups out on one timeline: every camera in shooting order, never over itself.

Sound fixes how clips sit inside a group. How groups follow each other comes
from the clocks, or from the order on the input timeline where a clip has none.
One camera cannot film two things at once, so a group moves as a whole until
none of its clips lands on another clip of the same camera.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import heapq

ROUNDING = 2          # frames two measurements of one camera may disagree by
CLOCK_SLACK = 1.      # seconds; a clip counts as over before another starts only beyond this


def join_cuts(clips, groups):
    """Pieces cut from one file keep the spacing they were filmed with.

    clips: id -> dict(file, kind, camera, span, ip, ...); groups: [{id: frame}] (two or more clips each).
    Returns the groups, now including pieces nobody measured whose file was placed.
    """
    groups = [dict(g) for g in groups]
    home = {k: g for g in groups for k in g}
    files = defaultdict(list)
    for k, c in clips.items():
        files[c["file"]].append(k)
    for keys in files.values():
        keys.sort(key=lambda k: (clips[k]["ip"], k))
        lead = next((k for k in keys if k in home), None)
        if lead is None or len(keys) < 2:
            continue
        for k in keys:
            if k == lead:
                continue
            group = home[lead]
            want = group[lead] + clips[k]["ip"] - clips[lead]["ip"]
            other = home.get(k)
            if other is group:
                if abs(group[k] - want) <= ROUNDING:
                    group[k] = want
                continue
            moved = {i: v + want - other[k] for i, v in other.items()} if other else {k: want}
            if any(_clash(clips, i, v, j, w) for i, v in moved.items() for j, w in group.items()):
                continue                      # the same piece used twice, or sound that disagrees
            group.update(moved)
            for i in moved:
                home[i] = group
            if other:
                other.clear()
    return [g for g in groups if g]


def _clash(clips, a, at, b, bt):
    x, y = clips[a], clips[b]
    return (x["kind"], x["camera"]) == (y["kind"], y["camera"]) and \
        min(at + x["span"], bt + y["span"]) - max(at, bt) > ROUNDING


def settle(clips, groups, fps):
    """id -> start frame. clips: id -> dict(kind, camera, span, start, clock (seconds or None)); groups: rigid [{id: frame}].
    A sound without its own picture goes where its group goes, or stays put; it never pushes a camera."""
    if not groups:                                       # nothing learned: the timeline stays as it was
        return {k: c["start"] for k, c in clips.items()}
    grouped = {k for g in groups for k in g}
    blocks = []
    for g in [*groups, *({k: 0} for k in clips if k not in grouped)]:
        g = dict(g)
        last = {}
        for k in sorted(g, key=lambda k: (g[k], k)):     # a frame of rounding is not worth a second track
            camera = clips[k]["camera"]
            if 0 < last.get(camera, g[k]) - g[k] <= ROUNDING:
                g[k] = last[camera]
            last[camera] = max(last.get(camera, g[k]), g[k] + clips[k]["span"])
        low = min(g.values())
        blocks.append({k: v - low for k, v in g.items()})
    block_of = {k: n for n, g in enumerate(blocks) for k in g}

    cameras = defaultdict(list)
    for k, c in clips.items():
        if c["kind"] == "video":
            cameras[c["camera"]].append(k)
    empty = _emptiness(clips.values())
    before = defaultdict(list)                           # clip -> [(clip it follows, empty frames between)]
    first = set()
    ends = {}                                            # camera -> clips with a clock, by when they stopped
    for camera, keys in cameras.items():
        timed = all(clips[k]["clock"] is not None for k in keys)
        keys.sort(key=lambda k: (clips[k]["clock"] if timed else clips[k]["start"], clips[k]["start"], k))
        first.add(keys[0])
        for a, b in zip(keys, keys[1:]):
            before[b].append((a, empty(a, b, clips)))
        stops = sorted((clips[k]["clock"] + float(clips[k]["span"] / fps), k) for k in keys if clips[k]["clock"] is not None)
        ends[camera] = ([s for s, _ in stops], [k for _, k in stops])
    for k, c in clips.items():
        if c["clock"] is None or c["kind"] != "video":
            continue
        for camera, (stops, keys) in ends.items():
            n = bisect_right(stops, c["clock"] - CLOCK_SLACK)
            if camera != c["camera"] and n:
                before[k].append((keys[n - 1], empty(keys[n - 1], k, clips)))

    origin = min((c["start"] for c in clips.values()), default=0)
    lower, rank, waits, frees = [], [], [], defaultdict(set)
    clocked = all(clips[k]["clock"] is not None for keys in cameras.values() for k in keys)
    for n, g in enumerate(blocks):
        seen = [k for k in g if clips[k]["kind"] == "video"]
        anchors = [clips[k]["start"] for k in seen if k in first and clips[k]["clock"] is None] \
            or [clips[k]["start"] for k in g if not seen]
        lower.append(min(anchors) if anchors else origin)
        rank.append((min(clips[k]["clock"] if clocked else clips[k]["start"] for k in seen or g) if seen or not clocked else float("inf"), n))
        need = {block_of[p] for k in g for p, _ in before[k]} - {n}
        waits.append(need)
        for m in need:
            frees[m].add(n)

    exact = _earliest(blocks, block_of, before, clips, lower, rank)
    if exact is not None:
        return {k: exact[n] + v for n, g in enumerate(blocks) for k, v in g.items()}
    at, taken = {}, {camera: ([], []) for camera in cameras}
    ready = [rank[n] for n in range(len(blocks)) if not waits[n]]
    heapq.heapify(ready)
    everyone = sorted(rank)
    done, cursor = set(), 0
    while len(done) < len(blocks):
        if ready:
            n = heapq.heappop(ready)[1]
        else:                                            # orders that contradict each other: earliest goes first
            while everyone[cursor][1] in done:
                cursor += 1
            n = everyone[cursor][1]
        if n in done:
            continue
        done.add(n)
        g = blocks[n]
        seen = [k for k in g if clips[k]["kind"] == "video"]
        x = max([lower[n], *(at[p] + clips[p]["span"] + gap - v for k, v in g.items()
                             for p, gap in before[k] if p in at)])
        moved = True
        while moved:
            moved = False
            for k in seen:
                v = g[k]
                stop = _blocked(taken[clips[k]["camera"]], x + v, x + v + clips[k]["span"])
                if stop is not None:
                    x, moved = stop - v, True
        for k, v in g.items():
            at[k] = x + v
        for k in seen:
            v = g[k]
            _take(taken[clips[k]["camera"]], x + v, x + v + clips[k]["span"])
        for m in frees[n]:
            waits[m].discard(n)
            if not waits[m] and m not in done:
                heapq.heappush(ready, rank[m])
    return at


def _earliest(blocks, block_of, before, clips, lower, rank):
    """Earliest start of every block with all orders kept, or None if some of them contradict each other."""
    rules = {}
    for k, wanted in before.items():
        n = block_of[k]
        for p, gap in wanted:
            m = block_of[p]
            apart = blocks[m][p] + clips[p]["span"] + gap - blocks[n][k]
            if m == n:                                   # sound already settled these two
                continue
            rules[m, n] = max(rules.get((m, n), apart), apart)
    rules = sorted((rank[m], rank[n], m, n, apart) for (m, n), apart in rules.items())
    x = list(lower)
    for _ in range(min(len(blocks), 200) + 1):
        moved = False
        for _, _, m, n, apart in rules:
            if x[m] + apart > x[n]:
                x[n], moved = x[m] + apart, True
        if not moved:
            return x
    return None


def _emptiness(clips):
    """Frames of the input timeline with nothing on any track, between one clip's end and another's start."""
    starts, stops, bare = [], [], [0]
    for s, e in sorted((c["start"], c["start"] + c["span"]) for c in clips):
        if stops and s <= stops[-1]:
            stops[-1] = max(stops[-1], e)
            continue
        if stops:
            bare.append(bare[-1] + s - stops[-1])
        starts.append(s)
        stops.append(e)

    def between(a, b, clips):
        end, start = clips[a]["start"] + clips[a]["span"], clips[b]["start"]
        if start <= end:
            return 0
        return bare[bisect_right(starts, start) - 1] - bare[bisect_left(stops, end)]
    return between


def _blocked(track, start, stop):
    """Where the first stretch in the way ends, else None."""
    n = bisect_right(track[1], start)
    return track[1][n] if n < len(track[0]) and track[0][n] < stop else None


def _take(track, start, stop):
    starts, stops = track
    lo, hi = bisect_left(stops, start), bisect_right(starts, stop)
    if lo < hi:
        start, stop = min(start, starts[lo]), max(stop, stops[hi - 1])
    starts[lo:hi], stops[lo:hi] = [start], [stop]
