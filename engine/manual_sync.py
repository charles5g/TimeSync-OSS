"""Read a manual Premiere v2 snapshot and propose constant waveform offsets.

This module never edits a Premiere project or media. It searches one reference
and bounded audio prefixes, with at most one independently matched recorder bridge.
"""
import argparse
import copy
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import numpy as np
from scipy import fft, signal


# The CEP runner also invokes this file directly.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.runtime import tool_path
from engine.waveform_pcm import COARSE_RATE, cached_pcm, cache_key
from engine.waveform_refine import bandpass, match_window
from engine.waveform_search import CoarseSearch, coarse_candidate


TICKS_PER_SECOND = 254_016_000_000
RATE = 8_000
TICKS_PER_SAMPLE = TICKS_PER_SECOND // RATE
MIN_SECONDS = 6
# Project-scope analysis must cover the whole source. Timeline clips remain
# bounded by their in/out range, while project media uses this upper safety
# bound (40 minutes) instead of silently truncating at 120 s.
MAX_SECONDS = 2400
TIMELINE_PREFIX_SECONDS = 120
MAX_ITEMS = 96
RECORDER_SUFFIXES = {".wav", ".aif", ".aiff", ".flac", ".bwf", ".caf", ".rf64"}
MAX_WINDOWS = 9
WINDOW = RATE
LAG_TOLERANCE = RATE // 200  # 5 ms on tested windows, not a lip-sync certificate.
BANDPASS = signal.butter(3, [125, 3300], fs=RATE, btype="bandpass", output="sos")
TICK_PATTERN = re.compile(r"^[0-9]{1,18}$")


@dataclass
class Audio:
    item_id: str
    source_start: int
    samples: np.ndarray
    path: Path | None = None
    identity: tuple | None = None


class Unavailable(ValueError):
    """One input cannot participate in this plan."""


