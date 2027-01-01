"""Adapt verified timeline audio matches to the placement graph."""
from collections import defaultdict
from pathlib import Path
from dataclasses import replace
from fractions import Fraction

from . import graph_solve, joint_clock, landmark_pairs, local_pairs, manual_sync
from .manual_sync import TICKS_PER_SECOND
from .timeline_refine import refine_overlap


def audio_edge(match, method):
    # nominate() has already removed the #window suffix and applied
    # (reference window - item window) to the signed lag, and the item
    # window origin to its support. The offsets are relative to the trims.
    ranges = tuple((int(lo), int(hi)) for lo, hi in match['verifiedItemRanges'])
    detail = match.get('waveformEvidence', {})
    repeat_checked = False
    if detail.get('mode') == 'channel_partitioned':
        count = detail.get('discoveryWindows', 0) + detail.get('holdoutWindows', 0)
        ordered = sorted(ranges)
        repeat_checked = (detail.get('discoveryWindows', 0) >= 2 and detail.get('holdoutWindows', 0) >= 2
                          and count == len(ordered) == match['validWindows']
                          and all(0 <= lo < hi for lo, hi in ordered)
                          and all(a[1] <= b[0] for a, b in zip(ordered, ordered[1:])))
        method = 'channel_partitioned'
    return graph_solve.AudioEdge(
        match['referenceId'], match['itemId'], int(match['relativeStartTicks']),
        ranges, min(1., float(match['score'])), match['validWindows'], method, repeat_checked)


def _repeat_checked(edge, by_id, fps):
    reference, item = by_id[edge.a], by_id[edge.b]
    lag = edge.offset_ticks / TICKS_PER_SECOND
    # Search the full reference for a short query from verified overlap.
    query_seconds = 8.5
    for lo, hi in sorted(edge.support_ticks, key=lambda r: r[1]-r[0], reverse=True):
        lo = max(lo / TICKS_PER_SECOND, -lag, 0.)
        hi = min(hi / TICKS_PER_SECOND, float(reference['span'] / fps)-lag)
        if hi-lo < query_seconds:
            continue
        start = (lo+hi-query_seconds)/2
        query = dict(item, trim_seconds=item['trim_seconds']+start,
                     span=query_seconds*fps)
        reverse = dict(reference, trim_seconds=reference['trim_seconds']+lag+start,
                       span=query_seconds*fps)
        return (joint_clock.globally_unique(reference, query, lag+start, fps)
                and joint_clock.globally_unique(item, reverse, start, fps))
    return False


def _refine_timeline_pair(a, b, offset, fps, windows):
    # Project timestamps are absolute within each source. On swap, the old
    # reference becomes the item and its probe starts at position + lag.
    swapped = tuple((-lag, score, position+lag, length)
                    for lag, score, position, length in windows)
    orientations = ((a, b, offset, windows, False), (b, a, -offset, swapped, True))
    if offset < 0:
        orientations = orientations[::-1]
    for reference, item, lag, probes, reverse in orientations:
        result = refine_overlap(reference, item, lag, fps, project_windows=probes)
        if result is not None:
            if reverse:
                # Support in the old reference is measured from its own trim.
                return replace(result, ticks=-result.ticks,
                               support=tuple((lo+result.ticks, hi+result.ticks)
                                             for lo, hi in result.support))
            return result
    return None


def refine_project_match(match, by_id, fps, coarse_offsets, *, timeline=False):
    evidence = match.get('waveformEvidence', {})
    if evidence.get('mode') == 'channel_windows' and not match.get('bridgeId'):
        # Full-source candidates need their origin moved to the timeline trims.
        from .folder_graph import as_audio_edge
        a, b = (by_id[match[k]] for k in ('referenceId', 'itemId'))
        trim_a, trim_b = (int(r['seed']['inPoint']) for r in (a, b))
        adjusted = dict(match, relativeStartTicks=str(int(match['relativeStartTicks']) + trim_b - trim_a))
        return as_audio_edge(adjusted, by_id, fps)
    if (match.get('bridgeId') or evidence.get('mode') != 'project_window_ncc'
            or evidence['coarseWindows'] < 3
            or 1.5*evidence['competingWindows'] >= evidence['coarseWindows']):
        return None
    a, b = (by_id[match[k]] for k in ('referenceId', 'itemId'))
    trim_a, trim_b = (int(r['seed']['inPoint']) for r in (a, b))
    offset = int(match['relativeStartTicks']) + trim_b - trim_a
    coarse_offsets[a['id'], b['id']] = offset
    windows = evidence.get('refinedWindows', ())
    refined = (_refine_timeline_pair(a, b, offset, fps, windows) if timeline
               else refine_overlap(a, b, offset, fps, project_windows=windows))
    if refined is None:
        return graph_solve.AudioEdge(a['id'], b['id'], offset, (), 0., 0, 'fullspan-refined', True)
    return graph_solve.AudioEdge(a['id'], b['id'], refined.ticks, refined.support,
                                 min(1., refined.score), len(refined.support), 'fullspan-refined',
                                 True, refined.max_residual_ms)


