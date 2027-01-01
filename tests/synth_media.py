"""Synthetic recorder + camera clips with known truth (no real footage).

The recorder is non-periodic noise shaped like speech: syllable-rate random
envelopes, pauses, and slowly changing band mixes, so no stretch repeats.
Camera clips are cut from it, degraded (gain, filtering, noise, optional
+-0.01 % speed drift) and muxed into tiny black-picture MP4s at 60000/1001.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import shutil
import time

import numpy as np
from scipy import signal
import soundfile as sf

RATE = 16000
FFMPEG = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
EPOCH = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)


@contextmanager
def local_timezone(zone):
    """Set the process and child environment to the fixture's wall-clock zone."""
    if not hasattr(time, "tzset"):
        yield
        return
    previous = os.environ.get("TZ")
    os.environ["TZ"] = zone
    try:
        time.tzset()
        yield
    finally:
        if previous is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = previous
        time.tzset()


def speechlike(seconds, seed):
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    noise = rng.standard_normal(n).astype(np.float32)
    bands = [(200, 600), (600, 1500), (1500, 3400)]
    parts = [signal.sosfilt(signal.butter(2, b, fs=RATE, btype="bandpass", output="sos"), noise)
             for b in bands]
    knots = int(seconds / .12) + 2
    t = np.arange(n) / RATE
    kt = np.arange(knots) * .12
    weights = [np.interp(t, kt, rng.random(knots) ** 2).astype(np.float32) for _ in bands]
    mixed = sum(w * p for w, p in zip(weights, parts))
    syl = rng.random(knots) ** 1.5
    syl[rng.random(knots) < .18] = 0.            # pauses
    env = np.interp(t, kt, syl).astype(np.float32)
    slow = np.interp(t, np.arange(int(seconds / 7) + 2) * 7., .4 + rng.random(int(seconds / 7) + 2)).astype(np.float32)
    out = mixed * env * slow
    return (out / np.abs(out).max() * .8).astype(np.float32)


def degrade(x, seed, *, gain=.5, lowpass=3200, noise=.02, drift=0.):
    rng = np.random.default_rng(seed)
    y = x * gain
    sos = signal.butter(3, lowpass, fs=RATE, btype="lowpass", output="sos")
    y = signal.sosfilt(sos, y)
    if drift:
        # drift=+1e-4 plays the clip 0.01 % slower (longer).
        y = signal.resample(y, int(round(len(y) * (1 + drift)))).astype(np.float32)
    y = y + noise * rng.standard_normal(len(y)).astype(np.float32) * max(1e-3, float(np.std(y)) * 3)
    return np.clip(y, -1, 1).astype(np.float32)


def write_wav(path, samples):
    sf.write(str(path), samples, RATE, subtype="PCM_16")


def add_bext(path, local, time_reference=0):
    """Insert a Broadcast-WAV bext chunk (local wall clock, no zone) before the audio."""
    import struct
    data = bytearray(Path(path).read_bytes())
    fmt_end = 12 + 8 + struct.unpack("<I", data[16:20])[0]
    body = bytearray(602)
    body[0:9] = b"synthetic"
    body[320:330] = local.strftime("%Y-%m-%d").encode()
    body[330:338] = local.strftime("%H:%M:%S").encode()
    body[338:346] = struct.pack("<II", time_reference & 0xFFFFFFFF, time_reference >> 32)
    chunk = b"bext" + struct.pack("<I", len(body)) + bytes(body)
    data[fmt_end:fmt_end] = chunk
    data[4:8] = struct.pack("<I", len(data) - 8)
    Path(path).write_bytes(bytes(data))


def make_mp4(path, samples, *, creation, fps="60000/1001", timecode=None):
    wav = Path(path).with_suffix(".tmp.wav")
    write_wav(wav, samples)
    seconds = len(samples) / RATE
    stamp = creation.isoformat(timespec="microseconds")
    subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c=black:s=160x90:r={fps}", "-i", str(wav),
                    "-t", f"{seconds:.6f}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "96k", "-ar", "48000",
                    *(["-timecode", timecode] if timecode else []),
                    "-metadata", f"creation_time={stamp}", str(path)], check=True)
    wav.unlink()


