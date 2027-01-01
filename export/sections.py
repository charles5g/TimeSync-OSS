"""Cut one finished main sequence into stretches of the day, wherever every camera rested together.

Every rest of a minute or more is listed with its length: the panel joins the short ones, so another
threshold, a merge or a split never needs the sound again.
"""

MAX_SECTIONS = 400


def time_sections(clips, clocks, fps, gap_seconds=60):
    """[dict(startFrame, endFrame, clips, unclocked, rest, first, last)] in timeline order; [] when nothing can be cut.

    clips: (id, first frame, frame after the last) of every picture on the main sequence.
    clocks: id -> seconds on one shared clock, for the clips whose clock is known.
    A cut lies between two clips where no picture runs, and only where the clocks on both sides
    are at least `gap_seconds` apart. Clips tied by sound overlap or were filmed in one go, so none
    are parted. A clip without a clock stays with its neighbours.
    """
    rows = sorted(clips, key=lambda c: (c[1], c[2], str(c[0])))
    seconds = lambda c: float((c[2] - c[1]) / fps)
    spans = [(clocks[c[0]], clocks[c[0]] + seconds(c)) if clocks.get(c[0]) is not None else None for c in rows]
    later = [None] * (len(rows) + 1)                     # earliest clock from here on
    for n in range(len(rows) - 1, -1, -1):
        known = [v for v in (later[n + 1], spans[n] and spans[n][0]) if v is not None]
        later[n] = min(known) if known else None
    cuts, stop, last = [0], None, None
    for n, row in enumerate(rows):
        # Clips without a clock between the two sides go with the side before.
        if n and last is not None and spans[n] and later[n] - last >= gap_seconds and row[1] >= stop:
            cuts.append(n)
        stop = max(row[2], stop or 0)
        if spans[n]:
            last = max(spans[n][1], last if last is not None else spans[n][1])
    if len(cuts) < 2:
        return []
    rest = lambda n: round(later[n] - max(s[1] for s in spans[:n] if s), 3) if n else None
    if len(cuts) > MAX_SECTIONS:                         # keep the longest rests
        cuts = [0, *sorted(sorted(cuts[1:], key=rest)[-(MAX_SECTIONS - 1):])]
    out = []
    for a, b in zip(cuts, [*cuts[1:], len(rows)]):
        known = [s for s in spans[a:b] if s]
        out.append(dict(startFrame=rows[a][1], endFrame=max(c[2] for c in rows[a:b]), clips=b - a,
                        unclocked=b - a - len(known), rest=rest(a),
                        first=round(min(s[0] for s in known), 3) if known else None,
                        last=round(max(s[1] for s in known), 3) if known else None))
    return out
