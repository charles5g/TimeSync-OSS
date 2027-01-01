#!/usr/bin/env python3
"""Verify an extracted TimeSync package without installing it."""

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

MAC_ENGINE = Path("Library/Application Support/TimeSync/engine/timesync")
CEP = Path("Library/Application Support/Adobe/CEP/extensions/TimeSync")
RESOLVE = Path("Library/Application Support/Blackmagic Design/DaVinci Resolve/"
               "Workflow Integration Plugins/com.timesync.resolve")
MAC_APP = Path("Applications/TimeSync.app")


def require(root, files):
    for relative in files:
        if not (root / relative).is_file():
            raise RuntimeError(f"Missing package file: {relative}")


def mac_paths(package, stage):
    expanded = stage / "expanded"
    subprocess.run(["pkgutil", "--expand-full", str(package), str(expanded)], check=True)
    payload = expanded / "Payload"
    require(payload, [MAC_ENGINE, CEP / "CSXS/manifest.xml", CEP / "index.html",
                      RESOLVE / "manifest.xml", RESOLVE / "ui/index.html",
                      MAC_APP / "Contents/Resources/electron.icns",
                      MAC_APP / "Contents/Resources/LICENSE",
                      MAC_APP / "Contents/Resources/LICENSES.chromium.html"])
    contents = payload / MAC_APP / "Contents"
    with (contents / "Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    resources = contents / "Resources"
    manifest = json.loads((resources / "app/package.json").read_text(encoding="utf-8"))
    expected = {"CFBundleIdentifier": "local.timesync.app", "CFBundleExecutable": "TimeSync",
                "CFBundleShortVersionString": manifest["version"], "CFBundleVersion": manifest["version"],
                "CFBundleIconFile": "electron.icns"}
    for key, value in expected.items():
        if info.get(key) != value:
            raise RuntimeError(f"Unexpected macOS bundle metadata: {key}")
    subprocess.run(["codesign", "--verify", "--deep", "--strict",
                    str(payload / MAC_APP)], check=True)
    for component in (MAC_APP, MAC_ENGINE.parent, CEP, RESOLVE):
        print(f"pkgutil --expand-full: {component}", flush=True)
    return contents / "MacOS/TimeSync", payload / MAC_ENGINE, resources


def windows_paths(package, stage):
    with ZipFile(package) as archive:
        archive.extractall(stage)
    portable = stage / "TimeSync"
    require(portable, ["LICENSE", "LICENSES.chromium.html", "TimeSync_wer.dll"])
    return (portable / "TimeSync.exe", portable / "resources/engine/timesync.exe",
            portable / "resources")


def launch(binary, args, env, cwd):
    result = subprocess.run([str(binary), *args], env=env, cwd=cwd, timeout=90,
                            text=True, encoding="utf-8", errors="replace",
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"{binary.name} {args} failed ({result.returncode}):\n{result.stdout}")
    print(result.stdout, end="", flush=True)
    return result.stdout


def verify(package, stage):
    windows = package.suffix.lower() == ".zip"
    extract = windows_paths if windows else mac_paths
    app, engine, resources = extract(package, stage)
    require(resources, ["app/package.json", "app/main.js", "app/preload.js", "app/plugin/index.html"])
    if not app.is_file() or not engine.is_file():
        raise RuntimeError("Missing packaged application or engine executable")

    isolated = stage / "isolated"
    isolated.mkdir()
    system_path = str(Path(os.environ["SystemRoot"]) / "System32") if windows else "/usr/bin:/bin"
    environment = {**os.environ, "PATH": system_path, "HOME": str(isolated),
                   "APPDATA": str(isolated), "LOCALAPPDATA": str(isolated),
                   "USERPROFILE": str(isolated), "XDG_CONFIG_HOME": str(isolated),
                   "CFFIXED_USER_HOME": str(isolated),
                   "TMPDIR": str(isolated), "TEMP": str(isolated), "TMP": str(isolated)}
    for variable in ("NODE_OPTIONS", "NODE_PATH", "ELECTRON_RUN_AS_NODE", "ELECTRON_NO_ASAR"):
        environment.pop(variable, None)
    for tool in ("node", "npm", "electron"):
        if shutil.which(tool, path=system_path):
            raise RuntimeError(f"Unexpected {tool} on runtime PATH")
    print("Runtime PATH contains no node, npm or electron", flush=True)
    launch(engine, ["selftest"], environment, isolated)
    export_help = launch(engine, ["export", "--help"], environment, isolated)
    if "usage: timesync export " not in export_help:
        raise RuntimeError("The packaged engine did not expose the export command")
    profile = isolated / "profile"
    output = launch(app, [f"--user-data-dir={profile}"],
                    {**environment, "TIMESYNC_APP_SMOKE": "1"}, isolated)
    if "TIMESYNC_APP_SMOKE_OK" not in output.splitlines():
        raise RuntimeError("TimeSync exited without confirming renderer initialization")
    print(f"{package.name}: {package.stat().st_size:,} bytes", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--extract-to", type=Path, help="Retain the verified extraction in a new directory")
    args = parser.parse_args()
    if args.extract_to is not None:
        args.extract_to.mkdir(parents=True)
        verify(args.package.resolve(), args.extract_to.resolve())
        return
    with tempfile.TemporaryDirectory(prefix="timesync-app-verify-") as temp:
        verify(args.package.resolve(), Path(temp))


if __name__ == "__main__":
    main()