def build(root, *, minutes=20, seed=11):
    """Create a project folder; returns (root, truth) with truth in seconds."""
    root = Path(root)
    (root / "机位A").mkdir(parents=True)
    (root / "机位B").mkdir()
    (root / "内录/pluraleyes_drift_corrected").mkdir(parents=True)
    recorder = speechlike(minutes * 60, seed)
    write_wav(root / "内录/ZOOM0005.WAV", recorder)
    write_wav(root / "内录/pluraleyes_drift_corrected/ZOOM0005_drift_corrected-0.223.wav", recorder)
    # name -> (folder, start, seconds, gain, lowpass, noise, drift, clock skew seconds)
    plan = {
        "A0001.MP4": ("机位A", 61.0, 75, .5, 3200, .02, 0., 40.),
        "A0002.MP4": ("机位A", 400.5, 90, .3, 2600, .03, 1e-4, 40.),
        "A0003.MP4": ("机位A", 905.25, 60, .7, 3200, .02, 0., 40.),
        "B0001.MP4": ("机位B", 130.0, 120, .4, 3000, .03, -1e-4, -75.),
        "B0002.MP4": ("机位B", 700.0, 80, .25, 2400, .04, 0., -75.),
        "B0003.MP4": ("机位B", 1100.75, 70, .6, 3200, .02, 0., -75.),
    }
    truth = {}
    for i, (name, (folder, start, length, gain, lp, noise, drift, skew)) in enumerate(plan.items()):
        clip = recorder[round(start * RATE):round((start + length) * RATE)]
        samples = degrade(clip, 100 + i, gain=gain, lowpass=lp, noise=noise, drift=drift)
        created = EPOCH + timedelta(seconds=start + skew)
        make_mp4(root / folder / name, samples, creation=created)
        truth[name] = start
    return root, truth


def build_day(root, *, minutes=20):
    """A shooting day: morning (A,B, no recorder), noon (recorder + A,B,C), evening (B,C).

    Returns (root, truth). truth["noon"] maps file -> start in the recorder (s);
    truth["morning"] / truth["evening"] map file -> start inside that scene (s).
    """
    root = Path(root)
    for d in ("机位A", "机位B", "机位C", "内录/pluraleyes_drift_corrected"):
        (root / d).mkdir(parents=True)
    day = datetime(2026, 11, 28, tzinfo=timezone.utc)
    at = lambda h, s: day + timedelta(hours=h, seconds=s)
    skew = {"A": 40., "B": -75., "C": 10.}
    recorder = speechlike(minutes * 60, 11)
    write_wav(root / "内录/ZOOM0005.WAV", recorder)
    write_wav(root / "内录/pluraleyes_drift_corrected/ZOOM0005_drift_corrected-0.223.wav", recorder)
    truth = {"noon": {}, "morning": {}, "evening": {}}
    seed = [200]

    def clip(folder, name, source, start, length, hour, gain, drift=0., lowpass=3000, noise=.03):
        seed[0] += 1
        part = source[round(start * RATE):round((start + length) * RATE)]
        samples = degrade(part, seed[0], gain=gain, lowpass=lowpass, noise=noise, drift=drift)
        make_mp4(root / folder / name, samples, creation=at(hour, start + skew[folder[-1]]))

    noon = [("机位A", "A0101.MP4", 61., 75, .5, 0.), ("机位A", "A0102.MP4", 400.5, 90, .3, 1e-4),
            ("机位B", "B0101.MP4", 130., 120, .4, -1e-4), ("机位B", "B0102.MP4", 700., 80, .25, 0.),
            ("机位C", "C0101.MP4", 300., 100, .6, 0.), ("机位C", "C0102.MP4", 1000., 70, .35, 0.)]
    for folder, name, start, length, gain, drift in noon:
        clip(folder, name, recorder, start, length, 12, gain, drift)
        truth["noon"][name] = start
    morning = speechlike(240, 31)
    for folder, name, start, length, gain in (("机位A", "A0001.MP4", 20., 100, .5), ("机位B", "B0001.MP4", 40., 100, .4)):
        clip(folder, name, morning, start, length, 8, gain)
        truth["morning"][name] = start
    evening = speechlike(240, 47)
    for folder, name, start, length, gain in (("机位B", "B0201.MP4", 10., 80, .4), ("机位C", "C0201.MP4", 30., 80, .55)):
        clip(folder, name, evening, start, length, 18, gain)
        truth["evening"][name] = start
    return root, truth


# Camera clock error (s). Timecodes are record-run counters (A restarts at 00:00:00:00 on every
# clip, B/C/D accumulate), unrelated to the time of day.
LONG_DAY_SKEW = {"A": 0., "B": 496., "C": 901., "D": -120.}   # real clocks were off by +496 and +901 s
LONG_DAY_JUMP = 0.


