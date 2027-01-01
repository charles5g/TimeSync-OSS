"""Nominate bounded full-source comparisons for long folder takes."""
from collections import defaultdict

from export.chronology import source_key
from .manual_sync import MAX_ITEMS, TICKS_PER_SECOND, plan_sync

MIN_ANCHOR_SECONDS = 600
CLOCK_MARGIN = 90 * TICKS_PER_SECOND
MAX_ANCHORS = 2


def nominate(rows, fps, diagnostics):
    # An earlier comparable take makes a better reference than a slightly
    # longer take that starts mid-event. Metadata only selects comparisons.
    eligible = [r for r in rows if r["kind"] == "video" and r["info"].get("audio")
                and r["capture"] is not None and not r["trim_seconds"] and not r["disabled"]]
    anchors = [r for r in eligible if r["span"] / fps >= MIN_ANCHOR_SECONDS]
    starts = {r["id"]: r["start"] for r in eligible}
    ends = {r["id"]: r["start"] + round(r["span"] * TICKS_PER_SECOND / fps) for r in eligible}
    matches = []
    searched = set()
    for _ in range(MAX_ANCHORS):
        if not anchors:
            break
        longest = max(r["span"] for r in anchors)
        anchor = min((r for r in anchors if 5 * r["span"] >= 4 * longest),
                     key=lambda r: (r["start"], r["id"]))
        first, last = starts[anchor["id"]], ends[anchor["id"]]
        anchors = [r for r in anchors if ends[r["id"]] <= first or starts[r["id"]] >= last]
        candidates = [r for r in eligible if r["lane"] != anchor["lane"]
                      and r["id"] not in searched
                      and ends[r["id"]] > first - CLOCK_MARGIN
                      and starts[r["id"]] < last + CLOCK_MARGIN]
        candidates.sort(key=lambda r: (max(0, first - ends[r["id"]], starts[r["id"]] - last),
                                       r["start"], r["id"]))
        selected = candidates[:MAX_ITEMS - 1]
        diagnostics["excluded"] += len(candidates) - len(selected)
        if not selected:
            continue
        result = plan_sync(dict(version=2, source=dict(scope="project",
                           items=[r["seed"] for r in (anchor, *selected)]),
                           referenceId=anchor["id"]))["execution"]
        diagnostics["searched"] += len(selected)
        for name, seconds in result["timingsSeconds"].items():
            diagnostics["seconds"][name] += seconds
        diagnostics["attempts"].append(dict(referenceId=anchor["id"],
                                            matches=result["matches"], unknown=result["unknown"]))
        matches.extend(result["matches"])
        searched.update(m["itemId"] for m in result["matches"])
    return matches


def aligned_sequences(rows, proposals, frame):
    """A source-order-compatible, gap-preserving sequence per reference."""
    by_id = {row["id"]: row for row in rows}
    by_anchor = defaultdict(list)
    for match in proposals:
        by_anchor[match["referenceId"]].append(match)
    for anchor, candidates in by_anchor.items():
        reference = by_id[anchor]
        on_lane = defaultdict(list)
        for match in candidates:
            row = by_id[match["itemId"]]
            start = frame(int(match["relativeStartTicks"]))
            if min(reference["span"], start + row["span"]) <= max(0,start):
                continue
            on_lane[row["lane"]].append((row,start,match))
        selected = []
        for lane in on_lane.values():
            accepted = []
            for row,start,match in sorted(lane,key=lambda entry:source_key(entry[0])):
                if accepted and start < accepted[-1][1] + accepted[-1][0]["span"]:
                    if match["score"] <= accepted[-1][2]["score"]:
                        continue
                    if len(accepted)>1 and start < accepted[-2][1]+accepted[-2][0]["span"]:
                        continue
                    accepted.pop()
                accepted.append((row,start,match))
            selected.extend(accepted)
        if selected:
            yield reference,selected


def place_in_chronology(blocks, reference, entries):
    """Replace standalone clips with a continuous group at measured offsets.

    The prefix through the last existing overlap is fixed in absolute time.
    Unknown clips stay serial; they cannot cut a confirmed continuous take.
    """
    last_overlap = max((i for i, (_, parts) in enumerate(blocks) if len(parts) > 1), default=-1)
    standalone = {}
    for index, (length, parts) in enumerate(blocks):
        if index > last_overlap and len(parts) == 1:
            row, source, mute = parts[0]
            if not source and length == row["span"]:
                standalone[row["id"]] = (index, mute)
    if reference["id"] not in standalone:
        return blocks, []
    selected = [(row, offset, match) for row, offset, match in entries
                if row["id"] in standalone]
    if not selected:
        return blocks, []

    rows = [(reference, 0, standalone[reference["id"]][1])]
    rows.extend((row, offset, True) for row, offset, _ in selected)
    ends = {edge for row, start, _ in rows for edge in (start, start + row["span"])}
    ordered = sorted(ends)
    group = []
    for left, right in zip(ordered, ordered[1:]):
        parts = [(row, left - start, mute) for row, start, mute in rows
                 if start <= left < start + row["span"]]
        if not parts:
            raise ValueError("Confirmed picture group has an uncovered interval")
        group.append((right - left, parts))
    moved = {standalone[row["id"]][0] for row, _, _ in rows}
    at = min(moved)
    before = [block for i, block in enumerate(blocks[:at]) if i not in moved]
    after = [block for i, block in enumerate(blocks) if i >= at and i not in moved]
    return [*before, *group, *after], selected
