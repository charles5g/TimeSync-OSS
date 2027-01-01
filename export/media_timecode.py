"""Read source timecode without decoding or modifying media."""
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urlsplit

from engine.runtime import tool_path


def frame_number(code, fps):
    match = re.fullmatch(r"(\d\d):(\d\d):(\d\d)([:;])(\d\d)", code.strip())
    if not match:
        raise ValueError("Invalid source timecode")
    hour, minute, second, separator, frame = match.groups()
    hour, minute, second, frame = map(int, (hour, minute, second, frame))
    nominal = round(fps)
    if hour >= 24 or minute >= 60 or second >= 60 or frame >= nominal:
        raise ValueError("Invalid source timecode")
    total_minutes = hour * 60 + minute
    number = (total_minutes * 60 + second) * nominal + frame
    if separator == ";":
        if nominal not in (30, 60) or fps * 1001 != nominal * 1000:
            raise ValueError("Drop-frame timecode requires 29.97 or 59.94 fps")
        drop = nominal // 15
        if minute % 10 and not second and frame < drop:
            raise ValueError("Invalid dropped timecode label")
        number -= drop * (total_minutes - total_minutes // 10)
    return number, separator == ";"


def local_path(url):
    parts = urlsplit(url)
    if parts.scheme != "file" or parts.netloc.lower() not in ("", "localhost") or parts.query or parts.fragment:
        raise ValueError("Expected a local file URL")
    decoded = unquote(parts.path, errors="strict")
    if decoded.startswith("//") or "\\" in decoded or "\x00" in decoded:
        raise ValueError("Expected a local file URL")
    if os.name == "nt" and re.match(r"^/[A-Za-z]:/", decoded):
        decoded = decoded[1:]
    path = Path(decoded)
    if not path.is_absolute():
        raise ValueError("Expected an absolute media path")
    return path


def probe(path, check_cancel):
    # Metadata only. A file whitelist prevents this subprocess from contacting
    # external hosts even when a malformed container references another input.
    command = [tool_path("ffprobe"), "-v", "error", "-protocol_whitelist", "file",
               "-show_entries", "stream=codec_tag_string,sample_rate:stream_tags=timecode:"
               "format_tags=timecode,time_reference", "-of", "json", "-i", str(path)]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        try:
            for _ in range(150):
                check_cancel()
                try:
                    data, _ = process.communicate(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise ValueError("Source timecode probe timed out")
            if process.returncode:
                raise ValueError("Source timecode probe failed")
            return json.loads(data)
        finally:
            if process.poll() is None:
                process.kill()
