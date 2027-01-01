"""Reuse completed non-preview folder builds with identical inputs."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import zlib

import numpy
import scipy

from engine.runtime import BUILD_VERSION, tool_path, tool_version


def signature(path):
    try:
        stat=path.stat()
    except FileNotFoundError:
        return None
    return [str(path),stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns]


def key_for(plan):
    digest = hashlib.sha256()
    identity = ["clock-units-1", BUILD_VERSION, sys.version, numpy.__version__, scipy.__version__,
                os.environ.get("TZ"), time.tzname]
    for tool in ("ffmpeg", "ffprobe"):
        try:
            identity.append([signature(Path(tool_path(tool))), tool_version(tool)])
        except (FileNotFoundError, subprocess.SubprocessError):
            identity.append(None)
    paths={Path(row["path"]) for row in plan["source"]["items"] if row.get("path")}
    for path in sorted(paths):
        identity.append(signature(path.resolve()))
        identity.append(signature(path.with_name(path.stem+"M01.XML")))
    inputs=json.dumps([identity,plan],sort_keys=True,ensure_ascii=False,separators=(",",":"))
    digest.update(inputs.encode())
    return digest.hexdigest(),inputs


def restore_or_build(cache, plan, out, token, build, progress):
    """Cache only complete read-only builds, with source identity rechecked."""
    try:
        key,inputs=key_for(plan)
        cache=Path(cache)
        cache.parent.mkdir(parents=True,exist_ok=True)
        connection=sqlite3.connect(cache,timeout=.5)
    except (OSError,ValueError,sqlite3.Error):
        return build()
    try:
        try:
            with connection:
                connection.execute("CREATE TABLE IF NOT EXISTS outputs (key TEXT PRIMARY KEY, token TEXT, xml BLOB, receipt BLOB, created INTEGER)")
                hit=connection.execute("SELECT token,xml,receipt FROM outputs WHERE key=?",(key,)).fetchone()
            if hit and hit[0] not in inputs:
                old,xml,receipt=hit
                rendered=zlib.decompress(xml).replace(old.encode(),token.encode())
                report=json.loads(zlib.decompress(receipt).replace(old.encode(),token.encode()))
                if key_for(plan)[0]==key:
                    if progress: progress("cache",1,1,0,1,Path(out).name)
                    with Path(out).open("xb") as file: file.write(rendered)
                    if progress: progress("cache",1,1,1,1,Path(out).name)
                    return report
        except (sqlite3.Error,zlib.error,ValueError):
            pass
        report=build()
        try:
            if token not in inputs and key_for(plan)[0]==key:
                with connection:
                    connection.execute("INSERT OR REPLACE INTO outputs VALUES (?,?,?,?,?)",
                        (key,token,zlib.compress(Path(out).read_bytes(),1),
                         zlib.compress(json.dumps(report,ensure_ascii=False).encode(),1),time.time_ns()))
                    connection.execute("DELETE FROM outputs WHERE key IN (SELECT key FROM outputs ORDER BY created DESC LIMIT -1 OFFSET 12)")
        except (OSError,ValueError,sqlite3.Error):
            pass
        return report
    finally:
        connection.close()
