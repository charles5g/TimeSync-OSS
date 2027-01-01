"""Read camera LPCM straight from MP4/MOV sample tables, without a decoder process.

Read-only. Returns None whenever the file is not plain LPCM with a trivial edit
list; the caller then falls back to ffmpeg.
"""
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import os
import struct

import numpy as np

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts"}
PCM = {b"sowt": "<", b"twos": ">", b"ipcm": None, b"lpcm": None, b"in24": ">"}


def _read_at(fd, size, offset):
    """Read up to size bytes at offset using a descriptor owned by the caller."""
    pread = getattr(os, "pread", None)
    if pread is None and size:
        os.lseek(fd, offset, os.SEEK_SET)
    chunks = []
    while size:
        # Windows os.read() accepts at most a signed int of bytes per call.
        count = min(size, 1 << 30)
        data = pread(fd, count, offset) if pread is not None else os.read(fd, count)
        if not data:
            break
        chunks.append(data)
        size -= len(data)
        offset += len(data)
    return b"".join(chunks)


def _boxes(data, start, end):
    while start + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, start)
        head = 8
        if size == 1:
            size, head = struct.unpack_from(">Q", data, start + 8)[0], 16
        elif size == 0:
            size = end - start
        if size < head or start + size > end:
            return
        yield kind, start + head, start + size
        start += size


def _moov(fd, size):
    at = 0
    while at + 8 <= size:
        head = _read_at(fd, 16, at)
        if len(head) < 8:
            return None
        n, kind = struct.unpack_from(">I4s", head)
        if n == 1:
            n = struct.unpack_from(">Q", head, 8)[0]
        elif n == 0:
            n = size - at
        if n < 8:
            return None
        if kind == b"moov":
            return _read_at(fd, n, at)[8:]
        at += n
    return None


def _tracks(moov):
    for kind, lo, hi in _boxes(moov, 0, len(moov)):
        if kind != b"trak":
            continue
        found, todo = {}, [(lo, hi)]
        while todo:
            for k, a, b in _boxes(moov, *todo.pop()):
                if k in CONTAINERS:
                    todo.append((a, b))
                else:
                    found.setdefault(k, (a, b))
        yield found


def layout(path):
    """(reason, None) or (None, table) for the first audio track."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        moov = _moov(fd, os.fstat(fd).st_size)
    finally:
        os.close(fd)
    if moov is None:
        return "no_moov", None
    for box in _tracks(moov):
        if b"hdlr" not in box or moov[box[b"hdlr"][0] + 8:box[b"hdlr"][0] + 12] != b"soun":
            continue
        a, _ = box[b"stsd"]
        codec = moov[a + 12:a + 16]
        if codec not in PCM:
            return "codec_" + codec.decode("latin1"), None
        version, = struct.unpack_from(">H", moov, a + 24)
        channels, bits = struct.unpack_from(">HH", moov, a + 32)
        rate = struct.unpack_from(">I", moov, a + 40)[0] >> 16
        endian = PCM[codec]
        if endian is None:
            at = moov.find(b"pcmC", a, box[b"stsd"][1])
            if codec != b"ipcm" or at < 0 or version != 0:
                return "pcm_layout", None
            endian, bits = ("<" if moov[at + 8] & 1 else ">"), moov[at + 9]
        if version not in (0, 1) or bits not in (16, 24) or rate % 8000 or not channels:
            return "pcm_layout", None
        if b"elst" in box:
            e = box[b"elst"][0]
            v, n = moov[e], struct.unpack_from(">I", moov, e + 4)[0]
            first = struct.unpack_from(">q" if v else ">i", moov, e + (16 if v else 12))[0]
            if n != 1 or first != 0:
                return "edit_list", None
        a, _ = box.get(b"stco") or box[b"co64"]
        n, = struct.unpack_from(">I", moov, a + 4)
        offsets = np.frombuffer(moov, ">u4" if b"stco" in box else ">u8", n, a + 8).astype(np.int64)
        a, _ = box[b"stsc"]
        m, = struct.unpack_from(">I", moov, a + 4)
        runs = np.frombuffer(moov, ">u4", 3 * m, a + 8).reshape(m, 3).astype(np.int64)
        counts = np.repeat(runs[:, 1], np.diff(np.append(runs[:, 0] - 1, n)))
        return None, dict(offsets=offsets, counts=counts, frame=channels * bits // 8,
                          channels=channels, bits=bits, rate=rate, endian=endian)
    return "no_audio", None


def read_mono(path, table):
    """Whole track as mono float32 at the native rate."""
    size = table["counts"] * table["frame"]
    offsets = table["offsets"]
    cut = np.flatnonzero(offsets[1:] != offsets[:-1] + size[:-1]) + 1
    starts, stops = np.append(0, cut), np.append(cut, len(offsets))
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        raw = b"".join(_read_at(fd, int(size[i:j].sum()), int(offsets[i])) for i, j in zip(starts, stops))
    finally:
        os.close(fd)
    if len(raw) != size.sum():
        raise OSError("short read")
    if table["bits"] == 16:
        x = np.frombuffer(raw, table["endian"] + "i2").astype(np.float32) / 32768
    else:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        hi, mid = (b[:, 2], b[:, 1]) if table["endian"] == "<" else (b[:, 0], b[:, 1])
        x = ((hi.astype(np.int8).astype(np.int16) << 8) | mid).astype(np.float32) / 32768
    return x.reshape(-1, table["channels"]).mean(1)


def _stamp(seconds):
    """ffprobe's six-decimal duration text, exactly."""
    whole, micro = divmod(round(seconds * 1000000), 1000000)
    return f"{whole}.{micro:06d}"


