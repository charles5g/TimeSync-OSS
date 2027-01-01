import os, tempfile, time, unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from export.folder_sync import probe_files

class CacheTests(unittest.TestCase):
    def test_order_bounded_cache_and_invalidation(self):
        import threading
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); files=[root / f"{i}.mp4" for i in range(12)]
            for p in files: p.write_bytes(b"x")
            lock=threading.Lock(); active=0; peak=0; calls=[]
            def probe(p):
                nonlocal active, peak
                with lock:
                    active+=1; peak=max(peak,active); calls.append(p.name)
                time.sleep(.01)
                with lock: active-=1
                return dict(seconds=Fraction(1, 2), video={}, audio=None)
            cache=root / "cache.sqlite"
            first=list(probe_files(files,probe,cache,workers=3))
            self.assertEqual([p.resolve() for p in files],[p for p,_ in first]); self.assertLessEqual(peak,3); self.assertGreater(peak,1)
            self.assertEqual(len(calls),12)
            second=list(probe_files(files,probe,cache,workers=3)); self.assertEqual(first,second); self.assertEqual(len(calls),12)
            files[4].write_bytes(b"longer")
            list(probe_files(files,probe,cache,workers=3)); self.assertEqual(len(calls),13)
            with patch("export.folder_sync.CACHE_VERSION", 2): list(probe_files(files,probe,cache,workers=3))
            self.assertEqual(len(calls),25)
            before=files[4].stat().st_mtime_ns
            os.utime(files[4], ns=(before + 1_000_000, before + 1_000_000))
            list(probe_files(files,probe,cache,workers=3)); self.assertEqual(len(calls),37)
            renamed=files[4].with_name('renamed.mp4'); files[4].rename(renamed); files[4]=renamed
            list(probe_files(files,probe,cache,workers=3)); self.assertEqual(len(calls),38)
    def test_facts_stored_by_an_older_release_are_read_again(self):
        """Version 1 rows lacked the recorder's clock; a real Mac still had them."""
        import json, sqlite3
        from export import folder_sync
        with tempfile.TemporaryDirectory() as d:
            p=Path(d).resolve()/"REC.WAV"; p.write_bytes(b"x"); cache=Path(d)/"db"; st=p.stat()
            db=sqlite3.connect(cache)
            db.execute("CREATE TABLE media (path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, version INTEGER, data TEXT)")
            db.execute("INSERT INTO media VALUES (?,?,?,?,?)",(str(p),st.st_size,st.st_mtime_ns,1,json.dumps(dict(seconds="1",audio={},video=None))))
            db.commit(); db.close()
            fresh=dict(seconds=Fraction(1),audio={},video=None,bwf=dict(date="2026-11-28",time="16:59:47"))
            self.assertEqual(fresh,list(probe_files([p],lambda _:fresh,cache))[0][1])
            self.assertEqual(folder_sync.CACHE_VERSION,folder_sync.probe_version())
    def test_errors_not_cached(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"x.mp4"; p.touch(); calls=[]
            def fail(p): calls.append(p); raise ValueError("bad media")
            for _ in range(2): self.assertIsInstance(list(probe_files([p],fail,Path(d)/"db"))[0][1],ValueError)
            self.assertEqual(len(calls),2)
    def test_build_reuses_scan_cache_and_reprobes_changed_file(self):
        from export import folder_sync
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); p=root/'x.mp4'; p.write_bytes(b'x'); calls=[]
            cache=root/'cache.sqlite'
            info=dict(seconds=Fraction(1),video={'avg_frame_rate':'25/1'},audio=None,creation_time=None)
            def probe(path): calls.append(path); return info
            def export(plan,out,probe,output_here):
                Path(out).write_text('<xmeml />')
                return dict(probe(Path(plan['source']['items'][0]['path'])))
            with patch.object(folder_sync,'media_info',side_effect=probe),patch.object(folder_sync,'chronology_export',export):
                result=folder_sync.scan(root,probe=folder_sync.media_info,cache_path=cache)
                out=root/'TimeSync-chronology-1600000000010-abcde.xml'
                self.assertEqual({**info, 'review_label_paths': []},folder_sync.build(result['plan'],out,export=export,cache_path=cache))
                self.assertEqual(1,len(calls))
                p.write_bytes(b'changed')
                with self.assertRaises(folder_sync.SafeExportRefusal): folder_sync.build(result['plan'],out,export=export,cache_path=cache)
