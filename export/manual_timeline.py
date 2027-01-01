from copy import deepcopy
"""Export a new, reviewable FCP7 XML from a TimeSync v2 snapshot, never edit a .prproj."""
import argparse, json, os, re, subprocess, sys, tempfile, time
from collections import defaultdict
from contextlib import nullcontext
from fractions import Fraction
from pathlib import Path
from statistics import median
from xml.etree import ElementTree as E

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.diagnostics import exception_fields
from engine.runtime import tool_path

TICKS = 254_016_000_000
RATES = [Fraction(x) for x in (24, 25, 30, 48, 50, 60)] + [Fraction(x*1000,1001) for x in (24,30,60)]

def el(parent,key,value=None,**attrs):
    q=E.SubElement(parent,key,attrs)
    if value is not None:q.text=str(value)
    return q

def rated(parent,fps):
    r=el(parent,'rate')
    el(r,'timebase',round(fps))
    el(r,'ntsc','TRUE' if fps.denominator!=1 else 'FALSE')

def media_info(path):
    if Path(path).suffix.lower() in ('.mp4','.mov'):
        # Camera files answer from their own index; starting ffprobe a thousand times took 20 s.
        from engine import direct_pcm
        try:found=direct_pcm.probe(path)
        except (OSError,ValueError,KeyError,IndexError,ZeroDivisionError,TypeError,direct_pcm.struct.error):found=None
        if found:return found
    probe=tool_path('ffprobe')
    j=json.loads(subprocess.check_output([probe,'-v','error','-show_entries','stream=codec_type,width,height,avg_frame_rate,channels,sample_rate,duration:stream_tags=timecode:format=duration:format_tags=creation_time,timecode','-of','json',str(path)],timeout=15))
    v=next((s for s in j['streams'] if s['codec_type']=='video'),None)
    a=next((s for s in j['streams'] if s['codec_type']=='audio'),None)
    if not v and not a:raise ValueError('non-audio/video media')
    length=Fraction(j.get('format',{}).get('duration') or (v or a).get('duration') or '0')
    if length<=0:raise ValueError('missing source duration')
    bwf=None
    if Path(path).suffix.lower() in ('.wav','.bwf','.rf64'):
        from engine.bwf import read_bext
        bwf=read_bext(path)
    return {'seconds':length,'video':v,'audio':a,'audio_streams':sum(s['codec_type']=='audio' for s in j['streams']),'creation_time':j.get('format',{}).get('tags',{}).get('creation_time'),
            'bwf':bwf,'timecode':next((t for t in [*(s.get('tags',{}).get('timecode') for s in j['streams']),j.get('format',{}).get('tags',{}).get('timecode')] if t),None)}

def sanitize(s):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_',str(s)).strip()[:90] or '未命名'

def ticks(v):
    return int(v) if v is not None and re.fullmatch(r'-?\d{1,18}',str(v)) else None

def normalize_picture_offsets(covers, reference, fps, frame, check, drops, witness=None):
    """Apply one source origin to each corroborated pair of picture clips."""
    normalized=[]
    groups=defaultdict(list)
    for cover in covers:
        groups[cover['r']['id']].append(cover)
    for item,windows in groups.items():
        if reference['kind']!='video' or windows[0]['r']['kind']!='video':
            normalized.extend(windows)
            continue
        offsets=[w['rawTicks'] for w in windows]
        edge=(reference['id'],item)
        if (max(offsets)-min(offsets))*fps*2>TICKS:
            drops[edge]='conflicting_subframe_offsets'
            continue
        shift=frame(median(map(Fraction,offsets)))
        if (witness is not None and len({w['legacyShift'] for w in windows})>1
                and witness(*edge,shift) is None):
            drops[edge]='independent_audio_edge_missing'
            continue
        adjusted=[]
        for w in windows:
            ai=w['bi']+shift
            if ai==w['ai']:
                adjusted.append(w)
            elif ai>=0 and ai+w['length']<=reference['span'] and check and check(reference,w['r'],ai,w['bi'],w['length'],fps):
                adjusted.append(dict(w,ai=ai))
        if len(adjusted)!=len(windows):
            drops[edge]='canonical_offset_recheck_failed'
        else:
            normalized.extend(adjusted)
    return normalized


def placed_picture_edges(blocks):
    return {(parts[0][0]['id'],r['id']):parts[0][1]-src
            for _,parts in blocks if parts[0][0]['kind']=='video'
            for r,src,_ in parts[1:] if r['kind']=='video'}


def reverse_picture_match(match):
    offset=ticks(match['relativeStartTicks'])
    return dict(match,referenceId=match['itemId'],itemId=match['referenceId'],
                relativeStartTicks=str(-offset),verifiedItemRanges=[
                    [str(max(0,ticks(lo)+offset)),str(ticks(hi)+offset)]
                    for lo,hi in match['verifiedItemRanges']])


def picture_witness(matched, rows, fps):
    """Corroborate a direct offset through two direct edges in a third camera."""
    measurements=defaultdict(list)
    for m in matched:
        a,b=m['referenceId'],m['itemId']
        if (a not in rows or b not in rows or rows[a]['lane']==rows[b]['lane']
                or not m.get('verifiedItemRanges') or m.get('bridgeId')):
            continue
        relative=Fraction(ticks(m['relativeStartTicks']),TICKS)*fps
        measurements[a,b].append(relative)
        measurements[b,a].append(-relative)
    edges=defaultdict(dict)
    for (a,b),offsets in measurements.items():
        if max(offsets)-min(offsets)<=Fraction(1,2):
            edges[a][b]=median(offsets)
    def verify(a,b,shift):
        choices=[]
        for peer,first in edges[a].items():
            if rows[peer]['lane'] in (rows[a]['lane'],rows[b]['lane']) or b not in edges[peer]:
                continue
            second=edges[peer][b]
            error=abs(first+second-shift)
            if error<=1:choices.append((error,peer,first,second))
        if not choices:return None
        error,peer,first,second=min(choices)
        return dict(viaItemId=peer,firstFrames=float(first),secondFrames=float(second),errorFrames=float(error))
    return verify


def recover_picture_edges(blocks,covers,matches,supplements,frame,trial,drops,witness=None):
    """Add only direct evidence, preserving all previously placed edges."""
    placed=placed_picture_edges(blocks)
    measurements=defaultdict(list)
    for match in matches:
        if match.get('verifiedItemRanges') and not match.get('bridgeId'):
            for m in (match,reverse_picture_match(match)):
                measurements[m['referenceId'],m['itemId']].append(m)
    initially_moved={b for _,b in placed}
    stranded={b for _,b in drops}
    recovered=[]
    def candidates():
        for group in measurements.values():
            for match in group:
                if match['referenceId'] in initially_moved or match['itemId'] in stranded:
                    yield match,2
        for match in supplements(placed):
            yield match,3
    for m,scheme in candidates():
        ref,item=m['referenceId'],m['itemId']
        if item in {k for edge in placed for k in edge}:
            continue
        parents={b:(a,shift) for (a,b),shift in placed.items()}
        options=[m]
        if ref in parents:
            root,source_shift=parents[ref]
            predicted=source_shift+frame(ticks(m['relativeStartTicks']))
            options=[e for e in measurements.get((root,item),())
                     if abs(frame(ticks(e['relativeStartTicks']))-predicted)<=1]
            if not options:
                drops.setdefault((ref,item),'moved_reference_without_direct_closure')
        for candidate in options:
            edge=(candidate['referenceId'],item)
            if edge in drops or edge[::-1] in drops:
                continue
            corroboration=witness(*edge,frame(ticks(candidate['relativeStartTicks']))) if witness else None
            if witness and corroboration is None:
                drops[edge]='independent_audio_edge_missing'
                continue
            result=trial(covers,candidate)
            if result is None:
                drops[edge]='alternate_evidence_or_layout_rejected'
                continue
            next_blocks,next_covers=result
            next_placed=placed_picture_edges(next_blocks)
            if edge not in next_placed or any(next_placed.get(k)!=v for k,v in placed.items()):
                drops[edge]='alternate_would_change_confirmed_layout'
                continue
            blocks,covers,placed=next_blocks,next_covers,next_placed
            recovered.append(dict(candidate,scheme=scheme,offsetFrames=placed[edge],corroboration=corroboration))
            break
    return blocks,covers,recovered


