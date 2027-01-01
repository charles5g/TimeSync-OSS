"""Process-safe section analysis for folder builds."""
import time
from threading import Lock
from pathlib import Path
import numpy as np

from .folder_project import nominate as nominate_project
from .job_decode_cache import DecodeCache
from .landmark_pairs import nominate as nominate_landmarks
from .local_pairs import nearby_camera_pairs
from .manual_sync import decode, plan_sync, read_pcm, media_signature, RATE
from .recorder_locator import read_audio


def analyze_section(rows, fps, source, status_path=None):
    timings={}
    diagnostics={}
    next_note=0.
    prefixes={}
    prefix_bytes=0
    prefix_limit=128*1024*1024
    prefix_lock=Lock()
    def observe(path):
        nonlocal next_note
        now=time.monotonic()
        if status_path is not None and now>=next_note:
            next_note=now+.5
            try: Path(status_path).write_text(Path(path).name,encoding="utf-8")
            except OSError: pass

    def decode_observed(row,scope):
        observe(row.get("path",""))
        return decode(row,scope,pcm_reader=remember_prefix)

    def remember_prefix(path,start,seconds,rate,fmt,identity):
        nonlocal prefix_bytes
        pcm=read_pcm(path,start,seconds,rate,fmt,identity)
        key=path,start
        prefix=pcm[:55*RATE]
        with prefix_lock:
            if key not in prefixes and prefix_bytes+prefix.nbytes<=prefix_limit:
                prefixes[key]=identity,prefix.copy()
                prefix_bytes+=prefix.nbytes
        return pcm

    def read_observed(row,start,seconds):
        nonlocal prefix_bytes
        observe(row["path"])
        path=Path(row["path"])
        with prefix_lock:
            cached=prefixes.pop((path,start),None)
            if cached is not None:
                prefix_bytes-=cached[1].nbytes
        if cached is not None:
            identity,prefix=cached
            expected=int(float(f"{seconds:.6f}")*RATE+.5)
            if (len(prefix)>=expected and media_signature(path.stat())==identity
                    and np.isfinite(prefix[:expected]).all()):
                return prefix[:expected]
        return read_audio(row,start,seconds)

    audio=DecodeCache(decoder=decode_observed)
    try:
        seeds=[r["seed"] for r in rows]
        started=time.monotonic()
        audio.prewarm(seeds,"timeline")
        timings["timeline_decode_prewarm"]=time.monotonic()-started
        started=time.monotonic()
        plan=dict(version=2,source={**source,"items":seeds})
        execution=plan_sync(plan,decode_fn=audio)["execution"] if rows else {}
        timings["timeline_match"]=time.monotonic()-started
        started=time.monotonic()
        compared=set()
        matches=[*nearby_camera_pairs(rows,fps,execution,diagnostics=diagnostics,decode_fn=audio,compared=compared),
                 *nominate_landmarks(rows,fps,reader=read_observed,diagnostics=diagnostics,observe=observe,compared=compared)]
        timings["local_and_landmark"]=time.monotonic()-started
        diagnostics["job_decode_cache"]=dict(hits=audio.hits,misses=audio.misses,bytes=audio.size)
        return execution,matches,timings,diagnostics,compared
    finally:
        audio.close()


def analyze_project(rows,fps):
    diagnostics=dict(searched=0,excluded=0,attempts=[],
                     seconds=dict(decode=0.,coarse=0.,refine=0.))
    return nominate_project(rows,fps,diagnostics),diagnostics
