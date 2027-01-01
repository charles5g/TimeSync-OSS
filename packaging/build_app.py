#!/usr/bin/env python3
"""Assemble TimeSync from the pinned official Electron distributions."""

import argparse
import hashlib
import json
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "45.8.2"
DIGESTS = {
    "darwin-arm64": "4b70082b29acbb746d1a0d4f20290ca7f988f2c07a29a2082b2b3b88bac79b1e",
    "win32-x64": "995589212d0daceb6e37e828dcc565765c343aba9bf2b7acbc4f912c8b1be3b3",
}
BUNDLE_ID = "local.timesync.app"


def electron_archive(target, local_archive, stage):
    name = f"electron-v{VERSION}-{target}.zip"
    archive = local_archive or stage / name
    if local_archive is None:
        url = f"https://github.com/electron/electron/releases/download/v{VERSION}/{name}"
        curl = "curl.exe" if sys.platform == "win32" else "curl"
        subprocess.run([curl, "--fail", "--silent", "--show-error", "--location",
                        "--connect-timeout", "30", "--retry", "3", url, "-o", str(archive)], check=True)
    with archive.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != DIGESTS[target]:
        raise ValueError(f"Electron checksum mismatch for {name}")
    print(f"Verified SHA-256: {name}", flush=True)
    return archive


def copy_app(resources):
    app = resources / "app"
    (resources / "default_app.asar").unlink()
    shutil.copytree(ROOT / "app", app)
    shutil.copytree(ROOT / "plugin", app / "plugin")


def mac_app(archive, stage, output, version):
    subprocess.run(["ditto", "-x", "-k", str(archive), str(stage)], check=True)
    bundle = stage / "Electron.app"
    contents = bundle / "Contents"
    (contents / "MacOS/Electron").rename(contents / "MacOS/TimeSync")
    info_file = contents / "Info.plist"
    info = plistlib.loads(info_file.read_bytes())
    info.update(CFBundleName="TimeSync", CFBundleDisplayName="TimeSync",
                CFBundleIdentifier=BUNDLE_ID, CFBundleExecutable="TimeSync",
                CFBundleShortVersionString=version, CFBundleVersion=version,
                CFBundleIconFile="electron.icns")
    info_file.write_bytes(plistlib.dumps(info))
    for helper in (contents / "Frameworks").glob("Electron Helper*.app"):
        helper_info = helper / "Contents/Info.plist"
        info = plistlib.loads(helper_info.read_bytes())
        suffix = info["CFBundleIdentifier"].removeprefix("com.github.Electron")
        info.update(CFBundleIdentifier=BUNDLE_ID + suffix,
                    CFBundleName=helper.stem.replace("Electron", "TimeSync", 1),
                    CFBundleDisplayName=helper.stem.replace("Electron", "TimeSync", 1))
        helper_info.write_bytes(plistlib.dumps(info))
    resources = contents / "Resources"
    for notice in ("LICENSE", "LICENSES.chromium.html"):
        shutil.copyfile(stage / notice, resources / notice)
    copy_app(resources)
    bundle = bundle.rename(stage / "TimeSync.app")
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(bundle)], check=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(bundle), output)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(output)], check=True)


def windows_zip(archive, stage, output, engine):
    portable = stage / "TimeSync"
    with ZipFile(archive) as official:
        official.extractall(portable)
    (portable / "electron.exe").rename(portable / "TimeSync.exe")
    (portable / "electron_wer.dll").rename(portable / "TimeSync_wer.dll")
    resources = portable / "resources"
    copy_app(resources)
    shutil.copytree(engine, resources / "engine")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as package:
        for path in sorted(portable.rglob("*")):
            if path.is_file():
                package.write(path, path.relative_to(stage))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=DIGESTS)
    parser.add_argument("output", type=Path)
    parser.add_argument("--electron-archive", type=Path, help="Reuse an official zip after SHA-256 verification.")
    parser.add_argument("--engine", type=Path, help="Path to the Windows onedir engine.")
    args = parser.parse_args()
    app_manifest = ROOT / "app/package.json"
    if not app_manifest.is_file() or not (ROOT / "plugin/index.html").is_file():
        parser.error("app/package.json and plugin/index.html are required")
    version = json.loads(app_manifest.read_text(encoding="utf-8"))["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        parser.error("app/package.json requires a numeric major.minor.patch version")
    if args.target == "win32-x64" and (
        args.engine is None or not (args.engine / "timesync.exe").is_file()
        or not (args.engine / "_internal").is_dir()
    ):
        parser.error("--engine must contain timesync.exe and _internal")
    if args.target == "darwin-arm64" and args.output.exists():
        parser.error("macOS bundle output already exists")
    with tempfile.TemporaryDirectory(prefix="timesync-electron-") as temp:
        stage = Path(temp)
        archive = electron_archive(args.target, args.electron_archive, stage)
        if args.target == "darwin-arm64":
            mac_app(archive, stage, args.output, version)
        else:
            windows_zip(archive, stage, args.output, args.engine)


if __name__ == "__main__":
    main()
