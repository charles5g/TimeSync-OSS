"""Adapt the folder's verified clip matches to graph edges and XML blocks."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import combinations
from statistics import median
from time import monotonic
import subprocess

from .graph_solve import AudioEdge, Pair, TICKS_PER_SECOND, solve
from .joint_clock import globally_unique
from .landmark_pairs import source_match, verify
from .manual_sync import MAX_ITEMS, Unavailable
from .timeline_graph import fullspan_matches, refine_project_match
from .recorder_locator import read_audio


def as_audio_edge(match, rows, fps):
    a,b=match.get("referenceId"),match.get("itemId")
    if (a not in rows or b not in rows or rows[a]["kind"]!="video" or rows[b]["kind"]!="video"
            or match.get("bridgeId")):
        return None
    details=match.get("waveformEvidence",{})
    mode=details.get("mode")
    if mode not in (None,"project_window_ncc","channel_partitioned","channel_windows"):
        return None
    method=(match.get("evidenceMethod","timeline") if mode is None else
            mode if mode in ("channel_partitioned","channel_windows") else "project")
    ranges=(details.get("refinedItemRanges") if mode=="project_window_ncc"
            else match.get("verifiedItemRanges"))
    if not ranges:
        return None
    if mode == "channel_windows":
        try:
            windows=details["matchedWindows"]
            if (details.get("discoveryReferenceId")!=a or details.get("discoveryItemId")!=b
                    or len(windows)!=int(match["validWindows"]) or len(windows)<3):
                return None
            ta=int(rows[a].get("seed",{}).get("inPoint") or 0)
            tb=int(rows[b].get("seed",{}).get("inPoint") or 0)
            offset=int(match["relativeStartTicks"])
            ra=[]; rb=[]; residuals=[]; scores=[]
            for window in windows:
                ar=[int(v)-ta for v in window["reference"]]; br=[int(v)-tb for v in window["item"]]
                score=float(window["score"])
                if (len(ar)!=2 or len(br)!=2 or ar[0]<0 or br[0]<0
                        or ar[1]-ar[0]!=TICKS_PER_SECOND or br[1]-br[0]!=TICKS_PER_SECOND
                        or ar[1]>rows[a]["span"]*TICKS_PER_SECOND/fps
                        or br[1]>rows[b]["span"]*TICKS_PER_SECOND/fps
                        or not .22<=score<=1):return None
                residuals.append(abs((ar[0]-br[0])-offset)*1000/TICKS_PER_SECOND)
                ra.append(ar);rb.append(br);scores.append(score)
            for blocks in (sorted(ra),sorted(rb)):
                if any(x[1]>y[0] for x,y in zip(blocks,blocks[1:])):return None
            residual=max(residuals)
            if residual>5:return None
            lag=offset/TICKS_PER_SECOND
            overlap=min(float(rows[a]["span"]/fps),lag+float(rows[b]["span"]/fps))-max(0.,lag)
            return AudioEdge(a,b,offset,tuple(tuple(x) for x in sorted(rb)),
                             min(scores),len(windows),"channel_windows",True,residual,overlap,
                             (("referenceChannel",details["referenceChannel"]),
                              ("itemChannel",details["itemChannel"])))
        except (KeyError,TypeError,ValueError,OverflowError):return None
    if mode == "channel_partitioned":
        discovery, holdout = details.get("discoveryWindows",0), details.get("holdoutWindows",0)
        try:
            ordered = sorted((int(lo),int(hi)) for lo,hi in ranges)
            duration = rows[b]["span"] * TICKS_PER_SECOND / fps
            if (discovery < 2 or holdout < 2 or discovery+holdout != len(ordered)
                    or int(match["validWindows"]) != len(ordered)
                    or any(lo < 0 or hi <= lo or hi > duration for lo,hi in ordered)
                    or any(left[1] > right[0] for left,right in zip(ordered,ordered[1:]))):
                return None
        except (TypeError, ValueError):
            return None
    shortest=min(rows[a]["span"],rows[b]["span"])/fps
    longest=max(rows[a]["span"],rows[b]["span"])/fps
    repeat_checked=(method=="timeline" and longest<=120 or
                    method=="channel_partitioned" and details.get("discoveryWindows",0)>=2
                    and details.get("holdoutWindows",0)>=2)
    if repeat_checked and longest<=20 and shortest>=6:
        method="short_full_waveform"
    coarse=details.get("coarseWindows",0)
    competing=details.get("competingWindows",float("inf"))
    score=float(match["score"])
    if (mode=="project_window_ncc" and coarse>=3 and coarse>1.5*competing
            and details.get("refinedSpanMs",float("inf"))<=120):
        method="unique_project_waveform"
        repeat_checked=True
    return AudioEdge(a,b,int(match["relativeStartTicks"]),tuple((int(lo),int(hi)) for lo,hi in ranges),
                     score,int(match["validWindows"]),method,repeat_checked)


def _close_triangles(rows, evidence, fps, open_pairs, budget=12, *, introduced=None):
    """Nominate missing edges from sound-derived paths; independently verify PCM."""
    direct=defaultdict(list)
    for e in evidence:
        direct[tuple(sorted((e.a,e.b)))].append(e)
    neighbors=defaultdict(dict)
    for (a,b),observations in direct.items():
        offsets=[e.offset_ticks if e.a==a else -e.offset_ticks for e in observations]
        if max(offsets)-min(offsets) > TICKS_PER_SECOND/(2*fps):
            continue
        if max(e.ncc for e in observations)<.33 and (introduced is None or (a,b) not in introduced):
            continue
        offset=median(offsets)/TICKS_PER_SECOND
        weight=max(e.windows*e.ncc for e in observations)
        neighbors[a][b]=offset,weight
        neighbors[b][a]=-offset,weight
    proposals={}
    for hub, peers in neighbors.items():
        # Edges with the strongest measured support supply the bounded search.
        nearby=sorted(peers,key=lambda k:(-peers[k][1],k))[:16]
        for a,b in combinations(sorted(nearby),2):
            if (a,b) in direct or rows[a]["camera"]==rows[b]["camera"]:
                continue
            sides={tuple(sorted((hub,a))),tuple(sorted((hub,b)))}
            if not sides & open_pairs or introduced is not None and not sides & introduced:
                continue
            offset=peers[b][0]-peers[a][0]
            overlap=min(float(rows[a]["span"]/fps),offset+float(rows[b]["span"]/fps))-max(0,offset)
            if overlap < 6:
                continue
            proposal=(min(peers[a][1],peers[b][1]),offset)
            if (a,b) not in proposals or proposal[0]>proposals[a,b][0]:
                proposals[a,b]=proposal

    def compare(entry):
        (a,b),(_,offset)=entry
        ra,rb=rows[a],rows[b]
        ia,ib=max(0,round(offset)-1),max(0,round(-offset)-1)
        length=min(55,float(ra["span"]/fps)-ia,float(rb["span"]/fps)-ib)
        try:
            x=read_audio(ra,ra["trim_seconds"]+ia,length)
            y=read_audio(rb,rb["trim_seconds"]+ib,length)
        except (OSError, subprocess.SubprocessError, Unavailable):
            return None
        if x is None or y is None:
            return None
        match=verify(x,y,offset-ia+ib)
        if match is None:
            return None
        emitted=source_match(dict(origin_id=a,window_offset=ia),
                             dict(origin_id=b,window_offset=ib),match)
        if abs(int(emitted["relativeStartTicks"])-offset*TICKS_PER_SECOND)*fps > TICKS_PER_SECOND:
            return None
        emitted["evidenceMethod"]="triangle_holdout"
        return as_audio_edge(emitted,rows,fps)

    picked=sorted(proposals.items(),key=lambda e:(-e[1][0],e[0]))[:budget]
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [edge for edge in pool.map(compare,picked) if edge is not None]


# Both limits apply across all sections. Audio-seconds account for the FFT and
# decoding cost of long takes before scheduling any work.
FULLSPAN_PAIRS = 320
FULLSPAN_AUDIO_SECONDS = 24000
FULLSPAN_MARGIN = 600


def _fullspan_proposals(rows, solution, fps, clocks):
    used = {edge.pair.key for edge in solution.used}
    aligned = {key for pair in used for key in pair}
    open_pairs = {tuple(sorted((edge.a, edge.b))) for edge in solution.dropped
                  if edge.reason == "insufficient_independent_evidence"}
    conflicts = {tuple(sorted((edge.a, edge.b))) for edge in solution.dropped
                 if edge.reason != "insufficient_independent_evidence"}
    eligible = sorted((r for r in rows if r["kind"] == "video" and r["info"].get("audio")
                       and not r["disabled"] and r["span"] >= 20*fps), key=lambda r:r["id"])
    for a, b in combinations(eligible, 2):
        ak, bk = a["id"], b["id"]
        pair = ak, bk
        if a["camera"] == b["camera"] or a["path"] == b["path"] or pair in used or pair in conflicts:
            continue
        if ak in clocks and bk in clocks:
            at, bt = clocks[ak], clocks[bk]
        elif a["capture"] is not None and b["capture"] is not None:
            at = a["capture"] + a["trim_seconds"]
            bt = b["capture"] + b["trim_seconds"]
        else:
            continue
        la, lb = float(a["span"]/fps), float(b["span"]/fps)
        overlap = min(at+la, bt+lb)-max(at,bt)
        if overlap < -FULLSPAN_MARGIN:
            continue
        # A previously verified excerpt gets first claim on the budget. For
        # novel pairs, prefer overlapping clocks and clips with no usable edge.
        rank = (pair not in open_pairs, max(0., 20.-overlap),
                (ak in aligned)+(bk in aligned), abs(at-bt), pair)
        if la < lb:
            ak, bk = bk, ak
        yield rank, ak, bk, la+lb


def _expand_fullspan(rows, solution, fps, clocks, budget, diagnostics):
    started = monotonic()
    by_id = {r["id"]: r for r in rows}
    batches = defaultdict(list)
    audio_seconds = budget["audioSeconds"]
    if budget["pairs"] and budget["audioSeconds"] >= 40:
        for _, a, b, seconds in sorted(_fullspan_proposals(rows, solution, fps, clocks)):
            if budget["pairs"] == 0:
                break
            if seconds > budget["audioSeconds"] or len(batches[a]) >= MAX_ITEMS-1:
                continue
            budget["pairs"] -= 1
            budget["audioSeconds"] -= seconds
            batches[a].append(by_id[b])
    diagnostics["searched"] = sum(map(len, batches.values()))
    diagnostics["plannedAudioSeconds"] = round(audio_seconds-budget["audioSeconds"], 3)
    diagnostics["acceptedObservations"] = 0
    diagnostics["refinementRejected"] = 0
    offsets = {}
    for a, candidates in batches.items():
        for match in fullspan_matches(by_id[a], candidates):
            edge = refine_project_match(match, by_id, fps, offsets)
            if edge is not None:
                la, lb = by_id[edge.a]["span"] / fps, by_id[edge.b]["span"] / fps
                off = edge.offset_ticks / TICKS_PER_SECOND
                edge = replace(edge, clip_seconds=float(min(la, lb + off) - max(0, off)))
            if edge is None or not edge.support_ticks or not Pair(edge.a, edge.b, 0, (edge,)).strong:
                diagnostics["refinementRejected"] += 1
                continue
            diagnostics["acceptedObservations"] += 1
            yield edge
    diagnostics["elapsedSeconds"] = round(monotonic()-started, 3)


def solve_folder(rows, matches, fps, anchor, clocks, *, budget=None, diagnostics=None, extra_edges=(), evidence_out=None, retest=None):
    by_id={r["id"]:r for r in rows}
    evidence=[edge for m in matches if (edge:=as_audio_edge(m,by_id,fps)) is not None]
    evidence.extend(extra_edges)
    anchor=anchor if anchor in by_id else None
    preliminary=solve(rows,evidence,fps,anchor=anchor,trusted_clocks=clocks)
    unused={tuple(sorted((e.a,e.b))) for e in preliminary.dropped
            if e.reason=="insufficient_independent_evidence"}
    if unused:
        added=_close_triangles(by_id,evidence,fps,unused)
        if added:
            evidence.extend(added)
            preliminary=solve(rows,evidence,fps,anchor=anchor,trusted_clocks=clocks)
            unused={tuple(sorted((e.a,e.b))) for e in preliminary.dropped
                    if e.reason=="insufficient_independent_evidence"}
    candidate_indices=[i for i,e in enumerate(evidence) if e.method=="landmark"
                       and tuple(sorted((e.a,e.b))) in unused
                       and Pair(e.a,e.b,0,(replace(e,repeat_checked=True),)).strong]
    def corroborate(i):
        edge=evidence[i]
        offset=float(edge.offset_ticks/TICKS_PER_SECOND)
        return globally_unique(by_id[edge.a],by_id[edge.b],offset,fps)
    if candidate_indices:
        with ThreadPoolExecutor(max_workers=4) as pool:
            passed=list(pool.map(corroborate,candidate_indices))
        for i,ok in zip(candidate_indices,passed):
            if ok:
                evidence[i]=replace(evidence[i],repeat_checked=True)
        preliminary=solve(rows,evidence,fps,anchor=anchor,trusted_clocks=clocks)
    if budget is not None:
        extra=list(_expand_fullspan(rows,preliminary,fps,clocks,budget,diagnostics))
        if extra:
            evidence.extend(extra)
            preliminary=solve(rows,evidence,fps,anchor=anchor,trusted_clocks=clocks)
            introduced={e.pair.key for e in preliminary.used
                        if any(w.method=="fullspan-refined" for w in e.pair.observations)}
            pending={tuple(sorted((e.a,e.b))) for e in preliminary.dropped
                     if e.reason=="insufficient_independent_evidence"}
            if introduced and pending:
                # A new full-span edge can open a triangle with a short clip
                # that cannot qualify for full-span support by itself.
                closed=_close_triangles(by_id,evidence,fps,pending,introduced=introduced)
                diagnostics["postFullspanHoldouts"]=len(closed)
                if closed:
                    evidence.extend(closed)
                    preliminary=solve(rows,evidence,fps,anchor=anchor,trusted_clocks=clocks)
    if retest is not None:
        # Weak single edges (<= 3 windows, nothing else supporting them) are re-measured densely.
        from .dense_retest import receipt, retest_weak_edges
        cache, retest_stats = retest
        refined = retest_weak_edges(preliminary, evidence, by_id, fps, cache, retest_stats)
        if refined is not evidence:
            evidence[:] = refined
            preliminary = solve(rows, evidence, fps, anchor=anchor, trusted_clocks=clocks)
        if diagnostics is not None:
            diagnostics["denseRetest"] = receipt(retest_stats)
    if evidence_out is not None:
        evidence_out.extend(evidence)
    return preliminary


def render_blocks(rows, solution, recorder_covers):
    """Sweep absolute clip starts without changing any picture origin."""
    by_id={r["id"]:r for r in rows}
    start_at=defaultdict(list)
    end_at=defaultdict(list)
    for item,start in solution.positions.items():
        clip=by_id[item]
        start_at[start].append((clip,start,0))
        end_at[start+clip["span"]].append(clip["lane"])
    for ref,covers in sorted(recorder_covers.items()):
        if ref not in solution.positions:
            continue
        for cover in covers:
            rec=cover["r"]
            start=solution.positions[ref]+cover["ai"]
            stop=start+cover["length"]
            start_at[start].append((rec,start,cover["bi"]))
            end_at[stop].append(rec["lane"])
    events=sorted(start_at.keys()|end_at.keys())
    blocks=[]
    active={}
    for a,b in zip(events,events[1:]):
        for lane in end_at.get(a,()):
            active.pop(lane)
        for r,start,offset in start_at.get(a,()):
            if r["lane"] in active:
                raise ValueError("Graph layout contains a same-track overlap")
            active[r["lane"]]=r,start,offset
        if not active:
            raise ValueError("Graph layout contains an unexpected gap")
        ordered=sorted(active.values(),key=lambda value:value[0]["lane"])
        prefer=min(ordered,key=lambda value:(value[0]["kind"]!="audio",value[0]["lane"]))[0]["id"]
        blocks.append((b-a,[(r,offset+a-start,r["id"]!=prefer) for r,start,offset in ordered]))
    return blocks


def graph_receipt(solution):
    def proof(edge):
        return dict(referenceId=edge.a,itemId=edge.b,relativeStartTicks=str(edge.offset_ticks),
                    windows=edge.windows,ncc=edge.ncc,method=edge.method,repeatChecked=edge.repeat_checked,
                    refinedMaxResidualMs=edge.refined_max_residual_ms,
                    supportTicks=[[str(lo),str(hi)] for lo,hi in edge.support_ticks])
    used=[dict(referenceId=e.pair.a,itemId=e.pair.b,grade=e.grade,
               offsetFrames=solution.positions[e.pair.b]-solution.positions[e.pair.a],
               measuredFrames=float(e.pair.offset_frames),residualFrames=float(e.placed_residual_frames),
               evidence=[proof(x) for x in e.pair.observations]) for e in solution.used]
    dropped=[dict(referenceId=e.a,itemId=e.b,reason=e.reason,evidence=[proof(x) for x in e.observations])
             for e in solution.dropped]
    return dict(edges=used,dropped=dropped,positions=solution.positions,
                components=[dict(items=c.items,startFrame=c.start_frame,endFrame=c.end_frame,
                                 main=i==solution.main_component,clockOrdered=c.clock_ordered)
                            for i,c in enumerate(solution.components)],
                grades=dict(Counter(e.grade for e in solution.used)),
                cameraRejections={k:len(v) for k,v in solution.camera_rejections.items()},
                deferredComponentOrder=solution.deferred_component_order)