def build_long_day(root):
    """Four cameras with different clock errors, a 30 min recorder in the middle.

    Scenes (true seconds after 08:00): S1 0 (A,B only), S2 3600 (recorder + all four),
    S3 8400 (B,C,D), S4 12000 (C and the jumped D card only).
    Returns (root, truth); truth[name] = dict(scene, start (s in the scene), drift, jumped).
    """
    root = Path(root)
    for d in ("机位A", "机位B", "机位C", "机位D", "内录/pluraleyes_drift_corrected"):
        (root / d).mkdir(parents=True)
    zone = timezone(timedelta(hours=8))
    day = datetime(2026, 11, 28, 16, 0, 0, tzinfo=zone)          # 08:00 UTC; cameras write +08:00
    recorder = speechlike(1800, 11)
    write_wav(root / "内录/ZOOM0005.WAV", recorder)
    # The recorder carries only a BWF origination wall clock (local, no zone), no creation_time.
    add_bext(root / "内录/ZOOM0005.WAV", (day + timedelta(seconds=3600)).replace(tzinfo=None))
    write_wav(root / "内录/pluraleyes_drift_corrected/ZOOM0005_drift_corrected-0.223.wav", recorder)
    scenes = {"S1": (0., speechlike(240, 31)), "S2": (3600., recorder), "X": (8250., speechlike(100, 77)),
              "Y": (8600., speechlike(40, 91)), "Z": (8700., speechlike(80, 93)),
              "S3": (8400., speechlike(300, 47)), "S4": (12000., speechlike(300, 59))}
    # (scene, camera, start, length, gain, drift); numbers are assigned per camera in shooting order.
    shots = [("S1", "A", 20, 100, .5, 0), ("S1", "B", 50, 100, .4, 0),
             ("X", "A", 0, 60, .5, 0),
             # Two takes sharing only 8 s of sound, and a 13 s take whose last 7 s overlap the tail of a long one.
             ("Y", "B", 0, 14, .5, 0), ("Y", "C", 6, 12, .45, 0),
             ("Z", "A", 0, 60, .5, 0), ("Z", "B", 53, 13, .5, 0),     # X: a clip nothing else hears
             ("S3", "B", 20, 120, .4, 0), ("S3", "C", 60, 120, .5, 0), ("S3", "D", 100, 100, .45, 0),
             ("S4", "C", 20, 100, .5, 0), ("S4", "C", 150, 100, .4, 0),
             ("S4", "D", 10, 100, .45, 0), ("S4", "D", 140, 100, .5, 0)]
    # Short takes (4-12 s) heard only by the recorder.
    shots += [("S2", "B", 1300, 5, .5, 0), ("S2", "D", 1450, 8, .5, 0), ("S2", "A", 1700, 4.5, .5, 0),
              ("S2", "C", 1760, 11, .5, 0)]
    # Recorder scene: every camera shoots a clip about every two minutes, offset
    # from one another, so there are many overlaps; a few carry +-0.01 % drift.
    for n, cam in enumerate("ABCD"):
        for k in range(12):
            start = 30 + n * 29 + k * 140.
            drift = {("A", 3): 1e-4, ("B", 2): -1e-4}.get((cam, k), 0.)
            shots.append(("S2", cam, start, 55 + (k % 3) * 20, .25 + .1 * ((n + k) % 5), drift))
    order = {"S1": 0, "S2": 1, "X": 2, "S3": 3, "Y": 4, "Z": 5, "S4": 6}
    shots.sort(key=lambda x: (x[1], order[x[0]], x[2]))
    counter, truth, tc_clock = {}, {}, {}
    for i, (scene, cam, start, length, gain, drift) in enumerate(shots):
        counter[cam] = counter.get(cam, 0) + 1
        stem = f"{cam}{counter[cam]:04d}"
        base, audio = scenes[scene]
        jumped = cam == "D" and scene == "S4"
        skew = LONG_DAY_SKEW[cam] + (LONG_DAY_JUMP if jumped else 0.)
        part = audio[round(start * RATE):round((start + length) * RATE)]
        samples = degrade(part, 500 + i, gain=gain, lowpass=3000, noise=.03, drift=drift)
        record_run = tc_clock.get(cam, 0.) if cam != "A" else 0.
        tc_clock[cam] = record_run + len(samples) / RATE
        stamp = "%02d:%02d:%02d:00" % (record_run // 3600, record_run // 60 % 60, record_run % 60)
        make_mp4(root / f"机位{cam}" / f"{stem}.MP4", samples, timecode=stamp,
                 creation=day + timedelta(seconds=base + start + skew))
        truth[f"{stem}.MP4"] = dict(scene=scene, start=float(start), drift=drift, jumped=jumped)
    return root, truth


EIGHT_SOURCE_FPS = "60000/1001"


def build_eight_sources(root):
    """Four cameras x two clips, all hearing one 4 minute scene (current-sequence sync fixture).

    Returns (root, truth): truth[name] = start in the scene (s).
    """
    root = Path(root)
    scene = speechlike(240, 71)
    truth = {}
    plan = [("A", 1, 0, 90, .5), ("A", 2, 100, 90, .45), ("B", 1, 12, 90, .4), ("B", 2, 112, 90, .35),
            ("C", 1, 25, 90, .6), ("C", 2, 125, 90, .5), ("D", 1, 40, 90, .45), ("D", 2, 140, 90, .4)]
    for i, (cam, n, start, length, gain) in enumerate(plan):
        (root / f"机位{cam}").mkdir(parents=True, exist_ok=True)
        part = scene[round(start * RATE):round((start + length) * RATE)]
        make_mp4(root / f"机位{cam}" / f"{cam}{n:04d}.MP4",
                 degrade(part, 900 + i, gain=gain, lowpass=3000, noise=.03),
                 creation=EPOCH + timedelta(seconds=start), fps=EIGHT_SOURCE_FPS)
        truth[f"{cam}{n:04d}.MP4"] = float(start)
    return root, truth
