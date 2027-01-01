import tempfile,unittest
from pathlib import Path
from fractions import Fraction
from xml.etree import ElementTree as E
from export.manual_timeline import Xml
class LinkRoundtripTest(unittest.TestCase):
 def test_links_match_final_exploded_tracks_and_sorted_occurrences(self):
  x=Xml(Fraction(25),'local test',preserve_stereo=True); s=x.make_sequence('test')
  m={'seconds':4,'video':{'width':320,'height':180,'avg_frame_rate':'25'},'audio':{'channels':2,'sample_rate':48000}}
  first=[x.add(s,k,0,Path('/tmp/angle.mov'),m,40,65,0) for k in ('V','A')];x.link(*first)
  second=[x.add(s,k,0,Path('/tmp/angle.mov'),m,0,25,25) for k in ('V','A')];x.link(*second)
  independent=x.add(s,'A',1,Path('/tmp/recorder.wav'),{'seconds':4,'audio':m['audio']},0,25,25)[0]
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'out.xml';x.finish(p); t=E.parse(p).find('.//sequence')
  sequences={k:[tr.findall('clipitem') for tr in t.findall('media/'+k+'/track')] for k in ('audio','video')}
  for a,prev in enumerate((second,first),1):
   v=prev[0][0].get('id'); audio=prev[1][0].get('id')
   exp=[(v,'video',1,a,None),(audio,'audio',1,a,1),(audio+'-right','audio',2,a,1)]
   for _,lane in [('video',0),('audio',0),('audio',1)]:
    c=sequences[_][lane][a-1]
    got=[(z.findtext('linkclipref'),z.findtext('mediatype'),int(z.findtext('trackindex')),int(z.findtext('clipindex')),int(z.findtext('groupindex')) if z.find('groupindex') is not None else None) for z in c.findall('link')]
    self.assertSetEqual(set(got),set(exp))
  self.assertEqual([c.findall('link') for tr in sequences['audio'][2:] for c in tr],[[],[]])
