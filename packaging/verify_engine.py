"""Exercise a native bundle and compare against a reference CLI where supported."""
import argparse
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import time
from xml.etree import ElementTree as ET

import psutil


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def positions(path):
    rows = []
    for sequence in ET.parse(path).iter("sequence"):
        for kind in ("video", "audio"):
            for lane, track in enumerate(sequence.findall(f"./media/{kind}/track"), 1):
                for clip in track.findall("clipitem"):
                    rows.append([len(rows), kind, lane, *(
                        clip.findtext(key) for key in ("name", "start", "end", "in", "out")
                    )])
    return rows


class Engine:
    def __init__(self, location, tools=None):
        self.location = location
        self.tools = tools

    @property
    def packaged(self):
        return self.tools is None

    def invocation(self, subcommand, args, work):
        env = os.environ.copy()
        for key in ("PYTHONHOME", "PYTHONPATH", "TIMESYNC_LIVE"):
            env.pop(key, None)
        system = str(Path(os.environ["SystemRoot"]) / "System32") if os.name == "nt" else ""
        env.update(
            PATH=system if self.packaged else os.pathsep.join(filter(None, (str(self.tools), system))),
            TZ="UTC",
            TIMESYNC_FOLDER_PROBE_CACHE=str(work / "probes.sqlite3"),
            TIMESYNC_FOLDER_RESULT_CACHE=str(work / "results.sqlite3"),
            TIMESYNC_PCM8K_CACHE=str(work / "pcm"),
            TIMESYNC_WAVEFORM_CACHE=str(work / "waveform.sqlite3"),
        )
        if self.packaged:
            command = [self.location, subcommand, *args]
            if shutil.which("python3", path=env["PATH"]) or shutil.which("ffmpeg", path=env["PATH"]):
                raise RuntimeError("Packaged acceptance requires a Python and FFmpeg-free PATH")
        elif subcommand in ("scan", "build"):
            command = [sys.executable, self.location / "export/folder_sync.py", subcommand, *args]
        elif subcommand == "estimate":
            command = [sys.executable, self.location / "engine/manual_sync.py", *args]
        else:
            command = [sys.executable, self.location / "export/manual_timeline.py", *args]
        if sys.platform == "darwin":
            command = ["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default) (deny network*)", *command]
        return [str(arg) for arg in command], env

    def run(self, subcommand, args, work, *, timeout=30):
        command, env = self.invocation(subcommand, args, work)
        started = time.perf_counter()
        proc = subprocess.run(command, env=env, cwd=work, capture_output=True, timeout=timeout)
        if proc.returncode:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"{subcommand} exited with status {proc.returncode}: {detail}")
        return time.perf_counter() - started, proc.stdout

    def scan(self, fixture, work):
        work.mkdir()
        report = work / "scan.json"
        self.run("scan", [fixture, "--output", report], work)
        data = read_json(report)
        if data.get("files") != 8:
            raise RuntimeError("Expected eight synthetic media files")
        result = work / "plan.json"
        result.write_text(json.dumps(data["plan"]), encoding="utf-8")
        return result

    def export(self, kind, plan, work, mode=None):
        work.mkdir()
        output = work / f"TimeSync-{mode or 'chronology'}-1797650625490-m0test.xml"
        report = work / "report.json"
        progress = work / "progress.jsonl"
        args = [plan, output, "--report", report, "--progress", progress]
        if kind == "sync":
            args += ["--output-here"]
            if not self.packaged or mode != "sync":
                args += ["--mode", mode]
        elapsed, _ = self.run(kind, args, work)
        info = read_json(report)
        events = [json.loads(line) for line in progress.read_text(encoding="utf-8").splitlines()]
        if not events or events[-1]["stage"] != "end" or "error" in info:
            raise RuntimeError(f"{kind} job did not finish successfully")
        if mode == "sync" and not info.get("placements"):
            raise RuntimeError("No sync placements were reported")
        if kind == "build":
            live = [json.loads(line) for line in progress.with_suffix(".jsonl.live").read_text(
                encoding="utf-8").splitlines()]
            if not {"clips", "wave", "clocks"} <= {row["e"] for row in live}:
                raise RuntimeError("Build did not emit the legacy live stream")
        return elapsed, positions(output)