class Xml:
    def __init__(self,fps,title,*,preserve_stereo=False):
        self.fps=fps;self.root=E.Element('xmeml',version='4')
        project=el(self.root,'project');el(project,'name',title);self.children=el(project,'children')
        self.size=(1920,1080);self.ids={};self.files={};self.count=0;self.nextfile=0;self.preserve_stereo=preserve_stereo;self.audio_width={}
    def characters(self,p,kind,info):
        c=el(p,'samplecharacteristics')
        if kind=='V':
            fps=Fraction(info.get('avg_frame_rate') or 0) or self.fps
            rated(c,fps);el(c,'width',info['width']);el(c,'height',info['height'])
            el(c,'fielddominance','none');el(c,'pixelaspectratio','square')
        else:
            el(c,'depth',24);el(c,'samplerate',info.get('sample_rate',48000))
    def make_sequence(self,name):
        name=sanitize(name);assert name not in self.ids
        seq=el(self.children,'sequence',id='ts-s-'+str(len(self.ids)+1));self.ids[name]=seq
        el(seq,'name',name);el(seq,'duration',0);rated(seq,self.fps)
        timecode=el(seq,'timecode');rated(timecode,self.fps);el(timecode,'string','00:00:00:00');el(timecode,'frame',0);el(timecode,'displayformat','NDF')
        m=el(seq,'media')
        for k in ('video','audio'):
            o=el(m,k)
            if k=='audio':el(o,'numOutputChannels',2)
            self.characters(el(o,'format'),k[0].upper(),{'width':self.size[0],'height':self.size[1]})
        return seq
    def add(self,seq,k,lane,path,info,st,en,src,enabled=True,nest=None):
        assert 0<=st<en and src>=0 and 0<=lane<=127
        parent=seq.find('media/'+('video' if k=='V' else 'audio'))
        while len(parent.findall('track'))<=lane:el(parent,'track')
        tr=parent.findall('track')[lane];self.count+=1
        c=el(tr,'clipitem',id='ts-c-'+str(self.count))
        el(c,'name',nest.findtext('name') if nest is not None else path.name)
        el(c,'enabled','TRUE' if enabled else 'FALSE')
        duration=int(nest.findtext('duration')) if nest is not None else round(info['seconds']*self.fps)
        assert src+en-st<=duration+1,(path,src,en-st,duration)
        el(c,'duration',duration);rated(c,self.fps)
        for label,val in zip(('start','end','in','out'),(st,en,src,src+en-st)):el(c,label,val)
        if nest is not None:el(c,'sequence',id=nest.get('id'))
        else:
            fresh=path not in self.files
            if fresh:self.nextfile+=1;self.files[path]='ts-f-'+str(self.nextfile)
            f=el(c,'file',id=self.files[path])
            if fresh:
                el(f,'name',path.name);el(f,'pathurl',path.as_uri().replace('file:///','file://localhost/',1))
                fr=Fraction((info.get('video') or {}).get('avg_frame_rate') or 0) or self.fps
                rated(f,fr);el(f,'duration',round(info['seconds']*fr))
                m=el(f,'media')
                if info.get('video'):self.characters(el(m,'video'),'V',info['video'])
                if info.get('audio'):
                    a=el(m,'audio');self.characters(a,'A',info['audio']);el(a,'channelcount',info['audio'].get('channels',2))
        if k=='A':
            if self.preserve_stereo and nest is None:
                width=info['audio'].get('channels')
                if width not in (1,2) or info.get('audio_streams',1)!=1:
                    raise SafeExportRefusal('此源包含多路或未识别声道；不生成会丢声道的同步序列。')
                if self.audio_width.setdefault(tr,width)!=width:raise ValueError('音轨声道格式不一致')
            a=el(c,'sourcetrack');el(a,'mediatype','audio');el(a,'trackindex',1)
        seq.find('duration').text=str(max(en,int(seq.findtext('duration'))))
        return (c,k,lane)
    def fit(self,clip,info):
        """Show the whole picture: imported clips otherwise sit at 100 %, so 4K in a 1080p sequence is cropped."""
        width,height=info.get('width'),info.get('height')
        if not width or not height or (width,height)==self.size:return
        effect=el(el(clip,'filter'),'effect')
        for k,v in [('name','Basic Motion'),('effectid','basic'),('effectcategory','motion'),('effecttype','motion'),('mediatype','video')]:el(effect,k,v)
        p=el(effect,'parameter',authoringApp='PremierePro')
        scale=min(1000,round(100*min(self.size[0]/width,self.size[1]/height),4))
        for k,v in [('parameterid','scale'),('name','Scale'),('valuemin','0'),('valuemax','1000'),('value',f'{scale:g}')]:el(p,k,v)
    @staticmethod
    def link(v,a):
        for c,_,_ in (v,a):
            for item,k,lane in (v,a):
                n=el(c,'link');el(n,'linkclipref',item.get('id'))
                el(n,'mediatype','video' if k=='V' else 'audio');el(n,'trackindex',lane+1)
    def finish(self,out):
        # Compact only empty video lanes within each sequence. Track ordering
        # and all clip timing remain unchanged; links are reindexed below.
        for seq in self.ids.values():
            video=seq.find('media/video')
            for track in list(video.findall('track')):
                if not track.findall('clipitem'):
                    video.remove(track)
        # Premiere reconstructs stereo only from both exploded member tracks.
        for seq in self.ids.values():
            audio=seq.find('media/audio')
            for tr in audio.findall('track'):
                if self.audio_width.get(tr)!=2:continue
                tr.attrib.update(premiereTrackType='Stereo',currentExplodedTrackIndex='0',totalExplodedTrackCount='2')
                other=E.Element('track',premiereTrackType='Stereo',currentExplodedTrackIndex='1',totalExplodedTrackCount='2')
                audio.insert(list(audio).index(tr)+1,other)
                for c in tr.findall('clipitem'):
                    c.set('premiereChannelType','stereo')
                    cc=deepcopy(c); other.append(cc); cc.set('id',c.get('id')+'-right')
                    f=cc.find('file'); fid=f.get('id'); f.clear(); f.set('id',fid)
                    cc.find('sourcetrack/trackindex').text='2'
                    for link in cc.findall('link'): cc.remove(link)
        for tr in self.root.iter('track'):
            vv=sorted(tr.findall('clipitem'),key=lambda z:int(z.findtext('start')))
            assert all(int(a.findtext('end'))<=int(b.findtext('start')) for a,b in zip(vv,vv[1:]))
            tr[:]=vv
            el(tr,'enabled','TRUE');el(tr,'locked','FALSE')
        # Resolve the legacy XML coordinates only after sorting and stereo
        # expansion; nominal audio lanes are no longer interchange tracks.
        for seq in self.ids.values():
            index={}
            for kind in ('video','audio'):
                for ti,tr in enumerate(seq.findall('media/'+kind+'/track'),1):
                    for ci,c in enumerate(tr.findall('clipitem'),1):
                        index[c.get('id')]=(kind,ti,ci,tr,c)
            groups={}
            for key,(_,_,_,_,c) in index.items():
                refs=tuple(n.findtext('linkclipref') for n in c.findall('link'))
                if refs: groups.setdefault(tuple(sorted(set(refs))),set()).add(key)
            for indexes in groups:
                members=[]
                for key in indexes:
                    if key not in index: raise ValueError('Invalid A/V clip link target')
                    members.append(key)
                    if index[key][0]=='audio' and key+'-right' in index:
                        members.append(key+'-right')
                members.sort(key=lambda key:(index[key][0]!='video',index[key][1],index[key][2]))
                for key in members:
                    c=index[key][4]
                    for l in c.findall('link'):c.remove(l)
                    for ref in members:
                        kind,ti,ci,target_tr,_=index[ref]
                        link=el(c,'link')
                        for k,v in [('linkclipref',ref),('mediatype',kind),('trackindex',ti),('clipindex',ci)]:el(link,k,v)
                        if kind=='audio' and target_tr.get('totalExplodedTrackCount')=='2':el(link,'groupindex',1)
        E.indent(self.root)
        with Path(out).open('xb') as f:
            f.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n'+E.tostring(self.root,encoding='utf-8'))

class SafeExportRefusal(ValueError):
    """A verified precondition stopped one-click export before it touched Premiere."""


def sequence_size(source):
    """The input sequence's own picture size: Premiere scales clips to it on import."""
    size=[(source.get('range') or {}).get(k) for k in ('width','height')]
    return tuple(size) if all(type(v) is int and 0<v<=16384 for v in size) else (1920,1080)

def output_suffix(out,mode):
    match=re.fullmatch(r'TimeSync-'+mode+r'-(\d{10,18})-([a-z0-9]{5,12})\.xml',out.name)
    if not match:raise ValueError('同工程导入须使用本次操作的唯一名称')
    return match[1]+'-'+match[2]


def chapter_export(plan,out,probe=media_info,*,output_here=False):
    snapshot=plan['source'];r=snapshot.get('range') or {}
    rate=ticks(r.get('timebase'));fps=Fraction(TICKS,rate) if rate and rate>0 else Fraction(30000,1001)
    if fps not in RATES:raise ValueError(f'暂不支持此序列帧率：{fps}')
    if snapshot['scope']!='timeline':raise ValueError('手动分段需要当前序列快照')
    report={'not_carried':[],'chapters':[],'fps':str(fps),'notice':'输出原始素材的区间和轨位，不复制调色、特效、速度或已嵌套序列。'}
    xml=Xml(fps,'TimeSync 分段预览');xml.size=sequence_size(snapshot);sequences=[];found={}
    suffix=output_suffix(out,'chapters') if output_here else ''
    ranges=[]
    frame=lambda a:round(Fraction(a,TICKS)*fps)
    for c in plan.get('chapters',[]):
        aa,bb=ticks(c.get('inPoint')),ticks(c.get('outPoint'))
        if aa is None or bb is None or aa<0 or bb<=aa:raise ValueError('分段入出点无效')
        if output_here and len(ranges)>=200:raise ValueError('一次最多生成 200 段')
        if any(x<bb and y>aa for x,y in ranges):raise ValueError('分段范围重叠')
        ranges.append((aa,bb))
        tail=(' · '+suffix) if suffix else ''
        name=f'{len(sequences)+1:02d}-{sanitize(c["title"])[:85-len(tail)]}{tail}' 
        todo=[]
        for i in snapshot['items']:
            st,en,ip,op=(ticks(i.get(k)) for k in ['start','end','inPoint','outPoint'])
            if st is None or en is None or en<=aa or st>=bb:continue
            lane=i.get('track'); kind=str(i.get('kind','')).upper()[:1]
            if i.get('status') not in ('online','pending') or not i.get('path') or kind not in ('A','V') or not isinstance(lane,int) or not 0<=lane<=127:
                report['not_carried'].append((name,i.get('id'),i.get('name'),'离线、嵌套或轨道类型未知'));continue
            if ip is None or op is None or i.get('speed') not in (None,1) or abs((op-ip)-(en-st))>int(TICKS/fps):
                report['not_carried'].append((name,i.get('id'),i.get('name'),'速度或源取样区间无法保证'));continue
            path=Path(i['path']).resolve()
            if path not in found:
                try:found[path]=probe(path)
                except (ValueError,subprocess.SubprocessError,OSError,KeyError):found[path]=None
            if not found[path] or not found[path]['video' if kind=='V' else 'audio']:
                report['not_carried'].append((name,i.get('id'),i.get('name'),'无法读取所选流'));continue
            was=max(aa,st);a=frame(was-aa);b=frame(min(bb,en)-aa);p=frame(ip+was-st)
            b=min(b,a+round(found[path]['seconds']*fps)-p)
            if b>a:todo.append((kind,lane,path,found[path],a,b,p,i))
        if not todo:
            report['not_carried'].append((name,None,None,'没有可生成的素材'));continue
        s=xml.make_sequence(name);sequences.append(s);pairs={}
        for k,l,path,m,a,b,p,i in todo:
            item=xml.add(s,k,l,path,m,a,b,p,not (i.get('disabled',False) or (k=='A' and i.get('trackMuted',False))))
            idx=(path,a,b,p)
            target=pairs.setdefault(idx,defaultdict(list));target[k].append(item)
        for gr in pairs.values():
            if len(gr.get('V',[]))==len(gr.get('A',[]))==1:xml.link(gr['V'][0],gr['A'][0])
        report['chapters'].append({'name':name,'items':len(todo),'duration_frames':int(s.findtext('duration'))})
    if not sequences:raise ValueError('没有可生成的分段')
    if output_here and len(sequences)!=len(ranges):
        raise SafeExportRefusal('有分段没有可导入的素材。未创建任何序列，请先检查离线或不支持的片段。')
    main='00-TimeSync 分段总序列'+(' '+suffix if suffix else '')
    total=xml.make_sequence(main);start=0
    if output_here:
        report['main_sequence_name']=main
        outside=[]
        for i in snapshot['items']:
            st,en=(ticks(i.get(k)) for k in ('start','end'))
            if st is not None and en is not None and en>st and not any(a<en and b>st for a,b in ranges):
                outside.append((None,i.get('id'),i.get('name'),'在所有分段范围之外'))
        report['not_carried'].extend(outside)
    for s in sequences:
        n=int(s.findtext('duration'))
        xml.link(*[xml.add(total,k,0,None,None,start,start+n,0,nest=s) for k in 'VA'])
        start+=n
    xml.finish(out)
    return report

class NoIndependentSyncSource(SafeExportRefusal):
    """A video and its own camera audio are not independent sync evidence."""


SYNC_STAGES = 5          # read, match, solve, xml, Premiere import (the panel's)
SECONDS_PER_AUDIO_SECOND = .0014   # reading and comparing, first run (M1 Pro, 11 h of sound: about a minute)


def sync_schedule(source_items, fps_ticks=TICKS):
    """Expected seconds per stage before anything is measured (audio length drives it)."""
    audio = 0.
    for item in source_items:
        if item.get('kind') == 'video':
            start, end = ticks(item.get('start')), ticks(item.get('end'))
            if start is not None and end is not None and end > start:
                audio += min((end-start)/fps_ticks, 2400.)
    n = len(source_items)
    return [.2+.003*n, 1.+SECONDS_PER_AUDIO_SECOND*audio+.002*n, .3, .2+.002*n, 2.+.05*n]


def section_export(plan, out, probe=media_info, *, output_here=False, progress=None):
    """The current-sequence sync, plus one sequence for every section the user marked."""
    if not plan.get('segmentAnchors'):
        return chronology_export(plan, out, probe, output_here=output_here, progress=progress)
    return timeline_sync_export(plan, out, probe, output_here=output_here, progress=progress)


def section_pieces(sections, positions, rows, groups, reach):
    """[(title, [(clip, start, first frame used, frames)])], each section counted from its own first frame.

    A clip belongs whole to one section. Where it was aligned by sound with clips of another section
    and runs on beside them for longer than `reach`, that stretch is shown there too.
    """
    out = []
    for title, keys in sections:
        own = set(keys)
        low = min(positions[k] for k in own)
        high = max(positions[k]+rows[k]['span'] for k in own)
        pieces = [(k, positions[k]-low, 0, rows[k]['span']) for k in own]
        for group in groups:
            if not own & group:
                continue
            for k in group - own:
                a, b = max(low, positions[k]), min(high, positions[k]+rows[k]['span'])
                if b-a > reach:
                    pieces.append((k, a-low, a-positions[k], b-a))
        out.append((title, pieces))
    return out


