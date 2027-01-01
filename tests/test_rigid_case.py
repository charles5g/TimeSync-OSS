import unittest
from fractions import Fraction
from export.chronology import linear_blocks
from export.manual_timeline import TICKS, normalize_picture_offsets, picture_witness, placed_picture_edges, recover_picture_edges
class RigidCase(unittest.TestCase):
 def test_disjoint_verified_spans_preserve_both_sources(self):
  def row(i,lane,span):return {'id':i,'lane':lane,'span':span,'kind':'video','name':i,'start':0}
  a=row('first',0,3600);b=row('second',1,2200)
  covers={'first':[dict(r=b,ai=900,bi=100,length=800,external=False,confidence=.9),
                    dict(r=b,ai=2000,bi=1200,length=400,external=False,confidence=.9)]}
  blocks,*_=linear_blocks([a,b],covers,[a,b],{},60,rigid=True)
  cur=0; offsets={}
  for length,parts in blocks:
   for row,src,_ in parts:offsets.setdefault(row['id'],set()).add(cur-src)
   cur+=length
  self.assertTrue(all(len(v)==1 for v in offsets.values()),offsets)
  self.assertEqual(offsets['second'].pop()-offsets['first'].pop(),800)
 def test_conflicting_windows_are_rejected_without_splitting(self):
  def row(i,lane,span):return {'id':i,'lane':lane,'span':span,'kind':'video','name':i,'start':0}
  a,b=row('a',0,1000),row('b',1,500)
  cs={'a':[dict(r=b,ai=150,bi=50,length=150,external=False,confidence=.9),dict(r=b,ai=350,bi=50,length=150,external=False,confidence=.8)]}
  blocks,count,_,rejected=linear_blocks([a,b],cs,[a,b],{},25,rigid=True)
  self.assertEqual(count,0);self.assertEqual(rejected,2)
  self.assertTrue(all(len(parts)==1 for _,parts in blocks))

 def test_subframe_offsets_are_quantized_once(self):
  fps=Fraction(60000,1001)
  frame=lambda value:round(Fraction(value,TICKS)*fps)
  ref={'id':'ref','lane':0,'span':3000,'kind':'video','name':'ref','start':0}
  item={'id':'item','lane':1,'span':3800,'kind':'video','name':'item','start':0}
  windows=[dict(r=item,ai=ai,bi=bi,length=n,confidence=score,external=False,
                rawTicks=round(TICKS*lag/fps))
           for ai,bi,n,score,lag in (
               (60,360,300,.5,-300.1),
               (599,900,400,.6,-300.2),
               (1400,1700,500,.7,-299.9))]
  calls=[]
  def verify(a,b,ai,bi,n,rate):
   calls.append((a['id'],b['id'],ai,bi,n))
   return True
  drops={}
  fixed=normalize_picture_offsets(windows,ref,fps,frame,verify,drops)
  self.assertEqual(calls,[('ref','item',600,900,400)])
  blocks,count,_,_=linear_blocks([ref,item],{ref['id']:fixed},[ref,item],{},fps,rigid=True)
  self.assertEqual(count,1)
  self.assertEqual(placed_picture_edges(blocks),{('ref','item'):-300})
  windows[-1]['rawTicks']+=TICKS
  self.assertEqual(normalize_picture_offsets(windows,ref,fps,frame,verify,drops),[])
  self.assertEqual(drops[('ref','item')],'conflicting_subframe_offsets')

 def test_recovery_with_moved_reference_uses_direct_closed_edge(self):
  rows={k:{'id':k,'kind':'video'} for k in 'abc'}
  original=[(25,[(rows['a'],10,False),(rows['b'],0,True)])]
  def match(a,b,shift):
   return dict(referenceId=a,itemId=b,relativeStartTicks=str(shift),verifiedItemRanges=[['0','30']])
  called=[]
  def trial(covers,m):
   called.append((m['referenceId'],m['itemId']))
   return [(25,[(rows['a'],22,False),(rows['b'],12,True),(rows['c'],0,True)])],covers
  edge=('b','c')
  drops={}
  _,_,added=recover_picture_edges(original,{},[match(*edge,12)],lambda _: [],int,trial,drops)
  self.assertFalse(added)
  self.assertFalse(called)
  drops={}
  _,_,added=recover_picture_edges(original,{},[match(*edge,12),match('a','c',22)],lambda _: [],int,trial,drops)
  self.assertEqual(called,[('a','c')])
  self.assertEqual([(m['scheme'],m['offsetFrames']) for m in added],[(2,22)])

 def test_contiguous_group_preserves_both_overlapping_reference_prefixes(self):
  def row(i,lane,span):
   return {'id':i,'lane':lane,'span':span,'kind':'video','name':i,'start':0}
  ref,left,right=row('reference',0,3000),row('left',1,3200),row('right',2,3100)
  covers={ref['id']:[dict(r=r,ai=0,bi=-shift,length=r['span']+shift,external=False,confidence=.5)
                     for r,shift in ((left,-500),(right,-200))]}
  blocks,count,_,_=linear_blocks([ref,left,right],covers,[ref,left,right],{},60,
                                 rigid=True,bundled={ref['id']})
  self.assertEqual(count,2)
  edges=placed_picture_edges(blocks)
  self.assertEqual(edges[ref['id'],left['id']],-500)
  self.assertEqual(edges[ref['id'],right['id']],-200)
  self.assertEqual(sum(n for n,_ in blocks),3500)

 def test_corroboration_needs_two_direct_edges_from_a_third_camera(self):
  rows={k:{'lane':n} for n,k in enumerate('abc')}
  def match(a,b,frames):
   return dict(referenceId=a,itemId=b,relativeStartTicks=str(round(frames*TICKS/25)),
               verifiedItemRanges=[['0',str(5*TICKS)]])
  direct=[match('a','b',10),match('a','c',6.1),match('c','b',3.5)]
  self.assertAlmostEqual(picture_witness(direct,rows,25)('a','b',10)['errorFrames'],.4)
  self.assertIsNone(picture_witness(direct[:2],rows,25)('a','b',10))
  self.assertIsNone(picture_witness(direct+[match('a','c',6.7)],rows,25)('a','b',10))
  self.assertIsNone(picture_witness(direct,rows,25)('a','b',11))

if __name__=='__main__':unittest.main()
