import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as E

from export.manual_timeline import TICKS, chapter_export, sync_export, chronology_export

def t(x):return str(int(x*TICKS))
def row(i,kind,k,filename,st=0,en=8,ip=0,op=8,status='pending'):
    return dict(id=i,kind=kind,track=k,path='/tmp/'+filename,name=filename,status=status,start=t(st),end=t(en),inPoint=t(ip),outPoint=t(op))
def fake(path):
    return {'seconds':Fraction(15),'video':{'avg_frame_rate':'25/1','width':1920,'height':1080} if path.suffix=='.mp4' else None,
            'audio':None if path.name=='silent.mp4' else {'channels':2,'sample_rate':48000}}
def base(rows,scope='timeline'):
    return dict(version=2,source=dict(items=rows,scope=scope,range={'timebase':str(TICKS//25)}))
class ExportTests(unittest.TestCase):
    def test_empty_video_lanes_compact_without_moving_clips_or_audio(self):
        from export.manual_timeline import Xml
        info=fake(Path('/tmp/a.mp4'))
        with tempfile.TemporaryDirectory() as d:
            xml=Xml(Fraction(25),'test',preserve_stereo=True);seq=xml.make_sequence('test')
            v=xml.add(seq,'V',3,Path('/tmp/a.mp4'),info,10,100,3)
            a=xml.add(seq,'A',2,Path('/tmp/a.mp4'),info,10,100,3)
            xml.link(v,a);path=Path(d)/'out.xml';xml.finish(path);doc=E.parse(path)
            tracks=doc.findall('.//sequence/media/video/track')
            self.assertEqual(len(tracks),1)
            self.assertEqual(tracks[0].findtext('clipitem/start'),'10')
            self.assertEqual(tracks[0].findtext('clipitem/in'),'3')
            self.assertEqual(len(doc.findall('.//sequence/media/audio/track')),4)
            self.assertTrue(tracks[0].findall('clipitem/link'))
    def test_independently_verified_complete_overlap_keeps_source_contiguous(self):
        p=base([row('a','video',0,'a.mp4',0,15,0,15),row('b','video',1,'b.mp4',0,8,0,8)])
        match={'referenceId':'a','itemId':'b','relativeStartTicks':t(4),
               'verifiedItemRanges':[[t(2),t(6)]], 'score':.9,'validWindows':4}
        solve=lambda plan:{'execution':{'anchorId':'a','matches':[match]}}
        checks=[]
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'out.xml'
            chronology_export(p,out,probe=fake,solve=solve,recorder_solve=lambda *_:[],
                              span_check=lambda *args:checks.append(args) or True)
            doc=E.parse(out)
            for track in doc.findall('.//project/children/sequence/media/video/track'):
                clips=track.findall('clipitem')
                for a,b in zip(clips,clips[1:]):
                    self.assertEqual(a.findtext('end'),b.findtext('start'))
            self.assertEqual(1,len(checks))
    def test_unrelated_clip_does_not_interrupt_ready_continuation(self):
        from export.chronology import linear_blocks
        def r(i,lane,span):return {'id':i,'lane':lane,'span':span,'kind':'video','name':i,'start':0}
        a,b,c=r('a',0,375),r('b',1,200),r('c',2,200)
        covers={'a':[dict(r=b,ai=100,bi=0,length=200,external=False,confidence=.9)]}
        blocks,*_=linear_blocks([a,b,c],covers,[a,c,b],{'a':0.,'b':4.},25)
        pos=0; pieces=[]
        for length,items in blocks:
            if any(x['id']=='a' for x,_,_ in items):pieces.append((pos,pos+length))
            pos+=length
        for left,right in zip(pieces,pieces[1:]):self.assertEqual(left[1],right[0])
    def test_chapters_slice_and_link_without_omitting_silent_picture(self):
        p=base([row('1','video',0,'cam.mp4'),row('2','audio',0,'cam.mp4'),
                row('3','video',1,'silent.mp4',5,8,0,3),row('off','video',2,'offline.mp4',0,8,0,8,'offline')])
        p['chapters']=[{'title':'办公室采访','inPoint':t(2),'outPoint':t(6)},
                       {'title':'工厂走访','inPoint':t(6),'outPoint':t(8)}]
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'new.xml'
            r=chapter_export(p,out,probe=fake); doc=E.parse(out)
            self.assertEqual([4*25,2*25],[x['duration_frames'] for x in r['chapters']])
            self.assertEqual(2,len(r['not_carried']))
            c=doc.find('.//project/children/sequence/media/video/track/clipitem')
            self.assertEqual(('50','150','0','100'),tuple(c.findtext(k) for k in ('in','out','start','end')))
            self.assertEqual(2,len(c.findall('link')))
            q=doc.findall('.//project/children/sequence')[-1]
            self.assertEqual(4,len(q.findall('media/*/track/clipitem/sequence')))
            self.assertTrue(any(x.text=='silent.mp4' for x in doc.findall('.//clipitem/name')))
            with self.assertRaises(FileExistsError):chapter_export(p,out,probe=fake)
    def test_sync_signed_positions_audio_only_priority_and_unknown_stays_unplaced(self):
        p=base([row('cam','media',0,'cam.mp4'),row('rec','media',0,'rec.wav'),row('unknown','media',0,'unknown.mp4')],'project')
        p['execution']={'status':'partial','method':'waveform','contentPolicy':'proposal-only','tickRate':str(TICKS),'anchorId':'cam',
                         'matches':[{'itemId':'rec','referenceId':'cam','relativeStartTicks':t(-2)}],
                         'unknown':[{'itemId':'unknown','reason':'no overlap'}]}
        p['manualOffsetsFrames']={'rec':2}
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'new.xml';r=sync_export(p,out,probe=fake);doc=E.parse(out)
            self.assertEqual({'rec':0,'cam':48},{a['itemId']:a['startFrame'] for a in r['placements']})
            self.assertEqual('candidate_review',r['verificationStatus'])
            self.assertIn('待复核',doc.findtext('.//project/children/sequence/name'))
            self.assertEqual(['unknown'],[a['itemId'] for a in r['not_carried']])
            self.assertEqual({'FALSE'}, {c.findtext('enabled') for c in doc.findall('.//audio/track/clipitem') if c.findtext('name')=='cam.mp4' and int(c.findtext('start'))<375})
            self.assertFalse(any(x.text=='unknown.mp4' for x in doc.findall('.//clipitem/name')))
    def test_refuse_stale_reference(self):
        p=base([row('cam','video',0,'cam.mp4'),row('rec','audio',0,'rec.wav')])
        p['execution']={'status':'planned','method':'waveform','contentPolicy':'proposal-only','tickRate':str(TICKS),'anchorId':'cam',
                         'matches':[{'itemId':'rec','referenceId':'wrong','relativeStartTicks':t(0)}]}
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'new.xml'
            with self.assertRaises(ValueError):sync_export(p,out,probe=fake)
            self.assertFalse(out.exists())
