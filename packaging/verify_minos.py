#!/usr/bin/env python3
"""Reject macOS package payloads with missing or too-new Mach-O deployment targets."""
import argparse
from pathlib import Path
import re
import subprocess
import sys

LIMIT = (13, 0, 0)
MAGICS = {bytes.fromhex(magic) for magic in (
    "feedface", "cefaedfe", "feedfacf", "cffaedfe",
    "cafebabe", "bebafeca", "cafebabf", "bfbafeca",
)}
ENGINE = Path("Library/Application Support/TimeSync/engine")
REQUIRED = {
    Path("Applications/TimeSync.app/Contents/MacOS/TimeSync"),
    ENGINE / "timesync",
    ENGINE / "_internal/ffmpeg/ffmpeg",
    ENGINE / "_internal/ffmpeg/ffprobe",
}


def capture(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT)


def deployment_target(path, arch):
    commands = capture("vtool", "-arch", arch, "-show-build", path)
    targets = []
    for block in re.split(r"(?m)^Load command \d+\s*$", commands)[1:]:
        if re.search(r"(?m)^\s*cmd LC_BUILD_VERSION\s*$", block):
            if not re.search(r"(?mi)^\s*platform (?:macos|1)\s*$", block):
                raise ValueError("LC_BUILD_VERSION does not target macOS")
            field = "minos"
        elif re.search(r"(?m)^\s*cmd LC_VERSION_MIN_MACOSX\s*$", block):
            field = "version"
        else:
            continue
        match = re.search(rf"(?m)^\s*{field} (\d+\.\d+(?:\.\d+)?)\s*$", block)
        if not match:
            raise ValueError("invalid deployment target")
        targets.append(match[1])
    if len(targets) != 1:
        raise ValueError(f"expected one macOS deployment target, found {len(targets)}")
    return targets[0]


def verify(root):
    required = REQUIRED.copy()
    files = slices = failures = 0

    def fail(relative, reason):
        nonlocal failures
        failures += 1
        print(f"ERROR {relative}: {reason}", flush=True)

    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_symlink():
            if not path.resolve().is_relative_to(root) or not path.exists():
                fail(relative, "symlink target missing or outside payload")
            continue
        if not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                if stream.read(4) not in MAGICS:
                    continue
            files += 1
            arches = capture("lipo", "-archs", path).split()
            if not arches or (relative in required and "arm64" not in arches):
                raise ValueError("missing required architecture")
            required.discard(relative)
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            fail(relative, exc)
            continue
        for arch in arches:
            slices += 1
            try:
                target = deployment_target(path, arch)
                parts = tuple(map(int, target.split(".")))
                if (parts + (0,) * (3 - len(parts))) > LIMIT:
                    raise ValueError(f"minos {target} exceeds 13.0")
                print(f"{relative} [{arch}] minos={target}")
            except (OSError, subprocess.CalledProcessError, ValueError) as exc:
                fail(f"{relative} [{arch}]", exc)
    for relative in sorted(required):
        fail(relative, "missing verifiable required Mach-O")
    print(f"Mach-O files={files}, slices={slices}, failures={failures}")
    return failures == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    sys.exit(0 if verify(parser.parse_args().payload.resolve()) else 1)
