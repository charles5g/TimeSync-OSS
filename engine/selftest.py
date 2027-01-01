"""Warm the packaged engine and check its native media dependencies."""
import argparse
from importlib import import_module
import json
from pathlib import Path
from pkgutil import iter_modules
import tempfile
import wave

import engine
import export
import numpy as np

from .manual_sync import RATE, ValidCorrelation, media_signature, read_pcm, scan
from .runtime import BUILD_VERSION, tool_version
from export.manual_timeline import media_info


def run():
    modules = {
        module.name
        for package in (engine, export)
        for module in iter_modules(package.__path__, prefix=package.__name__ + ".")
    }
    for name in sorted(modules):
        import_module(name)
    if not {"engine.timeline_graph", "engine.folder_analysis", "export.folder_sync"} <= modules:
        raise RuntimeError("Build and sync modules are missing")
    with tempfile.TemporaryDirectory(prefix="timesync-selftest-") as tmp:
        path = Path(tmp) / "selftest.wav"
        samples = np.random.default_rng(17).integers(-12000, 12000, RATE, dtype="<i2")
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            wav.writeframes(samples.tobytes())
        info = media_info(path)
        if info["seconds"] != 1 or info["audio"]["channels"] != 1:
            raise RuntimeError("FFprobe reported unexpected synthetic audio metadata")
        decoded = read_pcm(path, 0, 1, RATE, "s16le", media_signature(path.stat()))
        if not np.array_equal(decoded, samples):
            raise RuntimeError("FFmpeg PCM output differs from synthetic input")
        waveform = decoded.astype(np.float32) / 32768
        needle = waveform[1536:2048]
        match = scan(ValidCorrelation(waveform, len(needle)), needle)
        if match is None or match[0] != 1536 or match[1] < .99:
            raise RuntimeError("Synthetic waveform did not align at the expected offset")
    return {
        "status": "ok", "build": BUILD_VERSION, "modules": len(modules),
        "ffmpeg": tool_version("ffmpeg"), "ffprobe": tool_version("ffprobe"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    print(json.dumps(run()))
