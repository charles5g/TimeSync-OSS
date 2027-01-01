"""Build the platform-native TimeSync onedir bundle."""
import argparse
import json
import shutil
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", type=Path, required=True, help="Directory from build_ffmpeg.sh")
    parser.add_argument("--build-version")
    args = parser.parse_args()
    expected = Path(__file__).with_name("python-version").read_text().strip()
    if ".".join(map(str, sys.version_info[:3])) != expected:
        parser.error(f"Python {expected} is required")
    if not args.build_version:
        args.build_version = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
        ).strip()
        if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT):
            parser.error("use --build-version for a development build")
    if not args.build_version.isascii() or not args.build_version.strip():
        parser.error("build version must be a nonempty ASCII string")
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    version = build / "build-version.txt"
    release = json.loads((ROOT / "app/package.json").read_text(encoding="utf-8"))["version"]
    version.write_text(f"{release}+{args.build_version}\n", encoding="utf-8")
    ffmpeg = args.ffmpeg.resolve()
    suffix = ".exe" if sys.platform == "win32" else ""
    flags = []
    for tool in ("ffmpeg", "ffprobe"):
        path = ffmpeg / (tool + suffix)
        if not path.is_file():
            parser.error(f"missing {tool} binary")
        flags += ["--add-binary", f"{path}:ffmpeg"]
    for name in ("COPYING.LGPLv2.1", "FFmpeg-build.txt"):
        path = ffmpeg / name
        if not path.is_file():
            parser.error(f"missing {name}")
        flags += ["--add-data", f"{path}:ffmpeg"]
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
        "--name", "timesync", "--specpath", str(build),
        "--paths", str(ROOT), "--paths", str(ROOT / "engine"), "--paths", str(ROOT / "export"),
        "--collect-submodules", "engine", "--collect-submodules", "export",
        "--add-data", f"{version}:.", *flags, str(ROOT / "timesync.py"),
    ], cwd=ROOT, check=True)

    if sys.platform == "darwin":
        shutil.copy2(ROOT / "packaging/launch_engine.sh", ROOT / "dist/timesync/launch_engine.sh")


if __name__ == "__main__":
    main()