def check_cancel(engine, plan, work):
    work.mkdir()
    output = work / "TimeSync-sync-1797650625490-m0test.xml"
    report, progress, flag = (work / name for name in ("report.json", "events.jsonl", "cancel"))
    command, env = engine.invocation("sync", [plan, output, "--output-here", "--report", report,
                                              "--progress", progress, "--cancel", flag], work)
    with subprocess.Popen(command, env=env, cwd=work, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as proc:
        children = {}
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and proc.poll() is None:
                for child in psutil.Process(proc.pid).children(recursive=True):
                    children[child.pid] = child
                if children and progress.is_file() and progress.stat().st_size > 0:
                    break
                time.sleep(.005)
            else:
                raise RuntimeError("No owned decoder child was observed during sync progress")
            started = time.monotonic()
            flag.write_text('{"cancel":true}', encoding="utf-8")
            proc.wait(timeout=2)
            remaining = max(0, 2 - (time.monotonic() - started))
            _, alive = psutil.wait_procs(list(children.values()), timeout=remaining)
            elapsed = time.monotonic() - started
            if elapsed > 2 or alive or proc.returncode == 0 or output.exists() or report.exists():
                raise RuntimeError("Cancelled sync left an output, running child, or exceeded 2 seconds")
            if any(work.glob(".timesync-sync-*")):
                raise RuntimeError("Cancelled sync left a staging directory")
            return elapsed, len(children)
        finally:
            if proc.poll() is None:
                for child in reversed(psutil.Process(proc.pid).children(recursive=True)):
                    try:
                        child.kill()
                    except psutil.NoSuchProcess:
                        pass
                proc.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--source", type=Path, help="Unmodified reference source checkout (non-Windows only)")
    parser.add_argument("--baseline-bundle", type=Path, help="Extracted reference onedir bundle instead of source")
    parser.add_argument("--ffmpeg", type=Path, help="Source CLI's self-compiled tools (non-Windows only)")
    parser.add_argument("--fixture", type=Path, required=True, help="Eight-camera-clip synthetic fixture")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--report-timings", action="store_true",
                        help="Report the warm timing ratio without gating hosted runner acceptance")
    args = parser.parse_args()
    windows = os.name == "nt"
    if not windows and args.baseline_bundle is None and (args.source is None or args.ffmpeg is None):
        parser.error("--source and --ffmpeg are required for source comparison")
    suffix = ".exe" if windows else ""
    work = args.work.resolve()
    work.mkdir(parents=True)
    packed = Engine(args.bundle.resolve() / ("timesync" + suffix))
    first_version, version = packed.run("version", [], work)
    first_selftest, check = packed.run("selftest", [], work, timeout=180)
    startup = {"first_version_seconds": first_version, "first_selftest_seconds": first_selftest,
               "selftest": json.loads(check), "version": version.decode().strip()}
    print(json.dumps(startup), flush=True)
    warm_version, _ = packed.run("version", [], work)
    if warm_version > 3:
        raise RuntimeError("Warm packaged startup exceeded 3 seconds")
    engines = [("packed", packed)]
    if args.baseline_bundle is not None:
        engines.insert(0, ("baseline", Engine(args.baseline_bundle.resolve() / ("timesync" + suffix))))
    elif not windows:
        engines.insert(0, ("source", Engine(args.source.resolve(), args.ffmpeg.resolve())))
    lanes = []
    estimates = {}
    for label, engine in engines:
        plan = engine.scan(args.fixture.resolve(), work / f"{label}-scan")
        # Estimate accepts exactly the same manifest and options as the legacy entry.
        _, estimate = engine.run("estimate", [plan], work)
        estimates[label] = json.loads(estimate)["execution"]["matches"]
        lanes.append((label, engine, plan))
    if "source" in estimates and estimates["source"] != estimates["packed"]:
        raise RuntimeError("Packaged estimate differs from source")

    timing = {label: [] for label, _, _ in lanes}
    first_build = {}
    snapshots = {}
    packed_positions = {}
    for trial in range(6):
        trial_lanes = lanes if trial % 2 == 0 else lanes[::-1]
        for label, engine, plan in trial_lanes:
            elapsed, result = engine.export("build", plan, work / f"{label}-build-{trial}")
            if not result:
                raise RuntimeError("Build contains no placements")
            if trial == 0:
                first_build[label] = elapsed
            else:
                timing[label].append(elapsed)
            if snapshots.setdefault("build", result) != result:
                (work / "R2-build-expected.json").write_text(json.dumps(snapshots["build"], indent=2))
                (work / "R2-build-actual.json").write_text(json.dumps(result, indent=2))
                raise RuntimeError("R2 build positions differ")
            if label == "packed":
                packed_positions["build"] = result
    medians = {label: median(values) for label, values in timing.items()}
    metrics = {**startup, "first_build_seconds": first_build, "warm_build_seconds": timing,
               "median_build_seconds": medians, "warm_start_seconds": warm_version,
               "source_comparison": "source" in medians}
    reference = "baseline" if "baseline" in medians else "source"
    if reference in medians:
        metrics["ratio"] = medians["packed"] / medians[reference]
    print(json.dumps(metrics), flush=True)
    (work / "timings.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    if "source" in medians and metrics["ratio"] > 1.1 and not args.report_timings:
        raise RuntimeError("R6 warm build median exceeded 110% of source")

    timeline_seconds = {label: {} for label, _, _ in lanes}
    for mode in ("sync", "chronology", "chapters"):
        for label, engine, plan in lanes:
            timeline_plan = plan
            if mode == "chapters":
                data = read_json(plan)
                data["chapters"] = [{"title": "Synthetic section", "inPoint": "0",
                                     "outPoint": data["source"]["range"]["end"]}]
                timeline_plan = work / f"{label}-chapter-plan.json"
                timeline_plan.write_text(json.dumps(data), encoding="utf-8")
            elapsed, result = engine.export("sync", timeline_plan, work / f"{label}-{mode}", mode)
            if snapshots.setdefault(mode, result) != result:
                (work / f"R2-{mode}-expected.json").write_text(json.dumps(snapshots[mode], indent=2))
                (work / f"R2-{mode}-actual.json").write_text(json.dumps(result, indent=2))
                raise RuntimeError(f"R2 {mode} positions differ")
            timeline_seconds[label][mode] = elapsed
            if label == "packed":
                packed_positions[mode] = result
    metrics.update({"positions": packed_positions, "packed_timeline_seconds": timeline_seconds["packed"], "timeline_seconds": timeline_seconds, "bundle_bytes": sum(
        path.stat().st_size for path in args.bundle.rglob("*") if path.is_file() and not path.is_symlink()
    )})
    acceptance = work / "acceptance.json"
    try:
        cancel, children = check_cancel(packed, lanes[-1][2], work / "cancel")
        metrics.update(cancel_seconds=cancel, observed_children=children)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        metrics["cancel_error"] = str(exc)
        raise
    finally:
        acceptance.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(json.dumps({"cancel_seconds": cancel, "observed_children": children,
                      "bundle_bytes": metrics["bundle_bytes"]}), flush=True)


if __name__ == "__main__":
    main()
