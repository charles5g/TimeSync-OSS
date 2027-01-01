"""Broadcast WAV start time (bext chunk) and local-clock conversion.

A field recorder writes OriginationDate / OriginationTime as *local* wall
clock without a time zone, plus TimeReference (samples since midnight of that
time, usually zero for free-run recorders and non-zero for timecode-jammed
ones). Camera metadata is zoned. recorder_epoch() puts both on one axis.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import struct


def read_bext(path, limit=1 << 20):
    """Return dict(date, time, time_reference, sample_rate) or None. Reads only headers."""
    try:
        with Path(path).open("rb") as f:
            head = f.read(12)
            if head[:4] not in (b"RIFF", b"RF64", b"BW64") or head[8:12] != b"WAVE":
                return None
            sample_rate, bext = None, None
            while f.tell() < limit:
                header = f.read(8)
                if len(header) < 8:
                    break
                tag, size = header[:4], struct.unpack("<I", header[4:])[0]
                if tag == b"fmt ":
                    body = f.read(size)
                    if len(body) >= 8:
                        sample_rate = struct.unpack("<I", body[4:8])[0]
                elif tag == b"bext":
                    bext = f.read(min(size, 4096))
                    break
                elif tag == b"data":
                    break                      # bext precedes the audio in practice
                else:
                    f.seek(size, 1)
                if size % 2 and tag != b"bext":
                    f.seek(1, 1)
    except OSError:
        return None
    if bext is None or len(bext) < 338:
        return None
    text = lambda b: b.split(b"\0")[0].decode("ascii", "ignore").strip()
    date, clock = text(bext[320:330]), text(bext[330:338])
    low, high = struct.unpack("<II", bext[338:346]) if len(bext) >= 346 else (0, 0)
    if not re.fullmatch(r"\d{4}[-:/]\d{2}[-:/]\d{2}", date) or not re.fullmatch(r"\d{2}[-:.]\d{2}[-:.]\d{2}", clock):
        return None
    return dict(date=re.sub(r"[:/]", "-", date), time=re.sub(r"[.-]", ":", clock),
                time_reference=low | high << 32, sample_rate=sample_rate)


def zone_offset_seconds(text, default=None):
    """UTC offset written in an ISO timestamp ('...+08:00'); None for 'Z'/naive."""
    m = re.search(r"([+-])(\d{2}):?(\d{2})$", (text or "").strip())
    if not m or (text or "").strip().endswith("Z"):
        return default
    return (1 if m[1] == "+" else -1) * (int(m[2]) * 3600 + int(m[3]) * 60)


def recorder_epoch(bext, utc_offset_seconds, *, use_time_reference=True):
    """Epoch seconds of the recording's first sample.

    The origination wall clock is *local*: subtract the local UTC offset
    (taken from the cameras' own zoned metadata, else the system zone).
    TimeReference: when it is the samples-since-midnight of the same moment
    (within 5 s of OriginationTime) it only refines the sub-second part;
    otherwise it is treated as an offset and added to the start.
    """
    naive = datetime.strptime(bext["date"] + " " + bext["time"], "%Y-%m-%d %H:%M:%S")
    local_as_utc = naive.replace(tzinfo=timezone.utc).timestamp()
    start = local_as_utc - utc_offset_seconds
    ref, rate = bext.get("time_reference") or 0, bext.get("sample_rate")
    if use_time_reference and ref and rate:
        seconds = ref / rate
        origin_tod = naive.hour * 3600 + naive.minute * 60 + naive.second
        if abs(seconds - origin_tod) <= 5:
            start += seconds - origin_tod           # same moment: only adds sub-second precision
        else:
            start += seconds                        # an offset from the origination time
    return start


def system_offset_seconds(epoch):
    return datetime.fromtimestamp(epoch).astimezone().utcoffset() // timedelta(seconds=1)