def fullspan_matches(reference, candidates, on_item=None):
    items = [dict(r['seed'], path=str(r['path'])) for r in (reference, *candidates)]
    options = {} if on_item is None else dict(on_item=on_item)
    return manual_sync.plan_sync(dict(version=2, referenceId=reference['id'],
        source=dict(scope='project', items=items)), include_project_windows=True, **options)['execution']['matches']


def fullspan_plan(rows, reference_id):
    """[(reference, candidates)] searched in order; its pair count is the progress total."""
    eligible = sorted((r for r in rows if r['kind'] == 'video' and (r.get('info') or {}).get('audio')),
                      key=lambda r: (r['id'] != reference_id, -r['span'], r['id']))
    plan = []
    for index, reference in enumerate(eligible[:3]):
        remaining = eligible[index:index+manual_sync.MAX_ITEMS]
        if len(remaining) < 2:
            break
        plan.append((reference, remaining))
    return plan


def _fullspan(rows, fps, reference_id, coarse_offsets, progress=None):
    plan = fullspan_plan(rows, reference_id)
    total = sum(len(remaining)-1 for _, remaining in plan)
    base = 0
    for reference, remaining in plan:
        by_id = {r['id']: r for r in remaining}
        def on_item(done, count, row, base=base):
            # `done` includes the reference itself, which is not a pair.
            if progress:
                progress(base+max(0, done-1), total, Path(row['path']).name if row else '')
        for match in fullspan_matches(reference, remaining[1:], on_item if progress else None):
            edge = refine_project_match(match, by_id, fps, coarse_offsets, timeline=True)
            if edge is not None:
                yield edge
        base += len(remaining)-1