def trim_ticks(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise Unavailable("invalid_source_range")
    value = str(value)
    if not TICK_PATTERN.fullmatch(value):
        raise Unavailable("invalid_source_range")
    return int(value)


def ffmpeg_executable():
    try:
        return tool_path("ffmpeg")
    except FileNotFoundError as exc:
        raise Unavailable("ffmpeg_not_found") from exc


def decode_range(row, scope):
    if row.get("status") in ("offline", "unsupported"):
        raise Unavailable(row["status"])
    if row.get("kind") not in ("audio", "video", "media"):
        raise Unavailable("unsupported")
    if row.get("speed") is not None and row.get("speed") != 1:
        raise Unavailable("unsupported_speed")
    obj = row.get("path")
    if not isinstance(obj, str) or not obj or "\0" in obj:
        raise Unavailable("missing_local_media")
    path = Path(obj)
    if not path.is_absolute() or not path.is_file():
        raise Unavailable("missing_local_media")
    start = 0
    seconds = float(MAX_SECONDS)
    if scope == "timeline":
        start, end = trim_ticks(row.get("inPoint")), trim_ticks(row.get("outPoint"))
        if end <= start:
            raise Unavailable("invalid_source_range")
        seconds = min(TIMELINE_PREFIX_SECONDS, (end - start) / TICKS_PER_SECOND)
        if seconds < MIN_SECONDS:
            raise Unavailable("insufficient_audio")
    return path, start, seconds


def media_signature(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def read_pcm(path, start, seconds, rate, fmt, identity):
    dtype = {"s16le": "<i2", "f32le": "<f4"}[fmt]
    try:
        if media_signature(path.stat()) != identity:
            raise Unavailable("source_changed_during_decode")
        result = subprocess.run(
            [ffmpeg_executable(), "-nostdin", "-hide_banner", "-loglevel", "error",
             "-protocol_whitelist", "file,pipe", "-discard:v", "all",
             "-ss", f"{start:.9f}", "-i", str(path),
             "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", f"{seconds:.9f}",
             "-ac", "1", "-ar", str(rate), "-f", fmt, "pipe:1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=180, check=False,
        )
        if media_signature(path.stat()) != identity:
            raise Unavailable("source_changed_during_decode")
    except FileNotFoundError as exc:
        raise Unavailable("decoder_or_media_unavailable") from exc
    except subprocess.TimeoutExpired as exc:
        raise Unavailable("decoder_timeout") from exc
    except OSError as exc:
        raise Unavailable("decode_error") from exc
    if result.returncode or len(result.stdout) % np.dtype(dtype).itemsize:
        raise Unavailable("decode_or_audio_unavailable")
    return np.frombuffer(result.stdout, dtype=dtype)


def read_channel(row, scope, channel):
    """Decode one original channel for matching; never alter source media."""
    path, start, seconds = decode_range(row, scope)
    try:
        identity = media_signature(path.stat())
        # Trim after resampling so a bounded excerpt has the same samples as
        # extracting the whole PCM16 channel first and then opening that WAV.
        filters = f"pan=mono|c0=c{channel}"
        if start:
            sample_start = round(start * RATE / TICKS_PER_SECOND)
            filters += f",aresample={RATE},atrim=start_sample={sample_start},asetpts=PTS-STARTPTS"
        proc = subprocess.run(
            [ffmpeg_executable(), "-nostdin", "-hide_banner", "-loglevel", "error",
             "-protocol_whitelist", "file,pipe", "-discard:v", "all", "-i", str(path), "-map", "0:a:0",
             "-vn", "-sn", "-dn", "-t", f"{seconds:.9f}", "-af",
             filters, "-ar", str(RATE), "-f", "s16le", "pipe:1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=180, check=False)
        if media_signature(path.stat()) != identity:
            raise Unavailable("source_changed_during_decode")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable("decode_error") from exc
    if proc.returncode or len(proc.stdout) % 2:
        raise Unavailable("decode_or_audio_unavailable")
    samples = np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32) / 32768
    if len(samples) < RATE * MIN_SECONDS or not np.isfinite(samples).all():
        raise Unavailable("insufficient_audio")
    samples = signal.sosfilt(BANDPASS, samples).astype(np.float32)
    if np.std(samples) < 1e-5:
        raise Unavailable("silence_or_very_quiet")
    return Audio(row["id"], start, samples)


def decode(row, scope, *, pcm_reader=None):
    path, start, seconds = decode_range(row, scope)
    try:
        identity = media_signature(path.stat())
    except OSError as exc:
        raise Unavailable("decoder_or_media_unavailable") from exc
    samples = (pcm_reader or read_pcm)(path, start / TICKS_PER_SECOND, seconds, RATE, "f32le", identity)
    if len(samples) < RATE * MIN_SECONDS:
        raise Unavailable("insufficient_audio")
    if not np.isfinite(samples).all():
        raise Unavailable("invalid_audio_samples")
    samples = signal.sosfilt(BANDPASS, samples).astype(np.float32)
    if np.std(samples) < 1e-5:
        raise Unavailable("silence_or_very_quiet")
    return Audio(row["id"], start, samples)


def decode_project(row):
    path, start, seconds = decode_range(row, "project")
    try:
        stat = path.stat()
        identity = media_signature(stat)
        raw = cached_pcm(cache_key(path, stat, seconds),
                         lambda: read_pcm(path, 0, seconds, COARSE_RATE, "s16le", identity))
        if media_signature(path.stat()) != identity:
            raise Unavailable("source_changed_during_decode")
    except OSError as exc:
        raise Unavailable("decoder_or_media_unavailable") from exc
    if len(raw) < COARSE_RATE * MIN_SECONDS:
        raise Unavailable("insufficient_audio")
    samples = bandpass(raw.astype(np.float32) / 32768, COARSE_RATE)
    if np.std(samples) < 1e-5:
        raise Unavailable("silence_or_very_quiet")
    return Audio(row["id"], start, samples, path, identity)


class ValidCorrelation:
    """Reuse the fixed input FFT and rolling variance for same-width probes."""
    def __init__(self, haystack, width):
        self.width=width
        self.length=len(haystack)
        self.size=fft.next_fast_len(self.length+width-1,real=True)
        self.spectrum=fft.rfft(haystack,self.size)
        sums=np.r_[0., np.cumsum(haystack,dtype=np.float64)]
        energy=np.r_[0., np.cumsum(haystack*haystack,dtype=np.float64)]
        roll=sums[width:]-sums[:-width]
        self.variance=energy[width:]-energy[:-width]-roll*roll/width

    def correlate(self, needle):
        values=fft.irfft(self.spectrum*fft.rfft(needle[::-1],self.size),self.size)
        return values[self.width-1:self.length]


def scan(correlation, needle):
    needle=needle-needle.mean()
    energy=np.dot(needle,needle)
    count=len(needle)
    if energy < count*1e-10:
        return None
    var=np.maximum(correlation.variance,0.)
    ncc=np.abs(correlation.correlate(needle))
    np.divide(ncc, np.sqrt(np.maximum(var * energy, 1e-10)), out=ncc)
    ncc[var < count * 1e-10] = 0
    i = int(np.argmax(ncc))
    peak = min(float(ncc[i]), 1.0)
    # Exclude the same peak's immediate neighborhood, not other events.
    exclusion = RATE // 80
    other = max(ncc[:max(0,i-exclusion)].max(initial=0),
                ncc[i+exclusion+1:].max(initial=0))
    if peak < .22 or peak < 1.4 * other:
        return None
    return i, peak


def recurring_paths(good):
    """Identify two repeatedly revisited arrival paths, not one drifting clock.

    All observations already passed the ordinary peak uniqueness gate. Only
    use this for tight corroboration across most of the nonoverlapping probe
    windows. No observation can be silently discarded as an outlier.
    """
    if len(good) < 7:
        return None
    offsets = [x[1] for x in good]
    scores = [x[2] for x in good]
    if min(scores) < .30 or np.median(scores) < .42:
        return None
    ordered = sorted(offsets)
    span = ordered[-1] - ordered[0]
    if span > round(RATE * .012):
        return None
    gaps = np.diff(ordered)
    split = int(np.argmax(gaps)) + 1
    if gaps[split-1] < round(RATE * .0025) or min(split,len(ordered)-split) < 2:
        return None
    if max(ordered[split-1]-ordered[0],ordered[-1]-ordered[split]) > round(RATE * .004):
        return None
    boundary = (ordered[split-1]+ordered[split]) / 2
    high = [x > boundary for x in offsets]
    if sum(a != b for a,b in zip(high,high[1:])) < 3:
        return None
    # Minimise worst observed timing error, not average match loudness.
    return round((ordered[0]+ordered[-1]) / 2), span


def estimate(reference, item):
    """Get a unique consistent signed sample lag; never use a guessed zero."""
    return estimate_with_evidence(reference, item)[0]


def partitioned_channel_match(reference_channels, item_channels):
    """Nominate on fixed disjoint probes and independently check held-out probes."""
    hypotheses = []
    for i, reference in enumerate(reference_channels):
        if reference is None:
            continue
        for j, item in enumerate(item_channels):
            if item is None:
                continue
            a, b = reference.samples, item.samples
            hay, short, direction = (a, b, 1) if len(a) >= len(b) else (b, a, -1)
            starts = list(range(RATE // 4, len(short) - WINDOW, 5 * RATE // 4))
            # Fixed thinning preserves the original alternating partition and
            # bounds CPU for long recordings; no selection by match result.
            if len(starts) > 18:
                stride = max(1, (len(starts) + 17) // 18)
                starts = starts[::stride]
            corr = ValidCorrelation(hay, WINDOW)
            found = []
            for p in starts[::2]:
                hit = scan(corr, short[p:p + WINDOW])
                if hit is not None:
                    found.append((p, (hit[0] - p) * direction, hit[1]))
            if len(found) < 2 or found[-1][0] - found[0][0] < RATE * 2.5:
                continue
            lag = round(float(np.median([x[1] for x in found])))
            if max(abs(x[1] - lag) for x in found) > LAG_TOLERANCE:
                continue
            hypotheses.append((i, j, reference, item, starts, found, lag))
    if len(hypotheses) != 1:
        raise Unavailable("ambiguous_or_insufficient_channel_discovery")
    i, j, reference, item, starts, found, lag = hypotheses[0]
    a, b = reference.samples, item.samples
    hay, short, direction = (a, b, 1) if len(a) >= len(b) else (b, a, -1)
    corr = ValidCorrelation(hay, WINDOW)
    held = []
    for p in starts[1::2]:
        hit = scan(corr, short[p:p + WINDOW])
        if hit is not None:
            held.append((p, (hit[0] - p) * direction, hit[1]))
    if len(held) < 2:
        raise Unavailable("insufficient_independent_channel_windows")
    all_windows = found + held
    if any(abs(x[1] - lag) > LAG_TOLERANCE for x in held):
        raise Unavailable("conflicting_channel_matches")
    lag = round(float(np.median([x[1] for x in all_windows])))
    if max(abs(x[1] - lag) for x in all_windows) > LAG_TOLERANCE:
        raise Unavailable("conflicting_channel_matches")
    overlap = min(len(a), lag + len(b)) - max(0, lag)
    if overlap < 4 * RATE:
        raise Unavailable("insufficient_overlap")
    ranges = []
    for pos, _, _ in all_windows:
        item_pos = pos if direction == 1 else pos - lag
        ranges.append([str(item_pos * TICKS_PER_SAMPLE), str((item_pos + WINDOW) * TICKS_PER_SAMPLE)])
    details = dict(mode="channel_partitioned", referenceChannel=i, itemChannel=j,
                   discoveryWindows=len(found), holdoutWindows=len(held))
    return (lag, float(np.median([x[2] for x in all_windows])), overlap / RATE,
            len(all_windows)), details, sorted(ranges, key=lambda r: int(r[0]))


def estimate_with_evidence(reference, item, support=None, observations=None):
    a, b = reference.samples, item.samples
    if len(a) >= len(b):
        haystack, short, direction = a, b, 1
    else:
        haystack, short, direction = b, a, -1
    correlation=ValidCorrelation(haystack,WINDOW)
    # No repeat evidence from overlapping analysis windows. Thin the edges
    # so filter startup and tail padding do not drive a match.
    lower, upper = RATE // 4, len(short) - WINDOW - RATE // 4
    count = min(MAX_WINDOWS, (upper-lower) // WINDOW + 1)
    starts = np.linspace(lower, upper, count, dtype=int)
    good = []
    for p in starts:
        found = scan(correlation,short[p:p+WINDOW])
        if found is not None:
            dest, peak = found
            good.append((int(p), (dest-int(p))*direction, peak))
    if len(good) < 3:
        coarse = coarse_estimate(reference, item)
        if coarse is None:
            raise Unavailable("insufficient_unique_waveform_agreement")
        lag, score, overlap, valid = coarse
        # Coarse candidate windows may overlap and their item-relative
        # locations are not returned here. Do not claim verified coverage.
        return (lag, score, overlap, valid), dict(mode="full_range_coarse_fallback")
    positions, offsets, scores = zip(*good)
    if positions[-1] - positions[0] < RATE * 2.5:
        raise Unavailable("verified_windows_too_close")
    lag = int(round(float(np.median(offsets))))
    details = None
    if max(abs(d - lag) for d in offsets) > LAG_TOLERANCE:
        paths = recurring_paths(good)
        if paths is None:
            raise Unavailable("conflicting_match_or_clock_drift")
        lag, span = paths
        details = dict(mode="recurring_acoustic_paths",
                       observedSpanMs=round(1000*span/RATE, 3))
    if observations is not None and details is None:
        observations.extend(good)
    overlap = min(len(a), lag+len(b)) - max(0, lag)
    if overlap < 4*RATE:
        raise Unavailable("insufficient_overlap")
    if support is not None and details is None:
        # Save only runs bounded by actual verified probes; no extension to
        # the start/end of the whole shot or across unobserved long gaps.
        blocks=[]
        for p,d,_ in good:
            t=p if direction==1 else p-lag
            if not blocks or t-blocks[-1][-1]>12*RATE:blocks.append([])
            blocks[-1].append(t)
        for block in blocks:
            if len(block)<3:continue
            a0,a1=block[0],block[-1]+WINDOW
            if a0>=0 and a0+lag>=0 and a1<=len(b) and a1+lag<=len(a):
                support.append([str(a0*TICKS_PER_SAMPLE),str(a1*TICKS_PER_SAMPLE)])
    return (lag, float(np.median(scores)), overlap / RATE, len(good)), details


def coarse_estimate(reference, item):
    """Full-range 2 kHz fallback requiring three consistent disjoint windows."""
    dec = 4; sr = RATE // dec
    a = np.asarray(reference.samples[::dec], dtype=np.float32)
    b = np.asarray(item.samples[::dec], dtype=np.float32)
    width = 10 * sr
    if len(a) < width or len(b) < width: return None
    starts = np.linspace(0, len(b)-width, min(5, max(3, len(b)//width)), dtype=int)
    correlation=ValidCorrelation(a,width)
    var=np.maximum(correlation.variance,1e-12)
    found=[]
    for st in starts:
        q=b[st:st+width].astype(np.float64); q-=q.mean(); qe=np.dot(q,q)
        if qe < width*1e-10: continue
        num=correlation.correlate(q)
        score=np.abs(num)/np.sqrt(var*qe); i=int(np.argmax(score)); peak=float(score[i])
        guard=max(1,sr); far=score.copy(); far[max(0,i-guard):min(len(far),i+guard+1)]=0
        remote=float(np.max(far,initial=0.))
        if peak < .06 or peak < 1.08*remote: continue
        found.append((i-st,peak,remote,st))
    if len(found)<3: return None
    offsets=np.array([x[0] for x in found])
    clusters=[offsets[np.abs(offsets-c)<=.4*sr] for c in offsets]
    offsets=max(clusters,key=len)
    if len(offsets)<3: return None
    med=float(np.median(offsets))
    # Consumer camera clocks can drift by a few hundred milliseconds over a
    # long event; retain a median while rejecting repeated passages (seconds
    # apart) as inconsistent paths.
    lag=round(med*dec)
    overlap=min(len(reference.samples), lag+len(item.samples))-max(0,lag)
    return lag, float(np.median([x[1] for x in found])), overlap/RATE, len(found)


def project_estimate(ref, item, search, timings, reviews, support, *, include_windows=False):
    started = time.monotonic()
    candidate = coarse_candidate(search, ref, item)
    timings["coarse"] += time.monotonic() - started
    if candidate is None:
        raise Unavailable("insufficient_unique_waveform_agreement")
    lag, probes = candidate.lag, candidate.probes
    if len(probes) < 3:
        raise Unavailable("insufficient_unique_waveform_agreement")

    def record_review(reason):
        reviews[item.item_id] = dict(itemId=item.item_id,
                                     relativeStartTicks=str(round(lag * RATE / COARSE_RATE) * TICKS_PER_SAMPLE),
                                     validWindows=len(probes), competingWindows=candidate.runner_up,
                                     reason=reason)

    if candidate.runner_up * 1.5 >= len(probes):
        record_review("ambiguous_project_offsets")
        raise Unavailable("ambiguous_project_offsets")
    seconds = lag / COARSE_RATE
    overlap = min(len(ref.samples) / COARSE_RATE, seconds + len(item.samples) / COARSE_RATE) - max(0, seconds)
    if overlap < 4:
        raise Unavailable("insufficient_overlap")

    started = time.monotonic()
    try:
        def refine(probe):
            probe_lag, pos, _, _ = probe
            start = pos / COARSE_RATE
            width = min(4., overlap / 4)
            length = min(width, len(item.samples) / COARSE_RATE - start,
                         len(ref.samples) / COARSE_RATE - start - seconds - .005)
            if length < 1:
                return None
            radius = .025
            begin = max(0., start + probe_lag / COARSE_RATE - radius)
            a = read_pcm(ref.path, begin, length + 2 * radius, RATE, "f32le", ref.identity)
            b = read_pcm(item.path, start, length, RATE, "f32le", item.identity)
            result = match_window(a, b, begin, start, RATE)
            if result is None:
                return None
            offset, peak, competitor = result
            if peak >= .055 and peak >= 1.03 * competitor and abs(offset - seconds) <= .075:
                return offset, peak, start, length
            return None

        strongest = sorted(probes, key=lambda x: -x[3])[:5]
        with ThreadPoolExecutor(max_workers=4) as pool:
            refined = [value for value in pool.map(refine, strongest) if value is not None]
        if len(refined) < 3 or np.ptp([x[0] for x in refined]) > .12:
            record_review("insufficient_refined_project_windows")
            raise Unavailable("insufficient_refined_project_windows")
        offsets, scores, *_ = zip(*refined)
        offset = float(np.median(offsets))
        if support is not None:
            verified = []
            for _, _, start, length in sorted(refined, key=lambda x: x[2]):
                if not verified or start - verified[-1][-1][0] > 12:
                    verified.append([])
                verified[-1].append((start, start + length))
            for block in verified:
                if len(block) >= 3:
                    start = max(block[0][0], -offset)
                    stop = min(block[-1][1], len(ref.samples) / COARSE_RATE - offset)
                    if stop > start:
                        support.append([str(round(t * TICKS_PER_SECOND)) for t in (start, stop)])
        details = dict(mode="project_window_ncc", coarseWindows=len(probes),
                       competingWindows=candidate.runner_up,
                       refinedSpanMs=round(np.ptp(offsets)*1000, 3),
                       refinedItemRanges=[[str(round(t*TICKS_PER_SECOND)) for t in (start,start+length)]
                                          for _,_,start,length in refined])
        if include_windows:
            details["refinedWindows"] = refined
        return ((round(offset * RATE), float(np.median(scores)), overlap, len(offsets)), details)
    finally:
        timings["refine"] += time.monotonic() - started


def plan_sync(payload, *, decode_fn=None, include_project_windows=False, on_item=None):
    default_decoder = decode_fn is None
    decode_fn = decode_fn or decode
    if not isinstance(payload, dict) or payload.get("version") != 2:
        raise ValueError("Expected manual-sync plan version 2")
    source = payload.get("source")
    if not isinstance(source, dict) or source.get("scope") not in ("timeline","project"):
        raise ValueError("Expected timeline or project source")
    rows = source.get("items")
    if not isinstance(rows, list):
        raise ValueError("Expected source.items array")
    ids = set()
    for row in rows:
        k = row.get("id") if isinstance(row, dict) else None
        if not isinstance(k, str) or not k or k in ids:
            raise ValueError("Expected unique, nonempty item IDs")
        ids.add(k)

    selection = payload.get("analysisItemIds")
    if selection is not None and (
            not isinstance(selection, list)
            or any(not isinstance(x, str) or x not in ids for x in selection)
            or len(set(selection)) != len(selection)):
        raise ValueError("Expected unique analysisItemIds from source.items")
    selected = set(selection) if selection is not None else ids
    ref_id = payload.get("referenceId")
    if ref_id is not None and (not isinstance(ref_id, str) or ref_id not in selected):
        raise ValueError("Expected referenceId from selected source.items")

    result = copy.deepcopy(payload)
    anchor = None
    bridge = None
    matches, unknown, deferred = [], [], []
    flags = ["first_audio_stream_channel_fallback", "bounded_prefix_one_recorder_bridge",
             "constant_offset_not_lip_sync_or_full_coverage",
             "manual_offsets_not_applied"]

    def offset_key(row):
        # Do not let project traversal order or arbitrary page boundaries
        # elect a different reference. Preserve distinct timeline occurrences.
        path = str(row.get("path") or "")
        try:
            source_in = trim_ticks(row.get("inPoint") or "0")
        except Unavailable:
            source_in = 0
        return (row["id"] != ref_id if ref_id else False,
                row.get("kind") != "video",
                path.casefold(), path, source_in, row["id"])

    ordered = sorted(rows, key=offset_key)
    unknown.extend(dict(itemId=row["id"], reason="not_selected")
                   for row in ordered if row["id"] not in selected)

    def as_match(audio, evidence, via=None, details=None, support=None):
        lag, score, overlap, valid = evidence
        if via is not None:
            _, _, via_evidence = via
            lag += via_evidence[0]
            score = min(score, via_evidence[1])
            valid = min(valid, via_evidence[3])
        relative = lag * TICKS_PER_SAMPLE
        delta = relative + anchor.source_start - audio.source_start
        m = dict(referenceId=anchor.item_id, itemId=audio.item_id,
                 sourceDeltaTicks=str(delta), relativeStartTicks=str(relative),
                 score=round(score, 5), overlapSeconds=round(overlap, 3),
                 validWindows=valid)
        if details is not None:
            m["waveformEvidence"] = details
        if support and via is None:m["verifiedItemRanges"]=support
        if via is not None:
            m["bridgeId"] = via[1].item_id
        return m

    project = default_decoder and source["scope"] == "project" and not source.get("folderRecorderPolicy")
    timings = dict(decode=0., coarse=0., refine=0.)
    search = CoarseSearch() if project else None
    reviews = {}
    selected_rows = [row for row in ordered if row["id"] in selected]
    rows_by_id = {row["id"]: row for row in selected_rows}
    channels = OrderedDict()
    decoded_identities = {}
    channel_cache_bytes = 0
    channel_cache_limit = 256 * 1024 * 1024
    channel_attempts = 0

    def channel(audio, index):
        nonlocal channel_cache_bytes
        key = (audio.item_id, index)
        try:
            identity = media_signature(Path(rows_by_id[audio.item_id]["path"]).stat())
        except OSError as exc:
            raise Unavailable("decoder_or_media_unavailable") from exc
        if audio.item_id in decoded_identities and decoded_identities[audio.item_id] != identity:
            raise Unavailable("source_changed_during_decode")
        if key not in channels:
            try:
                value = read_channel(rows_by_id[audio.item_id], source["scope"], index)
            except Unavailable as exc:
                value = exc
            size = value.samples.nbytes if isinstance(value, Audio) else 0
            while channels and channel_cache_bytes + size > channel_cache_limit:
                _, (_, evicted) = channels.popitem(last=False)
                channel_cache_bytes -= evicted.samples.nbytes if isinstance(evicted, Audio) else 0
            if size <= channel_cache_limit:
                channels[key] = (identity, value)
                channel_cache_bytes += size
            saved_identity = identity
        else:
            saved_identity, value = channels[key]
            channels.move_to_end(key)
        if saved_identity != identity:
            raise Unavailable("source_changed_during_decode")
        if isinstance(value, Unavailable):
            raise value
        return value

    def load_one(row):
        try:
            return decode_project(row)
        except Unavailable as exc:
            return exc

    def silent_mix(row):
        # A silent downmix can hide two individually audible, opposing channels.
        # Keep a silent placeholder so that only the channel matcher can accept it.
        for index in range(2):
            try:
                probe = channel(Audio(row["id"], 0, np.empty(0)), index)
                return Audio(row["id"], probe.source_start, np.zeros_like(probe.samples))
            except Unavailable as exc:
                if str(exc) == "source_changed_during_decode":
                    raise
        raise Unavailable("silence_or_very_quiet")

    def project_rows():
        # Bound retained decoded clips to a single batch plus the anchor/bridge.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for i in range(0, min(len(selected_rows), MAX_ITEMS), 4):
                batch = selected_rows[i:min(i+4, MAX_ITEMS)]
                started = time.monotonic()
                decoded = list(pool.map(load_one, batch))
                timings["decode"] += time.monotonic() - started
                yield from zip(batch, decoded)
        for row in selected_rows[MAX_ITEMS:]:
            yield row, Unavailable("batch_decode_limit")

    def estimate_pair(ref, audio, support=None):
        nonlocal channel_attempts
        error = None
        fallback = None
        try:
            if project:
                if ref.path is None or audio.path is None:
                    raise Unavailable("silence_or_very_quiet")
                fallback = project_estimate(ref, audio, search, timings, reviews, support,
                                            include_windows=include_project_windows)
            else:
                fallback = estimate_with_evidence(ref, audio, support=support)
            detail = fallback[1] or {}
            weak_project = (project and (fallback[0][1] < .2
                                         or detail.get("refinedSpanMs", 0) > 8))
            if detail.get("mode") != "full_range_coarse_fallback" and not weak_project:
                return fallback
        except Unavailable as exc:
            if str(exc) == "source_changed_during_decode":
                raise
            error = exc
        # The legacy project search is bounded at 2 kHz. Avoid allocating
        # multiple full-length 8 kHz FFTs for long project sources.
        if project and any(len(x.samples) / (COARSE_RATE if x.path is not None else RATE) > TIMELINE_PREFIX_SECONDS
                           for x in (ref, audio)):
            if fallback is not None:
                return fallback
            raise error
        if channel_attempts >= 32:
            if fallback is not None:
                return fallback
            raise error
        channel_attempts += 1
        def available_channels(which):
            values = []
            for index in range(2):
                try:
                    values.append(channel(which, index))
                except Unavailable as exc:
                    if str(exc) == "source_changed_during_decode":
                        raise
                    values.append(None)
            return values
        candidates = []
        first_channels, second_channels = available_channels(ref), available_channels(audio)
        for i, first in enumerate(first_channels):
            if first is None:
                continue
            for j, second in enumerate(second_channels):
                if second is None:
                    continue
                ranges, observed = [], []
                try:
                    evidence, detail = estimate_with_evidence(first, second, ranges, observed)
                except Unavailable:
                    continue
                # The legacy coarse candidate is preserved separately; only
                # full-resolution, mutually consistent windows can replace it.
                if detail is None and ranges:
                    candidates.append((evidence, ranges, i, j, observed))
        if not candidates or max(c[0][0] for c in candidates) - min(c[0][0] for c in candidates) > 2 * LAG_TOLERANCE:
            if fallback is not None:
                return fallback
            if candidates:
                raise Unavailable("conflicting_channel_matches")
            raise error
        evidence, ranges, i, j, observed = max(candidates, key=lambda c: (c[0][3], c[0][1]))
        details = dict(mode="channel_windows", referenceChannel=i, itemChannel=j,
                       discoveryReferenceId=ref.item_id, discoveryItemId=audio.item_id)
        first, second = first_channels[i], second_channels[j]
        short_length = min(len(first.samples), len(second.samples))
        lower, upper = RATE // 4, short_length - WINDOW - RATE // 4
        count = min(MAX_WINDOWS, (upper-lower) // WINDOW + 1)
        probes = np.linspace(lower, upper, count, dtype=int)
        # All attempted discovery windows are excluded from later validation,
        # including those that did not produce a valid peak.
        mapped = []
        for p in probes:
            ref_pos, item_pos = ((int(p) + evidence[0], int(p))
                                 if len(first.samples) >= len(second.samples)
                                 else (int(p), int(p) - evidence[0]))
            mapped.append(dict(reference=[str(first.source_start + ref_pos*TICKS_PER_SAMPLE),
                                          str(first.source_start + (ref_pos+WINDOW)*TICKS_PER_SAMPLE)],
                               item=[str(second.source_start + item_pos*TICKS_PER_SAMPLE),
                                     str(second.source_start + (item_pos+WINDOW)*TICKS_PER_SAMPLE)]))
        details["discoveryRanges"] = mapped
        matches = []
        for p, delta, score in observed:
            ref_pos, item_pos = ((int(p) + delta, int(p)) if len(first.samples) >= len(second.samples)
                                 else (int(p), int(p) - delta))
            matches.append(dict(reference=[str(first.source_start+ref_pos*TICKS_PER_SAMPLE),
                                           str(first.source_start+(ref_pos+WINDOW)*TICKS_PER_SAMPLE)],
                                item=[str(second.source_start+item_pos*TICKS_PER_SAMPLE),
                                      str(second.source_start+(item_pos+WINDOW)*TICKS_PER_SAMPLE)],
                                offsetTicks=str(delta*TICKS_PER_SAMPLE), score=round(float(score), 6)))
        details["matchedWindows"] = matches
        channel(ref, i)
        channel(audio, j)
        if support is not None:
            support[:] = ranges
        reviews.pop(audio.item_id, None)
        return evidence, details

    attempted = 0
    def media_identity(row):
        try:
            st = Path(row["path"]).stat()
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        except (OSError, TypeError, KeyError):
            return None

    inputs = project_rows() if project else ((row, None) for row in selected_rows)
    for index, (row, loaded) in enumerate(inputs):
        if on_item is not None:
            on_item(index, len(selected_rows), row)      # `index` items are finished
        try:
            if ref_id is not None and index > 0 and anchor is None:
                raise Unavailable("explicit_reference_unavailable")
            if row.get("status") in ("offline", "unsupported"):
                raise Unavailable(row["status"])
            if attempted >= MAX_ITEMS and not source.get("folderRecorderPolicy"):
                raise Unavailable("batch_decode_limit")
            attempted += 1
            identity = media_identity(row)
            decoded_identities[row["id"]] = identity
            if isinstance(loaded, Unavailable):
                if str(loaded) != "silence_or_very_quiet":
                    raise loaded
                loaded = silent_mix(row)
            try:
                audio = loaded if project else decode_fn(row, source["scope"])
            except Unavailable as exc:
                if str(exc) != "silence_or_very_quiet":
                    raise
                audio = silent_mix(row)
            if audio.identity is not None and audio.identity != identity:
                raise Unavailable("source_changed_during_decode")
            if anchor is None:
                anchor = audio
                anchor_identity = identity
                continue
            try:
                support=[]
                evidence, details = estimate_pair(anchor, audio, support=support)
            except Unavailable as exc:
                if str(exc) == "ambiguous_project_offsets":
                    raise Unavailable("insufficient_unique_waveform_agreement") from exc
                # Conflicting, repeated, or drifting direct positions must
                # not be replaced by a chained guess.
                if str(exc) in ("insufficient_unique_waveform_agreement",
                                "verified_windows_too_close", "insufficient_overlap"):
                    deferred.append((row, str(exc), identity))
                    continue
                raise
            matches.append(as_match(audio, evidence, details=details, support=support))
            path = Path(row["path"])
            if ((details is None or project) and row.get("kind") in ("audio", "media")
                    and path.suffix.lower() in RECORDER_SUFFIXES
                    and identity is not None and identity != anchor_identity
                    and len(audio.samples) > len(anchor.samples)
                    and (bridge is None or len(audio.samples) > len(bridge[1].samples))):
                bridge = (identity, audio, evidence)
                bridge_row = row
        except Unavailable as exc:
            unknown.append(dict(itemId=row["id"], reason=str(exc)))

    if on_item is not None:
        on_item(len(selected_rows), len(selected_rows), None)
    bridge_valid = bridge is not None and bridge[0] is not None and media_identity(bridge_row) == bridge[0]
    for row, direct_reason, identity in deferred:
        try:
            if not bridge_valid:
                raise Unavailable(direct_reason)
            if identity is None or media_identity(row) != identity:
                raise Unavailable("source_changed_during_decode")
            audio = decode_project(row) if project else decode_fn(row, source["scope"])
            if media_identity(row) != identity or media_identity(bridge_row) != bridge[0]:
                raise Unavailable("source_changed_during_decode")
            evidence, details = estimate_pair(bridge[1], audio)
            # A relative start derived from two independently verified
            # edges; do not claim direct overlap with the anchor.
            matches.append(as_match(audio, evidence, bridge, details=details))
            reviews.pop(audio.item_id, None)
        except Unavailable as exc:
            unknown.append(dict(itemId=row["id"], reason=str(exc)))
    rank = {row["id"]: index for index, row in enumerate(ordered)}
    matches.sort(key=lambda x: rank[x["itemId"]])
    unknown.sort(key=lambda x: rank[x["itemId"]])
    result["execution"] = dict(
        status=("no_matches" if not matches else "partial" if unknown else "planned"),
        method="waveform", tickRate=str(TICKS_PER_SECOND),
        contentPolicy="proposal-only", anchorId=anchor.item_id if anchor else None,
        matches=matches, unknown=unknown, limitations=flags,
    )
    if project:
        result["execution"]["reviewCandidates"] = list(reviews.values())
        result["execution"]["timingsSeconds"] = {k: round(v, 4) for k, v in timings.items()}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--output", type=Path,
                        help="Create new JSON only; default to stdout.")
    args = parser.parse_args(argv)
    try:
        # Guard even ffmpeg-probe-only calls against oversized manifests.
        if not args.plan.is_file() or args.plan.stat().st_size > 16_000_000:
            raise ValueError("Expected a regular plan JSON file up to 16 MB")
        choice = json.loads(args.plan.read_text(encoding="utf-8-sig"))
        result = json.dumps(plan_sync(choice), ensure_ascii=False, indent=2) + "\n"
        if args.output:
            # O_EXCL prevents replacing a plan, project output, or symlink.
            with args.output.open("x", encoding="utf-8") as destination:
                destination.write(result)
        else:
            sys.stdout.buffer.write(result.encode("utf-8"))
    except (OSError, ValueError) as exc:
        destination = os.environ.get("TIMESYNC_DIAGNOSTIC")
        if destination:
            from engine.diagnostics import write_exception

            write_exception(destination, exc)
            parser.exit(2)
        parser.exit(2, f"TimeSync: {exc}\n")


if __name__ == "__main__":
    main()