def day_sections(placed, rows, clocks, fps):
    """Stretches of the day on a finished main sequence; placed: id -> [first frame, frame after the last]."""
    from export.sections import time_sections
    pictures = [r for r in rows if r['kind'] == 'video' and r['id'] in placed]
    if not clocks:                                       # no clock was confirmed by sound: the cameras' own times
        clocks = {r['id']: r['capture'] + r['trim_seconds'] for r in pictures if r.get('capture') is not None}
    return time_sections([(r['id'], *placed[r['id']]) for r in pictures], clocks, fps)


def timeline_sync_export(plan, out, probe, *, output_here, progress=None):
    from engine import timeline_graph
    from export.chronology import capture_time, segment_rows

    source = plan['source']
    rate = ticks((source.get('range') or {}).get('timebase'))
    fps = Fraction(TICKS, rate) if rate and rate > 0 else Fraction(30000, 1001)
    if fps not in RATES:
        raise ValueError('暂不支持此序列帧率')
    def frame(value):
        return round(Fraction(value, TICKS) * fps)

    items = {item['id']: item for item in source['items']}
    if len(items) != len(source['items']):
        raise ValueError('重复的源片编号')
    expected = sync_schedule(source['items'])
    def note(stage, done, total, current=''):
        index = ('read', 'match', 'solve', 'xml').index(stage)
        if progress:
            progress(stage, index+1, SYNC_STAGES, done, total, current,
                     prior=expected[index], later=sum(expected[index+1:]))
    note('read', 0, len(items))
    for match in (plan.get('execution') or {}).get('matches') or []:
        if match.get('referenceId') not in items or match.get('itemId') not in items:
            raise ValueError('同步提案与来源不匹配')
    manual = plan.get('manualOffsetsFrames') or {}
    for key, delta in manual.items():
        if key not in items or type(delta) != int or abs(delta) > 600000:
            raise ValueError('无效手动偏移')

    rows, found, skipped = {}, {}, []
    for number, (key, item) in enumerate(items.items(), 1):
        note('read', number-1, len(items), Path(item['path']).name if item.get('path') else '')
        path = item.get('path')
        kind = item.get('kind')
        info = None
        if path and item.get('status') in ('online', 'pending') and kind in ('video', 'audio'):
            path = Path(path).resolve()
            if path not in found:
                try:
                    found[path] = probe(path)
                except (ValueError, subprocess.SubprocessError, OSError, KeyError):
                    found[path] = None
            info = found[path]
        if not info or not info.get(kind):
            skipped.append(dict(itemId=key, reason='media_not_openable'))
            continue
        ip, op, st, en = (ticks(item.get(k)) for k in ('inPoint','outPoint','start','end'))
        if (None in (ip, op, st, en) or min(ip, st) < 0 or op <= ip or en <= st
                or item.get('speed') not in (None, 1) or abs((op-ip)-(en-st)) > TICKS/fps):
            skipped.append(dict(itemId=key, reason='unsupported_trim_or_speed'))
            continue
        span = min(frame(op)-frame(ip), round(info['seconds']*fps)-frame(ip))
        if span <= 0:
            skipped.append(dict(itemId=key, reason='no_materializable_stream'))
            continue
        try:
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
        except OSError:
            identity = path
        rows[key] = dict(id=key, name=path.name, kind=kind, path=path, info=info,
                         camera=str(path.parent), capture=capture_time(path, info),
                         identity=identity, span=span, ip=frame(ip), start=st,
                         trim_seconds=ip/TICKS, seed=item)
    if not rows:
        raise SafeExportRefusal('无可生成的素材。')
    note('read', len(items), len(items))

    # Group only unambiguous A/V occurrences of the very same source range.
    occurrences = defaultdict(list)
    for key, row in rows.items():
        seed = row['seed']
        occurrences[(row['path'], *(seed.get(k) for k in ('start','end','inPoint','outPoint')))].append(key)
    linked = {}
    for group in occurrences.values():
        if len(group) == 2 and rows[group[0]]['kind'] != rows[group[1]]['kind']:
            video, audio = sorted(group, key=lambda key: rows[key]['kind'] != 'video')
            linked[video] = audio

    diagnostics = {}
    attached = {audio: video for video, audio in linked.items()}
    graph_rows = [r for key, r in rows.items() if key not in attached]
    pictures = [r for r in graph_rows if r['kind'] == 'video']
    if len({r['camera'] for r in pictures}) == 1 and len({r['seed'].get('track') for r in pictures}) > 1:
        for row in pictures:
            row['camera'] += '|V'+str(row['seed'].get('track'))
    boundaries, sections, by_place = plan.get('segmentAnchors') or [], [], 0
    if boundaries:                                       # a wrong boundary is told before anything is measured
        if not isinstance(boundaries, list) or len(boundaries) > 40:
            raise SafeExportRefusal('请在当前序列选择不超过 40 个分段起点。')
        try:
            sections, by_place = segment_rows(graph_rows, boundaries, sanitize(plan.get('firstSection') or '开场准备'))
        except ValueError as exc:
            raise SafeExportRefusal(str(exc)) from exc
    result, alone, clocks, different = None, set(), {}, set()
    if plan.get('onePass') is not False:
        from engine.anchor_recorder import is_derived
        from engine.onepass import collect, arrange
        from export.chronology import recorder_capture
        nodes = [r for r in graph_rows if r['kind'] == 'video' or not is_derived(r['path'])]
        for row in nodes:
            if row['kind'] == 'audio':
                row['capture'] = recorder_capture(row, graph_rows)
        evidence = collect(nodes, fps, progress=(lambda d, t, n: note('match', d, t, n)) if progress else None)
        if evidence.usable:
            note('solve', 0, 1)
            alone, clocks = evidence.alone, evidence.clocks
            result, _ = arrange(nodes, evidence.edges, fps, clocks=evidence.clocks,
                                pack_source_order=False, clock_only=evidence.different_sound)
            different = evidence.different_sound & (result.clock_placements.keys() | set(result.clock_placements.values()))
            diagnostics['onepass'] = evidence.report
            note('solve', 1, 1)
    if result is None:
        from engine.dense_retest import RetestStats
        from engine.time_first import PcmCache, SupplementStats
        retest = (PcmCache(SupplementStats()), RetestStats())
        result = timeline_graph.solve(graph_rows, fps, diagnostics, retest=retest, reference_id=plan.get('referenceId'),
                                      progress=(lambda stage, done, total, current: note(stage, done, total, current)) if progress else None)
    from engine.settle import join_cuts, settle
    clips = {r['id']: dict(file=str(r['path']), kind=r['kind'], span=r['span'], ip=r['ip'], start=frame(r['start']),
                           camera=r['camera'], clock=clocks.get(r['id'])) for r in graph_rows}
    groups = join_cuts(clips, [{key: result.positions[key]+manual.get(key, 0) for key in component.items}
                               for component in result.components if len(component.items) > 1])
    matched = {key for group in groups for key in group}
    for guest, host in result.clock_placements.items():
        block = next((group for group in groups if host in group), None)
        if block is None:
            block = {host: result.positions[host] + manual.get(host, 0)}
            groups.append(block)
        block[guest] = result.positions[guest] + manual.get(guest, 0)
    positions = settle(clips, groups, fps)
    for video, audio in linked.items():
        positions[audio] = positions[video]
        if video in matched:
            matched.add(audio)
    together = [set(g) | {linked[k] for k in g if k in linked} for g in groups]

    xml = Xml(fps, 'TimeSync 波形同步预览', preserve_stereo=True)
    suffix = output_suffix(out, 'chronology' if boundaries else 'sync') if output_here else ''
    name = ('TimeSync-锚点同步 '+suffix).strip() if boundaries else 'TimeSync-同步 '+suffix if output_here else 'TimeSync-同步候选'
    xml.size = sequence_size(source)
    placements = [dict(itemId=k, startFrame=positions[k], endFrame=positions[k]+rows[k]['span'],
                       sourceInFrame=rows[k]['ip'], matched=k in matched)
                  for k in sorted(rows, key=lambda k: (positions[k], k))]
    note('xml', 0, len(rows))

    # Orange means one thing: this one needs your eyes. A clip no other camera could have heard does not.
    resting = {k for k in rows if attached.get(k, k) in alone}

    def draw(title, pieces, seen=None):
        sequence, lanes, drawn = xml.make_sequence(title), defaultdict(list), {}
        for number, (key, st, skip, length) in enumerate(sorted(pieces, key=lambda p: (p[1], p[0]))):
            row = rows[key]
            if seen:
                seen('xml', number, len(rows), row['name'])
            seed = row['seed']
            kind = 'V' if row['kind'] == 'video' else 'A'
            width = row['info']['audio'].get('channels') if kind == 'A' else None
            route = (rows[attached.get(key, key)]['camera'], width)
            tracks = lanes[kind]
            lane = next((i for i, (end, assigned) in enumerate(tracks)
                         if end <= st and assigned == route), len(tracks))
            if lane > 127:
                raise SafeExportRefusal('素材重叠所需轨道超出支持范围。')
            tracks[lane:lane+1] = [(st+length, route)]
            clip = xml.add(sequence, kind, lane, row['path'], row['info'], st, st+length, row['ip']+skip,
                           not (seed.get('disabled') or (kind == 'A' and seed.get('trackMuted'))))
            if key not in matched and key not in resting:
                label = 'Cerulean' if attached.get(key, key) in different else 'Mango'
                el(el(clip[0], 'labels'), 'label2', label)
            drawn[key] = clip
        for video, audio in linked.items():
            if video in drawn and audio in drawn:
                Xml.link(drawn[video], drawn[audio])
        return lanes

    lanes = draw(name, [(k, positions[k], 0, rows[k]['span']) for k in rows], note)
    chapters = []
    keyed = [(title, [k for r in group for k in (r['id'], linked.get(r['id'])) if k]) for title, group in sections]
    for number, (title, pieces) in enumerate(section_pieces(keyed, positions, rows, together, round(60*fps)), 1):
        chapters.append(dict(name=f'{number:02d}-{sanitize(title)[:72]}'+(' · '+suffix if suffix else ''), items=len(pieces)))
        draw(chapters[-1]['name'], pieces)
    xml.finish(out)
    note('xml', len(rows), len(rows))
    aligned = sorted({str(rows[k]['path']) for k in matched})
    different_paths = {str(rows[k]['path']) for k in different} - set(aligned)
    return dict(fps=str(fps), matched_input_count=len(matched),
                graph_aligned_paths=aligned,
                different_sound_paths=sorted(different_paths),
                review_label_paths=sorted({str(r['path']) for k, r in rows.items() if k not in matched} - set(aligned) - different_paths),
                overlaps=len(result.used), chapters=chapters, used_sequence_rule=by_place,
                sections=day_sections({k: (positions[k], positions[k]+rows[k]['span']) for k in rows}, graph_rows, clocks, fps),
                not_carried=skipped, placements=placements, camera_tracks=len(lanes['V']),
                alone_paths=sorted({str(rows[k]['path']) for k in alone if k in rows and k not in matched} - set(aligned)),
                review_count=sum(k not in matched and attached.get(k, k) not in different for k in rows), diagnostics=diagnostics,
                graph_edges=[dict(referenceId=e.pair.a, itemId=e.pair.b, grade=e.grade,
                                  offsetFrames=float(e.pair.offset_frames)) for e in result.used],
                graph_dropped=[dict(referenceId=e.a, itemId=e.b, reason=e.reason) for e in result.dropped])