def solve(rows, fps, diagnostics, *, reference_id=None, progress=None, retest=None):
    """progress(stage, done, total, current): 'match' pairs, then 'solve'."""
    by_id = {row['id']: row for row in rows}
    note = progress or (lambda *args: None)
    total_pairs = sum(len(remaining)-1 for _, remaining in fullspan_plan(rows, reference_id))
    steps = total_pairs + 2                           # whole-length pairs, landmarks, nearby pairs
    note('match', 0, steps, '')
    by_pair = defaultdict(list)
    coarse_offsets = {}
    fullspan = list(_fullspan(rows, fps, reference_id, coarse_offsets,
                              (lambda d, t, name: note('match', d, steps, name)) if progress else None))
    note('match', total_pairs, steps, '音频特征')
    for edge in fullspan:
        if edge.support_ticks:
            by_pair[tuple(sorted((edge.a, edge.b)))].append(edge)
    landmarks = landmark_pairs.nominate(rows, fps, diagnostics=diagnostics)
    diagnostics['landmarkVerifiedWindows'] = len(landmarks)
    note('match', total_pairs+1, steps, '相邻机位')
    for match in landmarks:
        edge = audio_edge(match, 'landmark')
        by_pair[tuple(sorted((edge.a, edge.b)))].append(edge)
    local = list(local_pairs.nearby_camera_pairs(
            rows, fps, {}, diagnostics=diagnostics,
            include=lambda a, b: tuple(sorted((a, b))) not in by_pair))
    diagnostics['localVerifiedPairs'] = len(local)
    note('match', steps, steps, '')
    note('solve', 0, 1, '')
    for match in local:
        edge = audio_edge(match, 'local')
        by_pair[tuple(sorted((edge.a, edge.b)))].append(edge)

    raw_edges = [*fullspan, *(edge for edges in by_pair.values() for edge in edges
                            if edge.method != 'fullspan-refined')]
    verified = []
    audited = {}
    rejected = dict.fromkeys((id(edge) for edge in fullspan if not edge.support_ticks),
                             'refinement_rejected')
    for (a, b), edges in by_pair.items():
        if by_id[a]['identity'] == by_id[b]['identity']:
            rejected.update(dict.fromkeys(map(id, edges), 'same_media'))
            continue
        offsets = [Fraction(edge.offset_ticks, TICKS_PER_SECOND) * fps *
                   (1 if edge.a == a else -1) for edge in edges]
        if max(offsets)-min(offsets) > Fraction(1, 2):
            # Forward conflicting offsets with their original confidence so
            # the graph can report why it excluded the pair.
            verified.extend(edges)
            continue
        strongest = sorted(edges, key=lambda e: (e.windows*e.ncc), reverse=True)
        witness = next((edge for edge in strongest
                        if edge.repeat_checked or _repeat_checked(edge, by_id, fps)), None)
        if witness is None:
            diagnostics['repeatGateRejected'] = diagnostics.get('repeatGateRejected', 0) + 1
            rejected.update(dict.fromkeys(map(id, edges), 'repeat_gate_rejected'))
            continue
        if not witness.repeat_checked:
            audited[id(witness)] = replace(witness, repeat_checked=True)
        verified.extend(audited.get(id(edge), edge) for edge in edges)
    # Timeline export places components separately and keeps unmatched clips
    # at their input positions, so it does not require serial source packing.
    result = graph_solve.solve(rows, verified, fps, pack_source_order=False)
    if retest is not None:
        # A weak single edge (<= 3 windows, nothing else supporting it) is re-measured densely
        # with the same function and PCM cache the folder path uses.
        from .dense_retest import receipt, retest_weak_edges
        cache, retest_stats = retest
        refined = retest_weak_edges(result, verified, by_id, fps, cache, retest_stats)
        if refined is not verified:
            kept = {id(e) for e in refined}
            rejected.update((id(e), 'dense_retest') for e in verified if id(e) not in kept)
            verified = refined
            result = graph_solve.solve(rows, verified, fps, pack_source_order=False)
        diagnostics['denseRetest'] = receipt(retest_stats)
    note('solve', 1, 1, '')
    grades = {id(edge): used.grade for used in result.used for edge in used.pair.observations}
    rejected.update((id(edge), dropped.reason) for dropped in result.dropped for edge in dropped.observations)
    neighbors = defaultdict(dict)
    for edge in fullspan:
        if edge.support_ticks and by_id[edge.a]['camera'] != by_id[edge.b]['camera']:
            neighbors[edge.a][edge.b] = edge.offset_ticks
            neighbors[edge.b][edge.a] = -edge.offset_ticks
    diagnostics['rawAudioEdges'] = [
        dict(referenceId=edge.a, itemId=edge.b, method=edge.method,
             coarseOffsetFrames=(float(Fraction(coarse_offsets[edge.a, edge.b], TICKS_PER_SECOND)*fps)
                                 if (edge.a, edge.b) in coarse_offsets else None),
             offsetFrames=(float(Fraction(edge.offset_ticks, TICKS_PER_SECOND)*fps) if edge.support_ticks else None),
             maxResidualMs=edge.refined_max_residual_ms,
             triangleErrors=[dict(viaItemId=peer, errorFrames=float(
                 Fraction(neighbors[edge.a][peer]-neighbors[edge.b][peer]-edge.offset_ticks, TICKS_PER_SECOND)*fps))
                 for peer in sorted(neighbors[edge.a].keys() & neighbors[edge.b].keys())]
                 if edge.support_ticks and edge.method == 'fullspan-refined' else [],
             windows=edge.windows, ncc=edge.ncc, supportSeconds=(
                 (max(hi for _, hi in edge.support_ticks)-min(lo for lo, _ in edge.support_ticks))/TICKS_PER_SECOND
                 if edge.support_ticks else 0),
             grade=grades.get(id(audited.get(id(edge), edge)), 'dropped'),
             reason=rejected.get(id(audited.get(id(edge), edge))))
        for edge in raw_edges
    ]
    return result
