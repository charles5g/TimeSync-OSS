import gzip,tempfile,unittest
from pathlib import Path
from lxml import etree as E
from tools.relink_prproj_copy import relink,indices,native_links,read

class RelinkCopyTest(unittest.TestCase):
 def test_unique_source_and_trim_only(self):
  r=E.Element('PremiereData');seq=E.SubElement(r,'Sequence',ObjectUID='seq')
  E.SubElement(seq,'Name').text='Sequence QA'
  groups=E.SubElement(seq,'TrackGroups')
  E.SubElement(E.SubElement(seq,'PersistentGroupContainer'),'LinkContainer')
  for k,kind,go,track in [('V','Video',1,'v'),('A','Audio',2,'a')]:
   group=E.SubElement(groups,'TrackGroup');E.SubElement(group,'Second',ObjectRef=str(go))
   g=E.SubElement(r,kind+'TrackGroup',ObjectID=str(go))
   E.SubElement(E.SubElement(E.SubElement(g,'TrackGroup'),'Tracks'),'Track',ObjectURef=track)
   tt=E.SubElement(r,kind+'Track',ObjectUID=track)
   c=E.SubElement(E.SubElement(E.SubElement(tt,'ClipTrack'),'ClipItems'),'TrackItems')
   clips=[(10,'cam-1',0),(30,'cam-2',1)] if k=='V' else [(20,'cam-1',0),(40,'cam-2',2),(50,'recorder',0)]
   for i,uid,trim in clips:
    E.SubElement(c,'TrackItem',ObjectRef=str(i)); node=E.SubElement(r,'ClipObj',ObjectID=str(i)); it=E.SubElement(node,'ClipTrackItem')
    t=E.SubElement(it,'TrackItem')
    E.SubElement(t,'Start').text='0';E.SubElement(t,'End').text='10';E.SubElement(it,'SubClip',ObjectRef=str(i+1))
    sub=E.SubElement(r,'Sub',ObjectID=str(i+1));E.SubElement(sub,'Clip',ObjectRef=str(i+2))
    item=E.SubElement(r,'ClipObj',ObjectID=str(i+2));cl=E.SubElement(item,'Clip');E.SubElement(cl,'InPoint').text=str(trim);E.SubElement(cl,'OutPoint').text=str(trim+10);E.SubElement(cl,'Source',ObjectRef=str(i+3))
    src=E.SubElement(r,'MediaSourceObj',ObjectID=str(i+3));E.SubElement(E.SubElement(src,'MediaSource'),'Media',ObjectURef=uid)
  with tempfile.TemporaryDirectory() as t:
   p=Path(t)/'base.prproj';o=Path(t)/'linked.prproj';rr=Path(t)/'again.prproj'
   with gzip.open(p,'wb') as f:f.write(E.tostring(r))
   old=p.read_bytes(); totals,_=relink(p,o);self.assertEqual(totals,{'relinked':1});self.assertEqual(p.read_bytes(),old)
   root=read(o);ids,_=indices(root);g=native_links(root.find('Sequence'),ids)
   self.assertEqual(set(g),{'10','20'});self.assertEqual(g['10'],{frozenset({'10','20'})})
   self.assertEqual(relink(o,rr)[0],{'already':1})
   with self.assertRaises(FileExistsError):relink(p,o)