def sync_export(plan,out,probe=media_info,*,output_here=False,progress=None):
    sec=plan['source']; execution=plan.get('execution') or {}
    assert plan.get('version')==2
    # An explicitly analyzed audio-only draft still uses the review export.
    if sec['scope']=='timeline' and (not execution.get('matches') or
                                     any(row.get('kind')=='video' for row in sec['items'])):
        return timeline_sync_export(plan,out,probe,output_here=output_here,progress=progress)
    if execution.get('method')!='waveform' or execution.get('contentPolicy')!='proposal-only' or execution.get('tickRate')!=str(TICKS):
        raise ValueError('需要明确的本地波形提案')
    if execution.get('status') not in ('planned','partial') or not execution.get('matches'):
        raise ValueError('没有已确认的波形候选，不生成同步序列')
    rate=ticks((sec.get('range') or {}).get('timebase'))
    fps=Fraction(TICKS,rate) if rate and rate>0 else Fraction(30000,1001)
    if fps not in RATES:raise ValueError('暂不支持此序列帧率')
    frame=lambda a:round(Fraction(a,TICKS)*fps)
    items={row['id']:row for row in sec['items']}
    anchor=execution['anchorId']
    positions={anchor:0}
    unknown=list(execution.get('unknown') or [])
    for m in execution['matches']:
        key=m['itemId']
        d=ticks(m.get('relativeStartTicks'))
        if d is None or key not in items or key in positions or m['referenceId']!=anchor:
            raise ValueError('同步提案与来源不匹配')
        positions[key]=d
    if not set(positions)<=items.keys():raise ValueError('未知的源片编号')
    manual=plan.get('manualOffsetsFrames') or {}
    for k,n in manual.items():
        if k not in items or type(n)!=int or abs(n)>600000:raise ValueError('无效手动偏移')
    report={'matched_input_count':0,'not_carried':unknown,'placements':[],
            'verificationStatus':'candidate_review',
            'notice':'这是待复核的波形同步候选，按帧落点，并非独立证据确认；未确认媒体不会被移动，也不会叠进同步序列。'}
    found={};placements=[]
    for k,offset in positions.items():
        i=items[k]
        if not i.get('path') or i.get('status') not in ('online','pending'):
            unknown.append({'itemId':k,'reason':'media_not_openable'});continue
        path=Path(i['path']).resolve()
        if path not in found:
            try:found[path]=probe(path)
            except (ValueError,subprocess.SubprocessError,OSError,KeyError):found[path]=None
        info=found[path]
        if not info:
            unknown.append({'itemId':k,'reason':'media_not_openable'});continue
        kind=i['kind']
        if sec['scope']=='timeline':
            a,b=(ticks(i.get(x)) for x in ('inPoint','outPoint'))
            st,en=(ticks(i.get(x)) for x in ('start','end'))
            if None in (a,b,st,en) or a<0 or b<=a or abs((b-a)-(en-st))>int(TICKS/fps):
                unknown.append({'itemId':k,'reason':'unsupported_trim_or_speed'});continue
            start=frame(offset)+manual.get(k,0)
            ip=frame(a);length=frame(b)-ip
            options=['A']
        elif sec['scope']=='project':
            start=frame(offset)+manual.get(k,0)
            ip=0;length=round(info['seconds']*fps)
            options=['V','A']
        else:raise ValueError('未知的范围')
        length=min(length,round(info['seconds']*fps)-ip)
        kinds=[kk for kk in options if info['video' if kk=='V' else 'audio']]
        if length<=0 or not kinds:
            unknown.append({'itemId':k,'reason':'no_materializable_stream'});continue
        placements.append((start,length,ip,path,k,kinds))
    keys={z[4] for z in placements}
    if anchor not in keys or len(keys)<2:raise ValueError('复核时未能定位可用的参考片和候选片')
    if output_here:
        identities=set()
        for _,_,_,path,_,_ in placements:
            try:
                stat=path.stat()
                identity=(stat.st_dev,stat.st_ino)
            except OSError:
                # Unverifiable files do not count as independent evidence.
                continue
            identities.add(identity)
        if len(identities)<2:
            raise NoIndependentSyncSource('没有对齐两个独立音源；同一素材的画面和机内声不算两路。未生成新序列。')
        report['independent_source_count']=len(identities)

    if max(p[0]+p[1] for p in placements)-min(p[0] for p in placements)>round(fps*60*60*12):
        raise ValueError('同步候选跨越过长，拒绝生成')
    report['matched_input_count']=len(keys)
    shift=-min(z[0] for z in placements)
    xml=Xml(fps,'TimeSync 波形同步预览',preserve_stereo=True);xml.size=sequence_size(plan['source'])
    name='TimeSync-同步候选 待复核'
    if output_here:
        name='TimeSync-同步候选 待复核 '+output_suffix(out,'sync')
    sequence=xml.make_sequence(name)
    lanes={'V':[],'A':[]}; audio_widths=[]; rendered=[];seen=set()
    for st,length,ip,path,key,kinds in sorted(placements,key=lambda z:(z[0],z[3].as_posix(),z[4])):
        st+=shift;en=st+length
        report['placements'].append({'itemId':key,'startFrame':st,'endFrame':en,'sourceInFrame':ip})
        for kind in kinds:
            signature=(kind,path,st,en,ip)
            if signature in seen:continue
            seen.add(signature)
            ll=lanes[kind]
            width=found[path]['audio'].get('channels') if kind=='A' else None
            lane=next((j for j,e in enumerate(ll) if e<=st and (kind!='A' or audio_widths[j]==width)),len(ll))
            if lane==len(ll):
                ll.append(en)
                if kind=='A':audio_widths.append(width)
            else:ll[lane]=en
            rendered.append((kind,lane,st,en,ip,path,key))
    bounds=sorted({f for k,l,a,b,p,u,i in rendered for f in (a,b)})
    for a,b in zip(bounds,bounds[1:]):
        here=[v for v in rendered if v[2]<=a<v[3]]
        audio=[v for v in here if v[0]=='A' and not (items[v[-1]].get('trackMuted') or items[v[-1]].get('disabled'))]
        pref=min(audio,key=lambda z:(found[z[5]].get('video') is not None,z[-1]!=anchor,z[1])) if audio else None
        pairs=defaultdict(dict)
        for k,l,st,en,ip,path,key in here:
            clip=xml.add(sequence,k,l,path,found[path],a,b,ip+a-st,
                         (k=='V' and not items[key].get('disabled')) or (k=='A' and pref is not None and pref[1]==l))
            pairs[path,st,en,ip][k]=clip
        for group in pairs.values():
            if len(group)==2:xml.link(group['V'],group['A'])
    xml.finish(out)
    return report

def spread_recorders(rows,solution,audio_routes):
    """Give a recorder its own track when it would overlap another one of its folder."""
    end={};top=max(r['lane'] for r in rows)
    for r in sorted((r for r in rows if r['kind']=='audio'),key=lambda r:(solution.positions[r['id']],r['id'])):
        start=solution.positions[r['id']]
        if start<end.get(r['lane'],start):
            top=max(top,max(lane for lane,_ in audio_routes))+1;r['lane']=top
        end[r['lane']]=start+r['span']
        audio_routes.setdefault((r['lane'],r['info']['audio'].get('channels')),len(audio_routes))


