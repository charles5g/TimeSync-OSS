"""What the engine is hearing right now, for the panel to draw.

One JSON object per line in the file named by TIMESYNC_LIVE. Nothing here may
influence or fail a sync: without the variable, or on any write error, it is
silent. Everything sent is measured; the panel invents nothing.
"""
import json
import os
import threading

import numpy as np

_lock = threading.Lock()
_open = (None, None)
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def active():
    return bool(os.environ.get("TIMESYNC_LIVE"))


def send(kind, **data):
    global _open
    path = os.environ.get("TIMESYNC_LIVE")
    if not path:
        return
    with _lock:
        try:
            if _open[0] != path:
                if _open[1]:
                    _open[1].close()
                _open = (path, open(path, "a", encoding="utf-8"))
            _open[1].write(json.dumps(dict(e=kind, **data), ensure_ascii=False, separators=(",", ":")) + "\n")
            _open[1].flush()
        except (OSError, ValueError):
            pass


def envelope(samples, points):
    """Loudness outline, one base-36 digit per point, relative to the loudest one."""
    x = np.asarray(samples)
    size = len(x) // points
    if size < 1:
        return ""
    # 64 evenly spread samples describe a step well enough to draw it.
    x = x[:size * points].reshape(points, size)[:, ::max(1, size // 64)].astype(np.float32)
    level = np.sqrt((x * x).mean(1))
    top = level.max()
    if not top > 0:
        return "0" * points
    return "".join(DIGITS[int(v)] for v in np.round(35 * np.sqrt(level / top)))
