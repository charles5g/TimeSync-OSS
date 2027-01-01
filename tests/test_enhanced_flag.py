import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from fractions import Fraction
from export.manual_timeline import chronology_export,TICKS

def probe(path):return {'seconds':Fraction(8),'video':{'avg_frame_rate':'25/1','width':1920,'height':1080},'audio':{'channels':2,'sample_rate':48000}}
def plan(enabled):
 rows=[]
 for i in range(2):rows.append({'id':str(i),'kind':'video','track':i,'path':f'/tmp/{i}.mp4','name':f'{i}.mp4','status':'pending','start':'0','end':str(8*TICKS),'inPoint':'0','outPoint':str(8*TICKS)})
 return {'version':2,'source':{'scope':'timeline','folderRecorderPolicy':True,'items':rows,'range':{'timebase':str(TICKS//25)}},'enhancedAudioReview':enabled}
class EnhancedFlagTests(unittest.TestCase):
 def test_disabled_does_not_search_enabled_does(self):
  outputs=[]
  with tempfile.TemporaryDirectory() as d:
   for enabled in (False,True):
    p=Path(d)/f'{enabled}.xml'
    with patch('engine.anchorless.search_rows',return_value=[]) as search:
     chronology_export(plan(enabled),p,probe=probe,solve=lambda p:{'execution':{}},local_solve=lambda *x:[],recorder_solve=lambda *x:[],span_check=lambda *x:True)
     self.assertEqual(int(enabled),search.call_count)
    outputs.append(p.read_bytes())
  self.assertEqual(outputs[0],outputs[1])