def chronology_export(plan,out,probe=media_info,*,output_here=False,solve=None,recorder_solve=None,local_solve=None,span_check=None,progress=None):
    from export.chronology import (local_utc_offset, camera_zone_offset, recorder_capture, capture_time,
                                   segment_rows, merge_order, linear_blocks, unoccupied_overlaps,
                                   verified_subspans, trusted_clocks)
    source=plan['source']
    folder_policy=source.get('folderRecorderPolicy') is True
    graph_policy=folder_policy and plan.get('folderGraph') is True
    if source.get('scope')!='timeline':raise ValueError('按拍摄时间整理需要当前序列')
    tb=ticks((source.get('range') or {}).get('timebase'))
    fps=Fraction(TICKS,tb) if tb else Fraction(30000,1001)
    if fps not in RATES:raise SafeExportRefusal('序列帧率不支持，未导入。')
    xml=Xml(fps,'TimeSync 拍摄时间整理',preserve_stereo=True);xml.size=sequence_size(source)
    suffix=output_suffix(out,'chronology') if output_here else ''
    boundaries=plan.get('segmentAnchors') or []
    name=('TimeSync-锚点同步' if boundaries else 'TimeSync-机位上下分轨')+(' '+suffix if suffix else '')
    seq=xml.make_sequence(name)
    rows=[];not_carried=[];cache={};audio={};attached=set()
    f=lambda t:round(Fraction(t,TICKS)*fps)
    source_items=source.get('items',[])
    for i in source_items:
        if i.get('kind')=='audio':
            k=tuple(i.get(t) for t in ('path','start','end','inPoint','outPoint'))
            audio.setdefault(k,[]).append(i)
    for i in sorted(source_items,key=lambda r:r.get('kind')!='video'):
        if i['id'] in attached:continue
        if i.get('status') not in ('online','pending') or not i.get('path') or i.get('speed') not in (None,1):
            not_carried.append(i['id']);continue
        p=Path(i['path']).resolve()
        if p not in cache:
            try: cache[p]=probe(p)
            except (ValueError,subprocess.SubprocessError,OSError,KeyError):cache[p]=None
        m=cache[p]
        kind=i.get('kind')
        if not m or kind not in ('video','audio') or not m.get(kind):
            not_carried.append(i['id']);continue
        ip,op,st,en=(ticks(i.get(k)) for k in ('inPoint','outPoint','start','end'))
        if None in (ip,op,st,en) or min(ip,st)<0 or min(op-ip,en-st)<=0 or abs((op-ip)-(en-st))>TICKS/fps:
            not_carried.append(i['id']);continue
        span=min(f(op)-f(ip),f(en)-f(st),round(m['seconds']*fps)-f(ip))
        if span<=0:not_carried.append(i['id']);continue
        key=tuple(i.get(t) for t in ('path','start','end','inPoint','outPoint'))
        links=audio.get(key,[])
        # Pair only exactly one explicit audio occurrence; never infer a mute state.
        partner=links[0] if kind=='video' and len(links)==1 and m.get('audio') and links[0].get('status') in ('online','pending') and links[0].get('speed') in (None,1) else None
        if partner:attached.add(partner['id'])
        rows.append(dict(id=i['id'],name=p.name,camera=str(p.parent),path=p,info=m,span=span,ip=f(ip),start=st,
            capture=capture_time(p,m) if kind=='video' else None,timecode=m.get('timecode') if kind=='video' else None,trim_seconds=ip/TICKS,
            seed=i, kind=kind, audio=partner or (i if kind=='audio' else None),
            disabled=i.get('disabled',False)))
    if not rows:raise SafeExportRefusal('无可整理片段，未导入。')
    # If a flat media folder contains several camera lanes, those explicit
    # video tracks are the only usable source-group hint.
    pictures=[r for r in rows if r['kind']=='video']
    if len({r['camera'] for r in pictures})==1 and len({r['seed'].get('track') for r in pictures})>1:
        for r in pictures:r['camera']+='|V'+str(r['seed'].get('track'))
    # Fixed routes do not depend on match success, overlap slots or chapters.
    camera_lanes={c:n for n,c in enumerate(sorted({r['camera'] for r in pictures}))}
    standalone={(r['camera'],r['seed'].get('track',0)) for r in rows if r['kind']=='audio'}
    sound_lanes={k:n+len(camera_lanes) for n,k in enumerate(sorted(standalone))}
    if len(camera_lanes)+len(sound_lanes)>62:raise SafeExportRefusal('素材机位或录音分组过多，未导入。')
    for r in rows:
        r['lane']=camera_lanes[r['camera']] if r['kind']=='video' else sound_lanes[(r['camera'],r['seed'].get('track',0))]
    audio_routes={k:n for n,k in enumerate(sorted({(r['lane'],r['info']['audio'].get('channels')) for r in rows if r['audio']}))}
    if not isinstance(boundaries,list) or len(boundaries)>40:
        raise SafeExportRefusal('请在当前序列选择不超过 40 个分段起点。')
    try: sections, fallback=segment_rows(rows,boundaries,sanitize(plan.get('firstSection') or '开场准备'))
    except ValueError as exc:raise SafeExportRefusal(str(exc)) from exc
    onepass=None;onepass_nodes=set();clock_arranged=set()
    if graph_policy and solve is None and local_solve is None and recorder_solve is None and plan.get('onePass') is not False:
        from engine.anchor_recorder import is_derived
        from engine.onepass import collect, arrange
        nodes=[r for r in rows if r['audio'] and not (r['kind']=='audio' and
               (is_derived(r['path']) or r['disabled'] or r['audio'].get('trackMuted')))]
        for r in nodes:
            if r['kind']=='audio':r['capture']=recorder_capture(r,rows)
        onepass=collect(nodes,fps,progress=(lambda d,t,n:progress('audio',2,4,d,t,n)) if progress else None)
        if onepass.usable:
            solve=lambda payload:{}                  # the legacy evidence flow stays unused
            whole,_=arrange([r for r in rows if r['kind']=='video' or r in nodes],onepass.edges,fps,clocks=onepass.clocks,clock_only=onepass.different_sound)
            held={k for u in whole.used for k in (u.pair.a,u.pair.b)}
            onepass_nodes={r['id'] for r in rows if r['kind']=='audio' and r['id'] in held}
            # Clips that share sound belong together even if a wrong camera clock
            # put them on two sides of a section cut.
            home={r['id']:k for k,(_,group) in enumerate(sections) for r in group}
            for component in whole.components:
                homes=[home[i] for i in component.items if i not in onepass_nodes]
                if len(component.items)>1 and homes:
                    target=max(sorted(set(homes)),key=homes.count)
                    home.update(dict.fromkeys(component.items,target))
            home.update({guest:home[host] for guest,host in whole.clock_placements.items()})
            sections=[(title,[r for r in rows if home[r['id']]==k]) for k,(title,_) in enumerate(sections)]
            sections=[z for z in sections if z[1]]
        else:onepass=None
    anchor_receipt=None;anchor_row=None;anchor_info=None;anchor_results={};anchor_edges=[];anchor_section=None
    if graph_policy and onepass is None and plan.get('anchorRecorder') is not False:
        from engine.anchor_recorder import pick_anchor, MIN_ANCHOR_SECONDS
        anchor_row=pick_anchor(rows,plan.get('anchorRecorderId'))
        if anchor_row is not None and anchor_row['span']<MIN_ANCHOR_SECONDS*fps:anchor_row=None
    if anchor_row is not None:
        # The recorder is one node of the ordinary folder graph: locate every
        # clip on it first, then let the usual evidence flow add its own edges.
        from export.anchor_timeline import prepare
        anchor_row['capture']=recorder_capture(anchor_row,rows)
        n_match=sum(r['kind']=='video' and bool(r['info'].get('audio')) for r in rows)
        emit=(lambda d,t,n:progress('audio',2,4,d,t+n_match,n)) if progress else None
        anchor_results,anchor_edges,anchor_info=prepare(rows,anchor_row,fps,progress=emit)
        located={i for i,res in anchor_results.items() if res.status=='placed'}
        counts=[sum(r['id'] in located for r in group) for _,group in sections]
        if located:
            anchor_section=counts.index(max(counts))
            moved=[(title,[r for r in group if r is not anchor_row and (r['id'] not in located or k==anchor_section)])
                   for k,(title,group) in enumerate(sections)]
            moved[anchor_section][1].extend(r for k,(_,group) in enumerate(sections) if k!=anchor_section
                                            for r in group if r['id'] in located)
            kept=[i for i,(_,group) in enumerate(moved) if group]
            anchor_section=kept.index(anchor_section)
            sections=[moved[i] for i in kept]
        else:
            anchor_row=None;anchor_edges=[]
    anchor_units=anchor_info['units'] if anchor_info else 0
    # The full 16D evidence flow below is the seed. Afterwards, clock offsets learned
    # from its blue pairs (and the recorder) let still-orange clips be dealt to their
    # corrected time and compared only with overlapping clips there (engine.time_first).
    timefirst=graph_policy and solve is None and plan.get('timeFirst') is not False
    clock_learner=None;time_first_report=None;matcher_units=0;retest=None
    if timefirst:
        from engine.time_first import ClockLearner,SupplementStats,PcmCache
        zone=local_utc_offset(rows)
        for r in rows:
            if r['kind']=='video':
                own=camera_zone_offset(r['path'],r['info'])
                r['zone_offset']=zone if own is None else own
        clock_learner=ClockLearner(rows,fps)
        if anchor_row is not None:clock_learner.learn_from_recorder(anchor_results,anchor_row)
        time_first_report=vars(SupplementStats())
        tf_cache=PcmCache(SupplementStats())
        from engine.dense_retest import RetestStats
        retest_stats=RetestStats()
        retest=(tf_cache,retest_stats)         # weak single edges: dense re-measurement, same PCM cache
    if progress and anchor_units:
        base_progress=progress
        audio_offset=anchor_units+matcher_units
        # Building the graphs per section is real work after the clip analysis;
        # give it its own share (15 %) of the audio step instead of 1/N units.
        graph_share=max(len(sections),round(.15*audio_offset))
        def progress(stage,index,count,done,total,name='',_base=base_progress,_n=audio_offset,_w=graph_share):
            if stage!='audio':return _base(stage,index,count,done,total,name)
            return _base(stage,index,count,_n+round(done*_w/max(total,1)),_n+_w,name)
    if anchor_row is not None:
        # Cameras compare against the anchor_row-located clips only.
        rows_for_recorders=[r for r in rows if r is not anchor_row]
    else:
        rows_for_recorders=rows
    recorder_diagnostics={}
    candidate_diagnostics={}
    graph_aligned=set()
    parallel=(folder_policy and solve is None and local_solve is None and len(sections)>1
              and len(rows)>=120 and not plan.get("enhancedAudioReview"))
    job_audio=None
    project_solve=None
    timings=defaultdict(float)
    project_sequences=[]
    project_report=dict(searched=0,excluded=0,attempts=[],accepted=[],sequences=[],
                        seconds=dict(decode=0.,coarse=0.,refine=0.))
    phase={r['id']:j for j,(_,group) in enumerate(sections,1) for r in group}
    compared=set()
    if solve is None:
        from engine.manual_sync import plan_sync
        from engine.recorder_locator import recorder_pairs, short_recorder_pairs
        from engine.local_pairs import nearby_camera_pairs
        from engine.landmark_pairs import nominate,independent_span
        from engine.job_decode_cache import DecodeCache
        job_audio=DecodeCache()
        if folder_policy:
            from engine.folder_project import nominate as project_solve, aligned_sequences, place_in_chronology
        solve=lambda payload:plan_sync(payload,decode_fn=job_audio)
        if span_check is None:span_check=independent_span
        if local_solve is None:
            def local_solve(rows,fps,base):
                return [*nearby_camera_pairs(rows,fps,base,diagnostics=candidate_diagnostics,decode_fn=job_audio,compared=compared),*nominate(rows,fps,diagnostics=candidate_diagnostics,compared=compared)]
        if recorder_solve is None:
            def recorder_progress(stage):
                if progress:
                    return lambda done,total,name: progress(stage,2,4,done,total,name)
                return None
            recorder_solve=(lambda rr,rate:[
                *recorder_pairs(rr,rate,windowed=True,phase=phase,diagnostics=recorder_diagnostics,
                                bounded=True,progress=recorder_progress("recorder")),
                *short_recorder_pairs(rr,rate,diagnostics=recorder_diagnostics,
                                      bounded=True,progress=recorder_progress("recorder_short"))
            ]) if folder_policy else recorder_pairs

    if graph_policy:
        from engine.folder_graph import FULLSPAN_AUDIO_SECONDS, FULLSPAN_PAIRS
        fullspan_rows=sum(r["kind"]=="video" for r in rows)
        fullspan_carry=dict(pairs=0,audioSeconds=0.)

    def write(s,r,start,source_skip,length,mute=False):
        lane=r['lane']
        ip=r['ip']+source_skip; opts=[]
        if r['kind']=='video':
            opts.append(xml.add(s,'V',lane,r['path'],r['info'],start,start+length,ip,not r['disabled']))
            if folder_policy:xml.fit(opts[-1][0],r['info']['video'])
        au=r['audio']
        if au:
            wd=r['info']['audio'].get('channels')
            if wd not in (1,2):raise SafeExportRefusal('存在未支持的音频格式，未导入。')
            # Folder results never hide audio: no automatic mute or disable.
            on=True if folder_policy else not (mute or au.get('disabled') or au.get('trackMuted'))
            opts.append(xml.add(s,'A',audio_routes[lane,wd],r['path'],r['info'],start,start+length,ip,on))
        if len(opts)==2:xml.link(*opts)
    global_proposals=defaultdict(list)
    cross_recorders={r['id']:r for r in rows if r['kind']=='audio' and r['id'] not in onepass_nodes} if folder_policy else {}
    global_used=defaultdict(list)
    recorder_by_chapter=defaultdict(lambda:defaultdict(list))
    placed_recorder_evidence=defaultdict(list)
    recorder_started=time.monotonic()
    if (boundaries or folder_policy) and recorder_solve:
        all_rows={r['id']:r for r in rows}
        for m in recorder_solve(rows_for_recorders,fps):
            ref=all_rows.get(m.get('referenceId')); rec=all_rows.get(m.get('itemId'))
            if not ref or not rec or ref['kind']!='video' or rec['kind']!='audio':continue
            j=phase[ref['id']]
            global_proposals[j].append(m)
            if j!=phase[rec['id']]:
                cross_recorders[rec['id']]=rec
    timings["recorder_prepare"]=time.monotonic()-recorder_started
    if progress and onepass is None: progress('audio',2,4,0,len(sections),'准备机位')
    analysis={}
    project_analysis={}
    if parallel:
        from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
        from tempfile import TemporaryDirectory
        from engine.folder_analysis import analyze_section, analyze_project
        from engine.folder_project import MIN_ANCHOR_SECONDS
        started=time.monotonic()
        with TemporaryDirectory(prefix="timesync-section-status-") as tmp:
            with ProcessPoolExecutor(max_workers=min(4,len(sections)+1)) as pool:
                pending={}
                total_tasks=len(sections)
                completed_tasks=0
                for index,(title,group) in enumerate(sections,1):
                    status=Path(tmp)/str(index)
                    included=[r for r in group if r["id"] not in cross_recorders]
                    if any(r["kind"]=="video" and r["span"]>=MIN_ANCHOR_SECONDS*fps for r in included):
                        future=pool.submit(analyze_project,included,fps)
                        pending[future]=(index,title+" · 全长波形",None)
                        total_tasks+=1
                    task=pool.submit(analyze_section,included,fps,
                                     {k:v for k,v in source.items() if k!="items"},status if progress else None)
                    pending[task]=(index,title,status)
                while pending:
                    done,_=wait(pending,timeout=.75 if progress else None,return_when=FIRST_COMPLETED)
                    for task in done:
                        index,title,status=pending.pop(task)
                        if status is None:
                            project_analysis[index]=task.result()
                        else:
                            analysis[index]=task.result()
                        completed_tasks+=1
                    if progress:
                        active=[]
                        for _,label,status in pending.values():
                            try: active.append((status.stat().st_mtime_ns,status.read_text(encoding="utf-8") or label) if status else (0,label))
                            except (OSError,UnicodeError): active.append((0,label))
                        progress("audio",2,4,completed_tasks,total_tasks,max(active)[1] if active else title)
        timings["parallel_analysis_wall"]=time.monotonic()-started
    placed_nodes=[];unplaced_nodes=[]
    summaries=[]; prepared=[]; waveform_unknown=[]; reviewed_candidates=0; joint_reviewed=0
    for j,(title,original) in enumerate(sections,1):
        compared=set()
        if progress and not parallel and onepass is None: progress('audio',2,4,j-1,len(sections),title)
        rr=[r for r in original if r['id'] not in cross_recorders]
        tail=' · '+suffix if suffix else ''
        sub=xml.make_sequence(f'{j:02d}-{sanitize(title)[:72]}{tail}') if boundaries else None
        ix={**cross_recorders,**{r['id']:r for r in rr},**({anchor_row['id']:anchor_row} if anchor_row is not None else {})}
        match_plan={'version':2,'source':{**source,'items':[r['seed'] for r in rr]}}
        cached_project=None
        if parallel:
            ex,local_matches,work,diagnostics,compared=analysis.pop(j)
            for k,v in work.items(): timings[k]+=v
            for k,v in diagnostics.items():
                if k=="review_candidates":
                    candidate_diagnostics.setdefault(k,[]).extend(v)
                elif k=="job_decode_cache":
                    counts=candidate_diagnostics.setdefault(k,defaultdict(int))
                    for metric,n in v.items(): counts[metric]+=n
                else:
                    candidate_diagnostics[k]=candidate_diagnostics.get(k,0)+v
            cached_project=[]
            if j in project_analysis:
                cached_project,project=project_analysis.pop(j)
                for k in ("searched","excluded"): project_report[k]+=project[k]
                for k,v in project["seconds"].items(): project_report["seconds"][k]+=v
                project_report["attempts"].extend(project["attempts"])
        else:
            started=time.monotonic()
            if folder_policy and job_audio is not None:
                job_audio.prewarm(match_plan['source']['items'],'timeline')
            timings["timeline_decode_prewarm"]+=time.monotonic()-started
            started=time.monotonic()
            ex=solve(match_plan).get('execution',{}) if rr else {}
            timings["timeline_match"]+=time.monotonic()-started
            started=time.monotonic()
            local_matches=list(local_solve(rr,fps,ex)) if local_solve else []
            timings["local_and_landmark"]+=time.monotonic()-started
        waveform_unknown.extend(ex.get("unknown",[]))
        started=time.monotonic()
        if folder_policy:
            # Whole-file corroboration is diagnostic only, limited per job.
            # It never feeds placements or upgrades uncertain candidates.
            from engine.global_review import audit_candidates, MAX_AUDITS
            candidates=candidate_diagnostics.get('review_candidates',[])
            new=candidates[reviewed_candidates:]
            audit_candidates(new,rr,fps,budget=max(0,MAX_AUDITS-reviewed_candidates))
            reviewed_candidates=len(candidates)
        ordered=merge_order(rr,ex,TICKS) if onepass is None else []
        clock_matches={}
        anchor=ix.get(ex.get('anchorId')); used=defaultdict(list)
        covers_by_anchor=defaultdict(list)
        waveform_failures=0
        def accept(ref,m,*,recorder=False,used=used,covers_by_anchor=covers_by_anchor,record=True):
            nonlocal waveform_failures
            r=ix.get(m.get('itemId')); rel=ticks(m.get('relativeStartTicks'))
            if r is None or r['lane']==ref['lane'] or r['path']==ref['path'] or m.get('bridgeId') or rel is None:return
            if graph_policy and r['kind']==ref['kind']=='video':return
            if r['kind']=='audio' and (r['disabled'] or r['audio'].get('trackMuted')):return
            if r['kind']=='audio' and ref['kind']=='audio':return
            if recorder and (r['kind']!='audio' or ref['kind']!='video'):return
            covers=covers_by_anchor[ref['id']]
            ranges=m.get('verifiedItemRanges',[])
            preverified=None
            picture_pair=ref['kind']==r['kind']=='video'
            shift=f(rel)
            # Only expand a measured picture match after a separate full-span
            # waveform recheck; a failed check retains the original support.
            if ranges and span_check and picture_pair:
                bi=max(0,-shift); ai=bi+shift
                length=min(ref['span']-ai,r['span']-bi)
                if round(3*fps)<=length<=round(60*fps) and span_check(ref,r,ai,bi,length,fps):
                    ranges=[[str(round(Fraction(bi*TICKS, fps))),str(round(Fraction((bi+length)*TICKS, fps)))]]
                    preverified=(ai,bi,length)
            for w in ranges:
                if not isinstance(w,list) or len(w)!=2:continue
                lo,hi=map(ticks,w)
                if lo is None or hi is None or lo<0 or hi<=lo:continue
                if preverified is None:
                    bi=f(lo)
                    if folder_policy and picture_pair:
                        bi=max(bi,-shift)
                        ai=bi+shift
                    else:
                        ai=f(lo+rel)
                else:
                    ai,bi,_=preverified
                length=min(f(hi)-bi,ref['span']-ai,r['span']-bi)
                if min(ai,bi)<0 or length<round(2*fps):continue
                on_reference=[(t['ai'],t['ai']+t['length']) for t in covers
                              if t['r']['lane']==r['lane'] or (r['kind']=='audio' and t['r']['kind']=='audio')]
                if recorder:
                    reserved=used[r['id']]+global_used[r['id']] if r['id'] in cross_recorders else used[r['id']]
                    free=unoccupied_overlaps(ai,bi,length,reserved,on_reference,round(3*fps))
                else:
                    if any(max(bi,l)<min(bi+length,h) for l,h in used[r['id']]):continue
                    if any(max(ai,l)<min(ai+length,h) for l,h in on_reference):continue
                    free=[(ai,bi,length)]
                spans=[]
                for a,b,n in free:
                    checked=[(a,b,n)]
                    if span_check and (a,b,n)!=preverified:
                        checked=verified_subspans(a,b,n,round(3*fps),
                             lambda a,b,n:span_check(ref,r,a,b,n,fps))
                    if record and checked!=[(a,b,n)]:waveform_failures+=1
                    spans.extend(checked)
                if record and spans and ref['kind']==r['kind']=='video':
                    clock_matches[(ref['id'],r['id'])]=m
                for aa,bb,nn in spans:
                    used[r['id']].append((bb,bb+nn))
                    covers.append(dict(r=r,ai=aa,bi=bb,length=nn,external=ref['kind']=='audio' or r['kind']=='audio',
                                       confidence=m.get('score',0),windows=m.get('validWindows',0),rawTicks=rel,legacyShift=f(lo+rel)-f(lo)))
        if anchor:
            for m in ex.get('matches',[]):
                if m.get('referenceId')==anchor['id']:accept(anchor,m)
        if local_solve:
            for m in sorted(local_matches,key=lambda m:(-m.get('validWindows',0),-m.get('score',0),m['referenceId'])):
                ref=ix.get(m['referenceId']);item=m['itemId']
                if ref and not used[ref['id']] and not covers_by_anchor[item]:accept(ref,m)
        if recorder_solve:
            proposals=global_proposals[j] if boundaries or folder_policy else recorder_solve(rr,fps)
            for m in sorted(proposals,key=lambda m:(-m.get('validWindows',0),-m.get('score',0),m['referenceId'])):
                ref=ix.get(m['referenceId']);item=m['itemId']
                # No chained shifts: references stay on the base timeline, not on a moved overlay.
                # A recorder used as a base for camera matches must also stay in place.
                if ref and ref['id'] not in cross_recorders and not used[ref['id']] and not covers_by_anchor[item]:accept(ref,m,recorder=True)
        if folder_policy and plan.get('enhancedAudioReview') is True:
            # Advisory discovery works even with no confirmed audio anchor.
            # It never produces an overlap or feeds clock calibration.
            from engine.anchorless import search_rows,usable_review,drift_holdout
            from engine.global_review import audit_candidates,MAX_AUDITS
            previews=search_rows(rr,fps,diagnostics=candidate_diagnostics)
            prior=candidate_diagnostics.setdefault('review_candidates',[])
            seen={tuple(sorted((c['referenceId'],c['itemId']))) for c in prior}
            previews=[c for c in previews if tuple(sorted((c['referenceId'],c['itemId']))) not in seen]
            previews.sort(key=lambda c:(c['coarseEvidence']['ambiguous'],-c['coarseEvidence']['score'],c['referenceId'],c['itemId']))
            audit_candidates(previews,rr,fps,budget=max(0,MAX_AUDITS-reviewed_candidates))
            # Keep every rough candidate in diagnostics, but only show a
            # human-review candidate if both independent middle windows beat
            # their remote alternatives and agree in offset. Never auto-place.
            candidate_diagnostics['anchorless_preview_diagnostics']=previews
            shown=[c for c in previews if usable_review(c)]
            for c in shown:
                ref=ix.get(c['referenceId']);item=ix.get(c['itemId'])
                if ref and item:
                    relative=float(c['relativeSeconds'])-ref['trim_seconds']+item['trim_seconds']
                    c['driftReview']=drift_holdout(ref,item,relative,fps)
            candidate_diagnostics['anchorless_reviewable']=len(shown)
            prior.extend(shown);reviewed_candidates+=len(previews)
            # Advisory only; never feed these estimates into placement or clocks.
            # At most two short-in-long searches and listening previews per job.
            from engine.short_joint import review_candidate
            for candidate in prior:
                if candidate.get('jointReview') is not None:continue
                if joint_reviewed>=2:
                    candidate['jointReview']={'status':'not_searched_budget','decision':'review_only'}
                    continue
                ref=ix.get(candidate.get('referenceId'));item=ix.get(candidate.get('itemId'))
                if not ref or not item:continue
                a={'path':ref['path'],'duration':float(ref['span']/fps),'trim':ref['trim_seconds']}
                b={'path':item['path'],'duration':float(item['span']/fps),'trim':item['trim_seconds']}
                preview=Path(out).with_name('TimeSync-待核试听-'+suffix+'-'+str(joint_reviewed+1)+'.wav')
                candidate['jointReview']=review_candidate(a,b,preview)
                candidate['jointReview']['offsetCorrectionSeconds']=ref['trim_seconds']-item['trim_seconds']
                joint_reviewed+=1
        if graph_policy:
            from engine.folder_graph import as_audio_edge, solve_folder, graph_receipt, render_blocks
            if onepass is not None:
                members={r['id'] for r in rr}
                solution,idle=arrange(rr,[e for e in onepass.edges if e.a in members and e.b in members],fps,
                                      clocks={k:v for k,v in onepass.clocks.items() if k in members},
                                      clock_only=onepass.different_sound)
                clock_arranged.update(solution.clock_placements)
                clock_arranged.update(solution.clock_placements.values())
                graph_rows=[r for r in rr if r['id'] in solution.positions]
                for r in idle:unplaced_nodes.append(r)
                spread_recorders(graph_rows,solution,audio_routes)
                clocks=onepass.clocks;expansion={};at_anchor=False
                placed_nodes.extend((j,r) for r in graph_rows if r['kind']=='audio')
            else:
                discovered=(cached_project if parallel else project_solve(rr,fps,project_report)) if project_solve else []
                matches=[*ex.get('matches',[]),*local_matches,*discovered]
                row_map={r['id']:r for r in rr}
                calibrated=[m for m in matches if as_audio_edge(m,row_map,fps) is not None]
                clocks=trusted_clocks(rr,calibrated,TICKS)
                expansion={}
                # Reserve a share for later sections and carry unused work forward.
                share=sum(r["kind"]=="video" for r in original)/max(1,fullspan_rows)
                fullspan_carry["pairs"]+=FULLSPAN_PAIRS*share
                fullspan_carry["audioSeconds"]+=FULLSPAN_AUDIO_SECONDS*share
                graph_budget=dict(fullspan_carry,pairs=int(fullspan_carry["pairs"]+1e-9))
                at_anchor=anchor_row is not None and j-1==anchor_section
                graph_rows=[*rr,anchor_row] if at_anchor else rr
                graph_ids={r['id'] for r in graph_rows}
                reference=anchor_row['id'] if at_anchor else plan.get('referenceId')
                seed_evidence=[]
                solution=solve_folder(graph_rows,matches,fps,reference,clocks,budget=graph_budget,diagnostics=expansion,
                                      extra_edges=list(anchor_edges) if at_anchor else [],evidence_out=seed_evidence,retest=retest)
                if timefirst:
                    # Extra evidence only: learned clock offsets, corrected time, +-30 s windows.
                    from engine.time_first import supplement,SupplementStats,PcmCache
                    tf_stats=SupplementStats()
                    extra=supplement(graph_rows,solution,fps,clock_learner,tf_stats,cache=tf_cache)
                    if extra:
                        seed_pairs={(e.pair.a,e.pair.b) for e in solution.used}
                        candidate=solve_folder(graph_rows,[],fps,reference,clocks,budget=None,diagnostics={},retest=retest,
                                               extra_edges=[*seed_evidence,*extra])
                        if seed_pairs <= {(e.pair.a,e.pair.b) for e in candidate.used}:
                            solution=candidate      # nothing the seed proved was lost
                        else:
                            tf_stats.reverted+=1
                    for k,v in vars(tf_stats).items():
                        time_first_report[k]=time_first_report.get(k,0)+v
                    time_first_report['audio_seconds_decoded']=tf_cache.stats.audio_seconds_decoded
                if at_anchor:
                    from export.anchor_timeline import receipt as anchor_receipt_for
                    anchor_receipt=anchor_receipt_for(anchor_row,[r for r in rr if r['kind']=='video'],
                                                      anchor_results,solution,fps,anchor_info)
                    anchor_receipt['section']=j
                if graph_budget is not None:
                    fullspan_carry["pairs"]-=expansion["searched"]
                    fullspan_carry["audioSeconds"]=graph_budget["audioSeconds"]
            receipt=graph_receipt(solution)
            receipt.update(section=j,clocks=clocks,fullspan=expansion)
            candidate_diagnostics.setdefault('graphSections',[]).append(receipt)
            graph_aligned.update(str(ix[k]['path']) for e in solution.used for k in (e.pair.a,e.pair.b))
            recorder_covers=defaultdict(list)
            occupied=defaultdict(list)
            if at_anchor:
                # Other recorders on the anchor's lane must not cut into it.
                occupied[anchor_row['lane']].append((solution.positions[anchor_row['id']],
                                                 solution.positions[anchor_row['id']]+anchor_row['span']))
            recorder_for=[]
            for ref,group in covers_by_anchor.items():
                if ref not in solution.positions:continue
                for c in group:
                    recorder_for.append((ref,c))
            for ref,c in sorted(recorder_for,key=lambda entry:-entry[1]['confidence']):
                r=c['r']; start=solution.positions[ref]+c['ai']; stop=start+c['length']
                lane=r['lane']
                if any(max(start,lo)<min(stop,hi) for lo,hi in occupied[lane]):continue
                occupied[lane].append((start,stop))
                recorder_covers[ref].append(c)
                if r['id'] in cross_recorders:
                    interval=(c['bi'],c['bi']+c['length'])
                    global_used[r['id']].append(interval)
                    recorder_by_chapter[r['id']][j].append(interval)
                    placed_recorder_evidence[r['id']].append(dict(section=j,referenceId=ref,
                        referencePath=str(ix[ref]['path']),relativeStartTicks=str(c['rawTicks']),
                        sourceInFrame=r['ip']+c['bi'],cameraInFrame=ix[ref]['ip']+c['ai'],
                        frames=c['length'],ncc=c['confidence'],windows=c['windows']))
            blocks=render_blocks(graph_rows,solution,recorder_covers)
            verified=len(solution.used)
            recorder_verified=sum(map(len,recorder_covers.values()))
            recorder_verified+=sum('audio' in (ix[u.pair.a]['kind'],ix[u.pair.b]['kind']) for u in solution.used)
            summaries.append(dict(name=sub.findtext('name') if sub is not None else name,items=len(original),
                overlaps=verified+recorder_verified,unique_verified_pairs=verified,
                recorder_overlaps=recorder_verified,order_conflicts=sum(receipt['cameraRejections'].values()),
                waveform_rechecks_failed=waveform_failures,clock_items=len(clocks),
                clock_complete=all(r['id'] in clocks for r in rr if r['kind']=='video')))
            prepared.append((sub,original,blocks))
            timings["graph_layout"]+=time.monotonic()-started
            continue
        clocks=trusted_clocks(rr,clock_matches.values(),TICKS)
        drops={}
        corroborate=picture_witness(local_matches,ix,fps) if folder_policy else None
        project_groups=[]
        if project_solve is not None:
            discovered=cached_project if parallel else project_solve(rr,fps,project_report)
            project_groups=list(aligned_sequences(rr,discovered,f))
        def project_placements(candidate_blocks):
            """Protect long takes already admitted to the main sequence."""
            admitted=set()
            if j==len(sections):
                for ref,entries in project_groups:
                    candidate_blocks,selected=place_in_chronology(candidate_blocks,ref,entries)
                    admitted.update((ref['id'],r['id']) for r,_,_ in selected)
            return admitted
        def normalize(covers):
            return {k:normalize_picture_offsets(group,ix[k],fps,f,span_check,drops,corroborate)
                    for k,group in covers.items()}
        if folder_policy:
            covers_by_anchor=normalize(covers_by_anchor)
        try: blocks,verified,recorder_verified,rejected=linear_blocks(rr,covers_by_anchor,ordered,clocks,fps,rigid=folder_policy,drops=drops)
        except ValueError as exc:raise SafeExportRefusal(str(exc)) from exc
        if folder_policy:
            recovered=[]
            placed=placed_picture_edges(blocks)
            protected=project_placements(blocks)
            bundled=set()
            if span_check:
                audio_edges=defaultdict(list)
                for match in local_matches:
                    if match.get('verifiedItemRanges') and not match.get('bridgeId'):
                        a,b=match['referenceId'],match['itemId']
                        offset=f(ticks(match['relativeStartTicks']))
                        audio_edges[a,b].append(offset)
                        audio_edges[b,a].append(-offset)
                # A coherent rounded edge can still be split by the ordinary
                # block order. Try a contiguous group with the same source-order checks.
                for (ref,item),reason in list(drops.items()):
                    evidence=[w for w in covers_by_anchor.get(ref,()) if w['r']['id']==item]
                    if reason!='noncontiguous_source' or len({w['legacyShift'] for w in evidence})!=2:
                        continue
                    group={k:[w for w in cv if (k,w['r']['id']) in placed or (k,w['r']['id'])==(ref,item)
                              or ix[k]['kind']=='audio' or w['r']['kind']=='audio']
                           for k,cv in covers_by_anchor.items()}
                    try:
                        result=linear_blocks(rr,group,ordered,clocks,fps,rigid=True,bundled=bundled|{ref})
                    except ValueError:
                        continue
                    next_blocks,count,audio_count,removed=result
                    next_placed=placed_picture_edges(next_blocks)
                    if (removed or (ref,item) not in next_placed or
                            any(next_placed.get(k)!=v for k,v in placed.items()) or
                            any(not any(abs(shift-measured)<=1 for measured in audio_edges[edge])
                                for edge,shift in next_placed.items() if edge not in placed and edge!=(ref,item)) or
                            not protected.issubset(project_placements(next_blocks))):
                        continue
                    blocks,verified,recorder_verified=next_blocks,count,audio_count
                    placed=next_placed
                    bundled.add(ref)
                    del drops[ref,item]
                    recovered.append(dict(referenceId=ref,itemId=item,scheme=1,
                                          offsetFrames=placed[ref,item],
                                          corroboration=corroborate(ref,item,placed[ref,item]),
                                          audioWindows=[dict(ai=w['ai'],bi=w['bi'],length=w['length'],confidence=w['confidence'])
                                                        for w in evidence]))

                def trial(covers,match):
                    ref,item=match['referenceId'],match['itemId']
                    if ref==item or ix[ref]['lane']==ix[item]['lane']:
                        return None
                    start=f(ticks(match['relativeStartTicks']))
                    stop=start+ix[item]['span']
                    for w in covers.get(ref,()):
                        peer=w['r']
                        origin=w['ai']-w['bi']
                        if peer['lane']==ix[item]['lane'] and max(start,origin)<min(stop,origin+peer['span']):
                            return None
                    candidate=defaultdict(list,{k:list(cv) for k,cv in covers.items()})
                    before=len(candidate[ref])
                    accept(ix[ref],match,used=defaultdict(list),covers_by_anchor=candidate,record=False)
                    if len(candidate[ref])==before:return None
                    candidate=normalize(candidate)
                    try:
                        next_blocks,_,_,removed=linear_blocks(rr,candidate,ordered,clocks,fps,rigid=True,bundled=bundled)
                    except ValueError:
                        return None
                    return None if removed or not protected.issubset(project_placements(next_blocks)) else (next_blocks,candidate)

                def supplements(placed):
                    if job_audio is None or not placed or not clocks:
                        return []
                    known={k for edge in placed for k in edge}
                    base=ex.get('anchorId')
                    def include(a,b):
                        return ((a in known)!=(b in known) and base not in (a,b)
                                and tuple(sorted((a,b))) not in compared)
                    return (m if m['itemId'] not in known else reverse_picture_match(m)
                            for m in nearby_camera_pairs(rr,fps,ex,decode_fn=job_audio,
                                                         calibrated=clocks,include=include))

                surviving={k:[w for w in group if w['r']['kind']!='video' or ix[k]['kind']!='video'
                               or (k,w['r']['id']) in placed] for k,group in covers_by_anchor.items()}
                direct=[m for m in local_matches if ix[m['referenceId']]['kind']==ix[m['itemId']]['kind']=='video']
                blocks,_,alternate=recover_picture_edges(blocks,surviving,direct,supplements,f,trial,drops,corroborate)
                recovered.extend(alternate)
                verified+=len(alternate)
            candidate_diagnostics.setdefault('placementSections',[]).append(dict(
                section=j,clocks=clocks,recovered=recovered,
                dropped=[dict(referenceId=a,itemId=b,reason=reason) for (a,b),reason in sorted(drops.items())],
                pictureEdges=[dict(referenceId=a,itemId=b,offsetFrames=shift,corroboration=corroborate(a,b,shift))
                              for (a,b),shift in sorted(placed_picture_edges(blocks).items())]))
        timings["review_and_legacy_layout"]+=time.monotonic()-started

        legacy_blocks=blocks
        if project_solve is not None:
            started=time.monotonic()
            for ref, entries in project_groups:
                selected=[]
                # Earlier sections keep their duration so downstream approved
                # placements retain their absolute sequence frame numbers.
                if j==len(sections):
                    blocks,selected=place_in_chronology(blocks,ref,entries)
                for row,offset,match in selected:
                    project_report["accepted"].append(dict(referenceId=ref["id"],itemId=row["id"],
                        offsetFrames=offset,relativeStartTicks=match["relativeStartTicks"]))
                verified+=len(selected)
                if len(selected)<len(entries):
                    project_sequences.append((ref,entries))
            timings["project_layout"]+=time.monotonic()-started
        accepted_pairs=set()
        for length,parts in legacy_blocks:
            if len(parts)>1:
                accepted_pairs.update((parts[0][0]['id'],part[0]['id']) for part in parts[1:])
            for row,src,_ in parts:
                if row['id'] in cross_recorders:
                    global_used[row['id']].append((src,src+length))
                    recorder_by_chapter[row['id']][j].append((src,src+length))
        if project_solve is not None:
            accepted_pairs.update((m["referenceId"],m["itemId"]) for m in project_report["accepted"]
                                  if m["referenceId"] in ix)
        summaries.append({'name':sub.findtext('name') if sub is not None else name,'items':len(original),'overlaps':verified,'unique_verified_pairs':len(accepted_pairs),'recorder_overlaps':recorder_verified,'order_conflicts':rejected,'waveform_rechecks_failed':waveform_failures,'clock_items':len(clocks),'clock_complete':all(r['id'] in clocks for r in rr if r['kind']=='video')})
        prepared.append((sub,original,blocks))
    if progress and not parallel and onepass is None: progress('audio',2,4,len(sections),len(sections),'')
    started=time.monotonic()
    cursor=0; original_only_recorder_frames=0; unplaced_recorders=[]; on_main={}
    for index,(sub,original,blocks) in enumerate(prepared):
        if progress: progress('layout',3,4,index,len(prepared),sub.findtext('name') if sub is not None else name)
        base=cursor
        # A continuous recorder with confirmed portions on both sides of a
        # cut does not have a reliable chapter for its unmatched source time.
        # Keep those portions in the untouched input, not as black/padding.
        # If none of its proposals pass, keep the original fallback unchanged.
        extra=[]
        for row in original:
            if row['id'] in cross_recorders:
                occupied=global_used[row['id']]
                if occupied:
                    original_only_recorder_frames+=row['span']-sum(hi-lo for lo,hi in occupied)
                elif folder_policy:
                    unplaced_recorders.append(str(row['path']))
                    original_only_recorder_frames+=row['span']
                else:
                    extra.append((row['span'],[(row,0,any(r['kind']=='video' for r in original))]))
        # Do not turn a muted, unsynced remainder of a continuous recorder
        # into black time. The original timeline still has the whole WAV.
        matched_audio={row['id'] for _,parts in blocks if len(parts)>1
                       for row,_,_ in parts if row['kind']=='audio'}
        # Coalesce continuous material when boundaries were introduced solely for another lane.
        rendered=defaultdict(list)
        for length,parts in [*blocks,*extra]:
            if len(parts)==1 and parts[0][2] and parts[0][0]['id'] in matched_audio:
                original_only_recorder_frames+=length
                continue
            for row,src,mute in parts:
                key=row['id'],mute and not folder_policy
                cliplist=rendered[key]
                if cliplist and cliplist[-1][1]==cursor and cliplist[-1][3]+cliplist[-1][1]-cliplist[-1][0]==src:
                    cliplist[-1][1]+=length
                else:cliplist.append([cursor,cursor+length,row,src,mute])
            cursor+=length
        for clips in rendered.values():
            for a,b,r,src,mute in clips:
                spot=on_main.setdefault(r['id'],[a,b]);spot[0]=min(spot[0],a);spot[1]=max(spot[1],b)
                write(seq,r,a,src,b-a,mute=mute)
                if sub is not None:write(sub,r,a-base,src,b-a,mute=mute)
    def union(ranges):
        merged=[]
        for a,b in sorted(ranges):
            if merged and a<=merged[-1][1]:merged[-1][1]=max(b,merged[-1][1])
            else:merged.append([a,b])
        return merged

    receipt=[]
    if folder_policy:
        for rid,row in cross_recorders.items():
            heard=onepass is not None and str(row['path']) not in onepass.report['failed'] and any(r['id']==rid for r in nodes)
            stats=recorder_diagnostics.get(rid,dict(status='searched_no_evidence' if heard else 'not_searched_by_locator',
                                                      searched_windows=0,total_windows=0))
            ranges=union(global_used[rid])
            seconds=lambda frame:round(float(frame/fps),6)
            verified_frames=sum(b-a for a,b in ranges)
            source_ranges=lambda spans:[[seconds(row['ip']+a),seconds(row['ip']+b)] for a,b in spans]
            receipt.append(dict(stats,path=str(row['path']),source_channels=row['info']['audio']['channels'],
                                placement='placed' if ranges else 'not_placed',
                                placed_seconds=seconds(verified_frames),
                                unplaced_seconds=seconds(row['span']-verified_frames),
                                placed_source_ranges_seconds=source_ranges(ranges),
                                evidence=placed_recorder_evidence[rid],
                                chapters=[dict(index=j,name=summaries[j-1]['name'],
                                               source_ranges_seconds=source_ranges(union(spans)))
                                          for j,spans in sorted(recorder_by_chapter[rid].items())]))
    for r in unplaced_nodes:
        unplaced_recorders.append(str(r['path']));original_only_recorder_frames+=r['span']
    for j,r in placed_nodes:
        seconds=lambda frame:round(float(frame/fps),6)
        graph_aligned.add(str(r['path']))
        receipt.append(dict(path=str(r['path']),source_channels=r['info']['audio']['channels'],placement='placed',
                            placed_seconds=seconds(r['span']),unplaced_seconds=0.,
                            placed_source_ranges_seconds=[[seconds(r['ip']),seconds(r['ip']+r['span'])]],
                            evidence=[],chapters=[dict(index=j,name=summaries[j-1]['name'])],status='whole'))
    for ref, entries in project_sequences:
        # Keep the additional sequence outside the chapter readback count.
        # The main chronology still carries all original source ranges.
        title=f"TimeSync-全长波形 {sanitize(ref['name'])[:64]} {suffix}".strip()
        sync=xml.make_sequence(title)
        origin=-min(0,*(offset for _,offset,_ in entries))
        write(sync,ref,origin,0,ref["span"])
        evidence=[]
        for r,offset,m in entries:
            write(sync,r,origin+offset,0,r["span"],mute=True)
            evidence.append(dict(itemId=r["id"],offsetFrames=offset,
                                 relativeStartTicks=m["relativeStartTicks"]))
        project_report["sequences"].append(dict(name=title,referenceId=ref["id"],matches=evidence))
    if progress: progress("layout",3,4,len(prepared),len(prepared),"")
    if progress: progress("xml",4,4,0,1,Path(out).name)
    xml.finish(out)
    if progress: progress("xml",4,4,1,1,Path(out).name)
    timings["xml"]+=time.monotonic()-started
    if folder_policy:
        candidate_diagnostics["folderTimingsSeconds"]={k:round(v,4) for k,v in timings.items()}
        candidate_diagnostics["projectWaveform"]=project_report
    if job_audio is not None:
        if not parallel: candidate_diagnostics['job_decode_cache']={'hits':job_audio.hits,'misses':job_audio.misses,'bytes':job_audio.size}
        job_audio.close()
    if anchor_receipt is not None:
        graph_aligned.add(str(anchor_row['path']))
        seconds_of=lambda frames:round(float(frames/fps),6)
        receipt.append(dict(path=str(anchor_row['path']),source_channels=anchor_row['info']['audio']['channels'],
                            placement='placed',placed_seconds=seconds_of(anchor_row['span']),unplaced_seconds=0.,
                            placed_source_ranges_seconds=[[seconds_of(anchor_row['ip']),seconds_of(anchor_row['ip']+anchor_row['span'])]],
                            evidence=[],chapters=[],status='anchor'))
        candidate_diagnostics['anchorRecorder']=anchor_receipt
    return {**({'graph_aligned_paths':sorted(graph_aligned)} if graph_policy else {}),
            'ranked':len(rows),'not_carried':not_carried,'name':name,'chapters':summaries if boundaries else [],
            'overlaps':sum(s['overlaps'] for s in summaries),'unique_verified_pairs':sum(z['unique_verified_pairs'] for z in summaries),'used_sequence_rule':fallback,
            'camera_tracks':len(camera_lanes),'recorder_groups':len(sound_lanes),
            'recorder_frames_original_only':original_only_recorder_frames,
            'unplaced_recorders':unplaced_recorders,
            'unplaced_recorder_reasons':{path:'没有找到和机位相同的声音' for path in unplaced_recorders},
            'candidate_diagnostics':candidate_diagnostics,
            'waveform_unknown':waveform_unknown,
            'recorder_coverage':receipt,
            'recorder_overlaps':sum(z['recorder_overlaps'] for z in summaries),
            'order_conflicts':sum(z['order_conflicts'] for z in summaries),
            'waveform_rechecks_failed':sum(z['waveform_rechecks_failed'] for z in summaries),
            'clock_items':sum(z['clock_items'] for z in summaries),'clock_complete':all(z['clock_complete'] for z in summaries),
            'anchor':anchor_receipt,'time_first':time_first_report,
            'alone_paths':sorted({str(r['path']) for r in rows if onepass and r['id'] in onepass.alone}-set(graph_aligned)) if graph_policy else [],
            'different_sound_paths':sorted({str(r['path']) for r in rows if onepass and r['id'] in onepass.different_sound and r['id'] in clock_arranged}-set(graph_aligned)),
            'onepass':onepass.report if onepass else None,
            'sections':day_sections(on_main,rows,onepass.clocks if onepass else {},fps),
            'dense_retest':(__import__('engine.dense_retest',fromlist=['receipt']).receipt(retest[1]) if retest else None),
            'notice':'固定机位轨；声音确认的片段已对齐，时钟确认后按时间放好。'}

