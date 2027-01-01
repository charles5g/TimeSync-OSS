"""High-rate verification across the overlap of two timeline excerpts."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import ceil
from statistics import median

from .manual_sync import RATE, TICKS_PER_SECOND, Unavailable, media_signature, read_pcm
from .waveform_refine import match_window


@dataclass(frozen=True)
class Refined:
    ticks: int
    support: tuple
    score: float
    max_residual_ms: float


def refine_overlap(reference, item, offset_ticks, fps, *, project_windows=()):
    offset = offset_ticks / TICKS_PER_SECOND
    radius = .15
    first = max(0., radius-offset)
    stop = min(float(item['span']/fps), float(reference['span']/fps)-offset-radius)
    width = min(4., (stop-first)/4)
    if width < 1.:
        return None
    last = stop-width

    count = min(24, 1+int((last-first)/width), max(7, 1+ceil((last-first)/20)))
    try:
        a_sig, b_sig = (media_signature(r['path'].stat()) for r in (reference, item))
    except OSError:
        return None
    a_in, b_in = (r['trim_seconds'] for r in (reference, item))
    reference_seconds, item_seconds = (float(r['span']/fps) for r in (reference, item))
    # Keep high-rate windows already read by the project plan when both
    # excerpts are inside the timeline trims. Avoid double-counting probes.
    observations = []
    for lag, score, position, length in sorted(project_windows, key=lambda w: w[2]):
        lag += b_in-a_in
        position -= b_in
        if (position >= 0 and position+length <= item_seconds and position+lag >= 0
                and position+lag+length <= reference_seconds
                and all(position >= ob[2]+ob[3] for ob in observations)):
            observations.append((lag, score, position, length))

    def observe(i):
        start = first+(last-first)*i/(count-1)
        if any(start < ob[2]+ob[3] and ob[2] < start+width for ob in observations):
            return None
        ref_start = start+offset-radius
        try:
            a = read_pcm(reference['path'], a_in+ref_start, width+2*radius, RATE, 'f32le', a_sig)
            b = read_pcm(item['path'], b_in+start, width, RATE, 'f32le', b_sig)
        except Unavailable:
            return None
        result = match_window(a, b, ref_start, start, RATE)
        if result is None:
            return None
        lag, score, other = result
        if score >= .055 and score >= 1.03*other and abs(lag-offset) <= radius-.0125:
            return lag, score, start, width
        return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        additional = [ob for ob in pool.map(observe, range(count)) if ob is not None]
    observations.extend(additional)

    # Find a consensus among disjoint windows. The returned support contains
    # only the windows that actually agree with the final measured offset.
    clusters = []
    for lag, _, _, _ in observations:
        group = [ob for ob in observations if abs(ob[0]-lag) <= .008]
        center = median(ob[0] for ob in group)
        group = [ob for ob in group if abs(ob[0]-center) <= .008]
        center = median(ob[0] for ob in group)
        if len(group) >= 3 and max(abs(ob[0]-center) for ob in group) <= .008:
            clusters.append((group, center))
    if not clusters:
        return None
    group, center = max(clusters, key=lambda g: (len(g[0]), sum(ob[1] for ob in g[0])))
    # A separately recurring offset makes this refinement ambiguous.
    if any(abs(other-center) > .016 and len(candidate)*1.5 >= len(group)
           for candidate, other in clusters):
        return None
    residual = max(abs(ob[0]-center) for ob in group)
    return Refined(round(center*TICKS_PER_SECOND),
                   tuple(sorted((round(start*TICKS_PER_SECOND), round((start+length)*TICKS_PER_SECOND))
                                for _, _, start, length in group)),
                   median(ob[1] for ob in group), residual*1000)
