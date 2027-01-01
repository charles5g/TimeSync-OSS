"""Bounded, per-job temporary reuse of validated decoded audio."""
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np
from .manual_sync import Audio, decode, Unavailable

class DecodeCache:
    def __init__(self, decoder=decode, max_bytes=512*1024*1024):
        self.decoder=decoder;self.max_bytes=max_bytes;self.size=0;self.entries={};self.hits=0;self.misses=0
        self.lock=threading.Lock()
        self.dir=tempfile.TemporaryDirectory(prefix='timesync-audio-job-')
    def close(self):self.dir.cleanup()
    def prewarm(self,rows,scope,workers=2):
        def one(row):
            try:self(row,scope)
            except Unavailable:pass
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(0,len(rows),workers*2):
                list(pool.map(one,rows[i:i+workers*2]))
    def __call__(self,row,scope):
        if row.get('status') in ('offline','unsupported') or row.get('kind') not in ('audio','video','media') or row.get('speed') not in (None,1):
            return self.decoder(row,scope)
        try:
            path=Path(row['path'])
            if not path.is_absolute():return self.decoder(row,scope)
            path=path.resolve();st=path.stat()
            key=(str(path),st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,scope,row.get('inPoint'),row.get('outPoint'))
        except (OSError,KeyError,TypeError,ValueError):return self.decoder(row,scope)
        entry=self.entries.get(key)
        if entry:
            filename,start=entry
            try:
                samples=np.load(filename,allow_pickle=False)
                now=path.stat()
                if (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)!=(now.st_dev,now.st_ino,now.st_size,now.st_mtime_ns):return self.decoder(row,scope)
                with self.lock:self.hits+=1
                return Audio(row['id'],start,samples)
            except (OSError,ValueError,EOFError):pass
        with self.lock:self.misses+=1
        value=self.decoder(row,scope)
        try:
            now=path.stat()
            with self.lock:
                if key not in self.entries and (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)==(now.st_dev,now.st_ino,now.st_size,now.st_mtime_ns) and self.size+value.samples.nbytes<=self.max_bytes:
                    filename=Path(self.dir.name)/str(len(self.entries))
                    with filename.open('xb') as f:np.save(f,value.samples,allow_pickle=False)
                    self.entries[key]=(filename,value.source_start);self.size+=value.samples.nbytes
        except OSError:pass
        return value
