"""Read-only ffmpeg window extraction. All timestamps are in source samples."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import tempfile

import numpy as np

from .runtime import tool_path

RATE = 48000
FRACTIONS = (0.06, 0.2, 0.35, 0.50, 0.65, 0.8, 0.94)
WIDTH = 6 * RATE


class Windows:
    def __init__(self, root, cache_dir):
        self.root = Path(root).resolve(strict=True)
        self.cache = Path(cache_dir).resolve()
        if self.cache.is_relative_to(self.root):
            raise ValueError("Cache must be outside media root")
        self.cache.mkdir(exist_ok=True, parents=True)

    def read(self, relative_path, start, length, rate=RATE):
        """Return mono samples. Start and length use 48 kHz even for proxies."""
        media = (self.root / relative_path).resolve(strict=True)
        if not media.is_relative_to(self.root):
            raise ValueError("Media path outside selected folder")
        stat = media.stat()
        key = str((str(media), stat.st_size, stat.st_mtime_ns, start, length, rate))
        path = self.cache / (hashlib.sha256(key.encode()).hexdigest() + '.f32')
        expected = round(length * rate / RATE)
        if not path.is_file() or path.stat().st_size != 4 * expected:
            buf = subprocess.check_output([
                tool_path('ffmpeg'), '-nostdin', '-v', 'error', '-xerror', '-ss', f'{start/RATE:.9f}', '-i', str(media),
                '-t', f'{length/RATE:.9f}', '-map', '0:a:0', '-ac', '1', '-ar', str(rate), '-f', 'f32le', '-'])
            if len(buf) != expected*4:
                raise ValueError(f'Wrong sample count: {relative_path}: {len(buf)//4} vs {expected}')
            with tempfile.NamedTemporaryFile(dir=self.cache, delete=False) as tmp:
                tmp.write(buf)
            Path(tmp.name).replace(path)
        return np.memmap(path, dtype='<f4', mode='r')


def centers(clip):
    length = clip['audio'][4]
    return [min(length-WIDTH, max(0, round(length*f)-WIDTH//2)) for f in FRACTIONS]


def videos(inventory):
    return [r for r in inventory['files'] if r.get('length',0) >= 90 and r.get('audio')
            and r['audio'][1] == '48000' and r['audio'][3] == '1/48000']


if __name__ == '__main__':
    import sys
    store = Windows(sys.argv[1], sys.argv[2])
    inv = json.loads(Path(sys.argv[3]).read_text())
    def warmup(clip):
        for t in centers(clip):
            store.read(clip['path'], t, WIDTH)
        return clip['path']
    with ThreadPoolExecutor(3) as pool:
        for name in pool.map(warmup, sorted(videos(inv), key=lambda r:-r['length'])):
            print(name, flush=True)
