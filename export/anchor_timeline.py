"""Anchor-recorder evidence for the folder graph.

The recorder is one node of the ordinary folder flow: this module only
produces its edges (recorder<->camera, camera<->camera where the recorder says
they overlap) and a receipt. Placement, sections and ordering stay with the
folder graph.
"""
from engine import anchor_recorder as AR
from engine.manual_sync import TICKS_PER_SECOND


def prepare(rows, anchor, fps, *, progress=None):
    """Locate every camera clip on the recorder. Returns (results, edges, info)."""
    clips = [r for r in rows if r["kind"] == "video"]
    searchable = [r for r in clips if r["info"].get("audio")]
    results, stats = AR.locate_all(anchor, searchable, fps, anchor_capture=anchor.get("capture"),
                                   progress=progress)
    for r in clips:
        results.setdefault(r["id"], AR.ClipResult(r["id"], "no_audio", reason="no_camera_audio"))
    camera_edges, pairs = AR.camera_edges(clips, results, fps, base=len(searchable), progress=progress)
    anchor_edges = [results[c["id"]].edge(anchor["id"]) for c in clips if results[c["id"]].status == "placed"]
    info = dict(units=len(searchable) + pairs, cameraPairsTried=pairs, stats=stats)
    return results, [*anchor_edges, *camera_edges], info


def receipt(anchor, clips, results, solution, fps, info):
    """Per-clip outcome after the shared graph solve."""
    main = solution.component_by_item.get(anchor["id"])
    grades = {(u.pair.a, u.pair.b): u.grade for u in solution.used}
    placed, unplaced = [], []
    for r in clips:
        res = results[r["id"]]
        row = dict(id=r["id"], path=str(r["path"]), name=r["name"], camera=r["camera"], search=res.mode,
                   reason=res.reason, ncc=round(res.ncc, 4), windows=res.windows,
                   residualMs=round(res.residual_ms, 3), driftPpm=round(res.drift_ppm, 1),
                   grade=grades.get(tuple(sorted((anchor["id"], r["id"])))))
        if res.status == "placed":
            row["offsetSeconds"] = round(res.offset_ticks / TICKS_PER_SECOND, 6)
        if r["id"] in solution.positions and solution.component_by_item.get(r["id"]) == main:
            row["startFrame"] = solution.positions[r["id"]] - solution.positions[anchor["id"]]
            placed.append(row)
        else:
            unplaced.append(row)
    stats = info["stats"]
    return dict(anchorId=anchor["id"], anchorPath=str(anchor["path"]), anchorFrames=anchor["span"],
                clipsPlaced=len(placed), clipsUnplaced=len(unplaced), cameraPairsTried=info["cameraPairsTried"],
                placed=placed, unplaced=unplaced,
                decoded=dict(recorderSeconds=round(stats.recorder_seconds_decoded, 3),
                             cameraSeconds=round(stats.camera_seconds_decoded, 3),
                             windowedSearches=stats.windowed_searches, fullSearches=stats.full_searches))