def probe(path):
    """What `ffprobe` reports for a camera MP4/MOV with LPCM sound, or None.

    Only the index is read, so a thousand clips take a fraction of a second.
    Anything out of the ordinary returns None and goes to ffprobe.
    """
    reason, sound = layout(path)
    if sound is None:
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        moov = _moov(fd, os.fstat(fd).st_size)
        created = None
        for kind, lo, _ in _boxes(moov, 0, len(moov)):
            if kind == b"mvhd":
                created = struct.unpack_from(">Q", moov, lo + 4)[0] if moov[lo] else struct.unpack_from(">I", moov, lo + 4)[0]
        video, audio, timecode, count = None, None, None, 0
        for box in _tracks(moov):
            kind = moov[box[b"hdlr"][0] + 8:box[b"hdlr"][0] + 12]
            at = box[b"mdhd"][0]
            scale, duration = (struct.unpack_from(">IQ", moov, at + 20) if moov[at] else struct.unpack_from(">II", moov, at + 12))
            entry = box[b"stsd"][0] + 8
            if kind == b"vide":
                if video or not duration:
                    return None
                a = box[b"stsz"][0]
                frames = struct.unpack_from(">I", moov, a + 8)[0]
                width, height = struct.unpack_from(">HH", moov, entry + 32)
                rate = Fraction(frames * scale, duration)
                video = dict(codec_type="video", width=width, height=height,
                             avg_frame_rate=f"{rate.numerator}/{rate.denominator}",
                             duration=_stamp(Fraction(duration, scale)), tags={})
            elif kind == b"soun":
                count += 1
                audio = audio or dict(codec_type="audio", sample_rate=str(sound["rate"]), channels=sound["channels"],
                                      avg_frame_rate="0/0", duration=_stamp(Fraction(duration, scale)), tags={})
            elif kind == b"tmcd":
                flags, _, _, base = struct.unpack_from(">IIIB", moov, entry + 20)
                where = (struct.unpack_from(">I", moov, box[b"stco"][0] + 8) if b"stco" in box
                         else struct.unpack_from(">Q", moov, box[b"co64"][0] + 8))[0]
                n, = struct.unpack(">I", _read_at(fd, 4, where))
                if flags & 1 or not base:
                    return None                              # drop-frame counting: leave it to ffprobe
                s = n // base
                timecode = "%02d:%02d:%02d:%02d" % (s // 3600 % 24, s // 60 % 60, s % 60, n % base)
    finally:
        os.close(fd)
    if not video or not audio:
        return None
    when = (datetime(1904, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=created)).strftime("%Y-%m-%dT%H:%M:%S.000000Z") \
        if created else None
    return dict(seconds=max(Fraction(video["duration"]), Fraction(audio["duration"])), video=video, audio=audio,
                audio_streams=count, creation_time=when, bwf=None, timecode=timecode)
