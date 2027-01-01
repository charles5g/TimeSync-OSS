"""Read-only project PCM decoder with a bounded cross-process cache."""
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import time

import numpy as np

from .runtime import cache_dir

COARSE_RATE = 2000
CACHE_BYTES = 256 * 1024 * 1024


def cache_path():
    root = cache_dir() if sys.platform in ("darwin", "win32") else Path.home() / ".cache/TimeSync"
    return Path(os.environ.get("TIMESYNC_WAVEFORM_CACHE", root / "pcm-v1.sqlite"))


def cache_key(path, stat, seconds):
    identity = (str(path.resolve()), stat.st_size, stat.st_mtime_ns,
                stat.st_dev, stat.st_ino, COARSE_RATE, seconds)
    return hashlib.sha256(repr(identity).encode()).hexdigest()


def cached_pcm(key, decode):
    """Use atomic SQLite writes. Cache errors leave decoding available."""
    database = cache_path()
    try:
        database.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(database, timeout=.25)
    except (OSError, sqlite3.Error):
        return decode()
    try:
        try:
            with connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS pcm (key TEXT PRIMARY KEY, samples BLOB, touched INTEGER)"
                )
                row = connection.execute("SELECT samples FROM pcm WHERE key=?", (key,)).fetchone()
                if row is not None:
                    connection.execute("UPDATE pcm SET touched=? WHERE key=?", (time.time_ns(), key))
                    return np.frombuffer(row[0], dtype="<i2")
        except sqlite3.Error:
            return decode()
        samples = decode()
        try:
            with connection:
                connection.execute("INSERT OR IGNORE INTO pcm VALUES (?, ?, ?)",
                                   (key, samples.tobytes(), time.time_ns()))
                # Newest entries win. One transaction makes pruning safe across jobs.
                connection.execute(
                    "DELETE FROM pcm WHERE key IN (SELECT key FROM "
                    "(SELECT key, SUM(length(samples)) OVER (ORDER BY touched DESC, key) AS used "
                    "FROM pcm) WHERE used > ?)", (CACHE_BYTES,)
                )
        except sqlite3.Error:
            pass
        return samples
    finally:
        connection.close()
