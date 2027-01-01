#!/usr/bin/env python3
"""Install this checkout as the one TimeSync panel in Premiere Pro (macOS). Quit Premiere first."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
EXTENSIONS = Path.home() / "Library/Application Support/Adobe/CEP/extensions"


def install(extensions, python):
    """Copy the panel beside the installed one, then swap, so a failure leaves the old panel working."""
    target, fresh, old = (extensions / name for name in ("TimeSync", ".TimeSync-new", ".TimeSync-old"))
    if target.is_symlink():
        raise ValueError(f"{target} is a link; remove it first")
    extensions.mkdir(parents=True, exist_ok=True)
    if old.exists() and not target.exists():
        old.rename(target)
    for leftover in (fresh, old):
        shutil.rmtree(leftover, ignore_errors=True)
    shutil.copytree(REPO / "plugin", fresh)
    pin = json.dumps({"repo": str(REPO), "python": python}, ensure_ascii=False)
    (fresh / "simple-preview-config.js").write_text(f"window.TimeSyncPinnedSolver=Object.freeze({pin});\n")
    if target.exists():
        target.rename(old)
    try:
        fresh.rename(target)
    except OSError:
        if old.exists():
            old.rename(target)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extensions", type=Path, default=EXTENSIONS)
    parser.add_argument("--python", default=sys.executable, help="Python with numpy, scipy and soundfile")
    args = parser.parse_args()
    if subprocess.run(["pgrep", "-f", "MacOS/Adobe Premiere Pro"], stdout=subprocess.DEVNULL).returncode == 0:
        parser.exit(1, "Quit Premiere Pro first.\n")
    if subprocess.run([args.python, "-c", "import numpy, scipy, soundfile"]).returncode:
        parser.exit(1, f"{args.python} is missing numpy, scipy or soundfile.\n")
    print(install(args.extensions, args.python))


if __name__ == "__main__":
    main()