def main(argv=None, *, default_mode='chapters'):
    p=argparse.ArgumentParser();p.add_argument('plan',type=Path);p.add_argument('output',type=Path)
    p.add_argument('--mode',choices=['chapters','sync','chronology'],default=default_mode);p.add_argument('--report',type=Path)
    p.add_argument('--output-here',action='store_true')
    p.add_argument('--progress',type=Path,help='new JSONL file for structured progress events')
    p.add_argument('--cancel',type=Path,help='file whose appearance stops the job (no output is left behind)')
    z=p.parse_args(argv)
    if z.output.suffix.lower()!='.xml':p.error('输出应为新 XML 文件')
    action={'chapters':chapter_export,'sync':sync_export,'chronology':section_export}[z.mode]
    if z.report and (z.report.suffix.lower()!='.json' or z.report.exists() or z.report.resolve()==z.plan.resolve()):p.error('报告应为新的 JSON 文件')
    args={'output_here':True} if z.output_here else {}
    from export.job_progress import JobCancelled, Progress
    workspace = (tempfile.TemporaryDirectory(prefix=".timesync-sync-", dir=z.output.parent)
                 if z.progress else nullcontext())
    with workspace as tmp:
        reporter = Progress(z.progress, z.cancel, temporary=tmp) if z.progress else None
        if reporter and z.mode in ("sync", "chronology"):
            args["progress"] = reporter.update
        staged = Path(tmp) / z.output.name if reporter else None
        try:
            try:
                if reporter:
                    reporter.stop_if_cancelled()
                report = action(json.loads(z.plan.read_text(encoding="utf-8")), staged or z.output, **args)
            except SafeExportRefusal as exc:
                if not z.report:
                    raise
                report = {"error": str(exc)}
                report["diagnostic"] = exception_fields(exc)
            payload = json.dumps(report, ensure_ascii=False)
            with reporter.publish() if reporter else nullcontext():
                linked = staged is not None and "error" not in report
                if linked:
                    os.link(staged, z.output)
                try:
                    if z.report:
                        with z.report.open("x", encoding="utf-8") as file:
                            file.write(payload + '\n')
                    else:
                        print(payload)
                except OSError:
                    if linked:
                        z.output.unlink(missing_ok=True)
                    raise
        except JobCancelled:
            raise SystemExit(1) from None
        finally:
            if reporter:
                reporter.close()

if __name__=='__main__':main()
