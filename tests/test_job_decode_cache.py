import tempfile,unittest
from pathlib import Path
import numpy as np
import threading,time
from engine.job_decode_cache import DecodeCache
from engine.manual_sync import Audio

class DecodeCacheTests(unittest.TestCase):
    def test_prewarm_is_bounded_and_keeps_decode_reusable(self):
        with tempfile.TemporaryDirectory() as d:
            files=[Path(d)/f'{i}.mp4' for i in range(8)]
            for p in files:p.write_bytes(b'a')
            lock=threading.Lock();state={'active':0,'peak':0,'calls':0}
            def decode(row,scope):
                with lock:
                    state['active']+=1;state['calls']+=1;state['peak']=max(state['peak'],state['active'])
                time.sleep(.01)
                with lock:state['active']-=1
                return Audio(row['id'],0,np.array([1,2,3],dtype='float32'))
            rows=[{'id':str(i),'path':str(p),'kind':'video','inPoint':'0','outPoint':'10'} for i,p in enumerate(files)]
            cache=DecodeCache(decoder=decode)
            try:
                cache.prewarm(rows,'timeline',workers=2)
                self.assertGreater(state['peak'],1);self.assertLessEqual(state['peak'],2)
                for row in rows:cache(row,'timeline')
                self.assertEqual(8,state['calls'])
            finally:cache.close()
    def test_reuse_changed_source_bounds_and_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.mp4';p.write_bytes(b'a');calls=[]
            def decode(row,scope):
                calls.append((row['id'],scope));return Audio(row['id'],0,np.array([1,2,3],dtype='float32'))
            row={'id':'a','path':str(p),'kind':'video','inPoint':'0','outPoint':'10'}
            cache=DecodeCache(decoder=decode,max_bytes=12);folder=Path(cache.dir.name)
            self.assertEqual('a',cache(row,'timeline').item_id)
            self.assertEqual('b',cache({**row,'id':'b'},'timeline').item_id)
            self.assertEqual((1,1),(cache.hits,cache.misses));self.assertEqual(1,len(calls))
            p.write_bytes(b'changed');cache(row,'timeline');self.assertEqual(2,len(calls));self.assertLessEqual(cache.size,12)
            cache({**row,'status':'offline'},'timeline');self.assertEqual(3,len(calls))
            cache.close();self.assertFalse(folder.exists())
