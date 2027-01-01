"""Build and media-tool identity shared by the source and packaged engines."""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys


def source_version(root):
    digest = hashlib.sha256()
    for package in ("engine", "export"):
        for module in sorted((root / package).glob("*.py")):
            digest.update(f"{package}/{module.name}\0".encode())
            digest.update(hashlib.sha256(module.read_bytes()).digest())
    return "source-" + digest.hexdigest()


def build_version():
    if getattr(sys, "frozen", False):
        return (Path(sys._MEIPASS) / "build-version.txt").read_text(encoding="utf-8").strip()
    return source_version(Path(__file__).resolve().parents[1])


BUILD_VERSION = build_version()


def cache_dir(platform=None):
    platform = platform or sys.platform
    if platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "TimeSync"
    return Path.home() / "Library/Caches/TimeSync"


def tool_path(tool):
    if getattr(sys, "frozen", False):
        suffix = ".exe" if os.name == "nt" else ""
        bundled = Path(sys._MEIPASS) / "ffmpeg" / (tool + suffix)
        if bundled.is_file():
            return str(bundled)
        raise FileNotFoundError(tool)
    candidate = shutil.which(tool)
    if candidate:
        return str(Path(candidate).resolve())
    for directory in (Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        candidate = directory / tool
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError(tool)


@lru_cache(maxsize=8)
def _tool_version(path, size, mtime_ns):
    output = subprocess.check_output([path, "-version"], stderr=subprocess.STDOUT, timeout=3)
    return output.decode("utf-8", errors="replace").splitlines()[0]


def tool_version(tool):
    path = Path(tool_path(tool))
    stat = path.stat()
    return _tool_version(str(path), stat.st_size, stat.st_mtime_ns)
