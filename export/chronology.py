"""Conservative order-only camera clock calibration; not an alignment claim."""
from collections import defaultdict
from datetime import datetime
from pathlib import Path
import re
from statistics import median
from xml.etree import ElementTree as E

def zoned(value):
    try:
        d=datetime.fromisoformat((value or '').replace('Z','+00:00'))
        return d.timestamp() if d.tzinfo is not None else None
    except (ValueError,TypeError,AttributeError,OverflowError):
        return None

def capture_time(path, info):
    # Prefer Sony's explicit zoned CreationDate; never use filesystem mtime.
    side=path.with_name(path.stem+'M01.XML')
    try:
        if side.is_file() and side.stat().st_size<262144:
            tag=E.parse(side).getroot().find('.//{*}CreationDate')
            t=zoned(tag.get('value')) if tag is not None else None
            if t is not None:return t
    except (OSError,E.ParseError):pass
    return zoned(info.get('creation_time'))

def camera_zone_offset(path, info):
    """UTC offset (s) a camera wrote with its time stamp, else None."""
    from engine.bwf import zone_offset_seconds
    side=path.with_name(path.stem+'M01.XML')
    try:
        if side.is_file() and side.stat().st_size<262144:
            tag=E.parse(side).getroot().find('.//{*}CreationDate')
            if tag is not None and zone_offset_seconds(tag.get('value')) is not None:
                return zone_offset_seconds(tag.get('value'))
    except (OSError,E.ParseError):pass
    return zone_offset_seconds(info.get('creation_time'))

def local_utc_offset(rows):
    """Local-clock offset for recorder wall-clock times: the most common zone the
    cameras themselves wrote, else the system zone at the first capture."""
    from collections import Counter
    from engine.bwf import system_offset_seconds
    seen=Counter(o for r in rows if r['kind']=='video' and (o:=camera_zone_offset(r['path'],r['info'])) is not None)
    if seen:return seen.most_common(1)[0][0]
    first=next((r['capture'] for r in rows if r.get('capture') is not None),None)
    return system_offset_seconds(first if first is not None else 0)

def recorder_capture(row, rows):
    """Epoch start of a recorder: zoned metadata if present, else the BWF bext
    wall-clock (local time) converted with the cameras' zone."""
    value=capture_time(row['path'],row['info'])
    if value is not None:return value
    bwf=row['info'].get('bwf')
    if not bwf:return None
    from engine.bwf import recorder_epoch
    return recorder_epoch(bwf,local_utc_offset(rows))

def natural(s):
    return tuple((0,int(k)) if k.isdigit() else (1,k.casefold()) for k in re.split(r'(\d+)',s))

def organize(rows,execution,tick_rate):
    # Each row represents one distinct picture occurrence; group by original folder.
    per=defaultdict(list)
    for r in rows:per[r['camera']].append(r)
    edges={}; epoch={}; groups=defaultdict(list)
    for c, rg in per.items():
        prev=None; gen=0
        for r in sorted(rg,key=lambda v:(natural(v['name']),v['start'],v['id'])):
            t=r['capture']
            if t is not None and prev is not None and t<prev-300:gen+=1
            if t is not None:prev=t
            k=(c,gen);epoch[r['id']]=k;groups[k].append(r)
    idx={r['id']:r for r in rows}
    origin=idx.get(execution.get('anchorId'))
    if origin and origin['capture'] is not None:
        ref=epoch[origin['id']]; seen=defaultdict(dict)
        for m in execution.get('matches',[]):
            r=idx.get(m.get('itemId'))
            if not r or r['capture'] is None or m.get('referenceId')!=origin['id'] or m.get('bridgeId'):continue
            if m.get('validWindows',0)<3 or m.get('score',0)<.33:continue
            delta=m.get('sourceDeltaTicks')
            if not re.fullmatch(r'-?\d{1,18}',str(delta)):continue
            k=epoch[r['id']]
            if k!=ref:seen[k][str(r['path'])]=origin['capture']+int(delta)/tick_rate-r['capture']
        edges[ref]=0.
        for k,v in seen.items():
            vals=list(v.values())
            if len(vals)>=2 and max(vals)-min(vals)<=1.5:edges[k]=median(vals)
    elif len(groups)==1:
        edges[next(iter(groups))]=0.
    q=[];unknown=[]
    for k,g in groups.items():
        previous=None
        for r in g:
            if r['capture'] is None or k not in edges:
                unknown.append(r);continue
            when=r['capture']+edges[k]+r['trim_seconds']
            # No reversing the native order for near-ties or whole-second metadata.
            when=max(previous,when) if previous is not None else when
            previous=when;q.append((when,k,len(q),r))
    q.sort(key=lambda z:(z[0],z[1],z[2]))
    return [r for *_,r in q],unknown,edges

def source_key(r):
    return (natural(r['name']),r['start'],r['id'])

def segment_rows(rows, boundaries, first_title='开场准备'):
    byid={r['id']:r for r in rows}
    phases=[(first_title, [])]
    previous={}
    for b in boundaries:
        ids=b.get('starts') or []
        if not isinstance(ids,list) or not ids or any(i not in byid or byid[i]['kind']!='video' for i in ids):
            raise ValueError('分段锚点必须是当前序列中的有效画面')
        anchors=[byid[i] for i in ids]
        cams={r['camera']:r for r in anchors}
        if len(cams)!=len(anchors):raise ValueError('一个分界每个机位只选一个素材')
        cut=anchors[0]['start']
        if phases[-1][1] and cut<=phases[-1][1][0]:raise ValueError('请按顺序添加分段锚点')
        for c,r in cams.items():
            k=source_key(r)
            if c in previous and k<=previous[c]:raise ValueError('同一机位的锚点顺序冲突')
            previous[c]=k
        phases.append((str(b.get('title','')).strip() or '分段',(cut,cams)))
    target=[(n,[]) for n,_ in phases]
    used_source_time=0
    for r in rows:
        latest=False;out=0
        for j,(_,boundary) in enumerate(phases[1:],1):
            cut,cams=boundary
            anchor=cams.get(r['camera']) if r['kind']=='video' else None
            if anchor is not None:
                after=source_key(r)>=source_key(anchor)
            else:
                after=r['start']>=cut
                latest=True
            if after:out=j
        used_source_time+=latest and len(phases)>1
        target[out][1].append(r)
    return [(n,rr) for n,rr in target if rr],used_source_time

def merge_order(rows,execution,tick_rate):
    """Preserve order within each camera; no catch-all sequence or tail bin."""
    by_clock,_,_=organize(rows,execution,tick_rate)
    estimated={r['id']:i for i,r in enumerate(by_clock)}
    lanes=defaultdict(list)
    for r in rows:lanes[r['camera']].append(r)
    for q in lanes.values():q.sort(key=source_key,reverse=True)
    # If all sources have comparable clocks, use the merged clock rank;
    # otherwise use the already supplied sequence positions between camera queues.
    use_clock=len(by_clock)==len(rows)
    key=lambda r:estimated[r['id']] if use_clock else (r['start'],r['camera'],source_key(r))
    out=[]
    while lanes:
        c=min(lanes,key=lambda c:key(lanes[c][-1]))
        out.append(lanes[c].pop())
        if not lanes[c]:del lanes[c]
    return out


def unoccupied_overlaps(ai,bi,length,item_used,ref_used,min_length):
    """Subtract both sides' occupied intervals without changing their mapped offset."""
    blocked=sorted([(x-bi,y-bi) for x,y in item_used]+[(x-ai,y-ai) for x,y in ref_used])
    cur=0; out=[]
    for a,b in blocked:
        if b<=cur:continue
        if a>=length:break
        if a-cur>=min_length:out.append((ai+cur,bi+cur,a-cur))
        cur=max(cur,b)
        if cur>=length:break
    if length-cur>=min_length:out.append((ai+cur,bi+cur,length-cur))
    return out


def verified_subspans(ai,bi,length,min_frames,check,depth=2):
    """Recheck bounded subintervals at the same offset; never fill a rejected gap."""
    if check(ai,bi,length):return [(ai,bi,length)]
    if depth<=0 or length<2*min_frames:return []
    left=length//2
    return (verified_subspans(ai,bi,left,min_frames,check,depth-1)
            +verified_subspans(ai+left,bi+left,length-left,min_frames,check,depth-1))


def linear_blocks(rows, by_anchor, order, clocks, fps, rigid=False, drops=None, bundled=()):
    """Preserve every picture occurrence order while retaining compatible exact overlaps."""
    from heapq import heappop, heappush
    from bisect import bisect_left
    ix={r['id']:r for r in rows}
    active=[(k,c) for k,covers in by_anchor.items() for c in covers]
    has_picture=any(r['kind']=='video' for r in rows)
    removed_for_order=0
    if rigid:
        # One source clip has one timeline origin. Multiple audio windows may
        # corroborate that origin, but cannot independently move source slices.
        grouped=defaultdict(list)
        other=[]
        for k,c in active:
            if ix[k]['kind']=='video' and c['r']['kind']=='video':
                grouped[(k,c['r']['id'])].append(c)
            else:other.append((k,c))
        active=other
        for (k,rid),matches in grouped.items():
            shifts={c['ai']-c['bi'] for c in matches}
            if len(shifts)!=1:
                if drops is not None:drops[(k,rid)]='conflicting_window_offsets'
                removed_for_order+=len(matches)
                continue
            shift=shifts.pop(); ref=ix[k]; r=ix[rid]
            bi=max(0,-shift); ai=bi+shift
            length=min(ref['span']-ai,r['span']-bi)
            if length<=0:
                removed_for_order+=len(matches)
                continue
            c=dict(max(matches,key=lambda x:x.get('confidence',0)))
            c.update(ai=ai,bi=bi,length=length)
            active.append((k,c))
    rank={r['id']:i for i,r in enumerate(order)}
    linked=sorted((rank[k],v) for k,v in clocks.items())
    anchors=[r for r,_ in linked]
    # Put camera clips in the measured common clock where there is evidence.
    # Uncalibrated clips retain source order; input order supplies only an
    # approximate between-anchor placement, never a synchronization decision.
    def block_key(row,start):
        i=rank[row['id']]
        if not linked:return (0,i,start,0)
        if row['kind']=='audio':return (1,i,start,0)
        if row['id'] in clocks:return (0,clocks[row['id']]+start/float(fps),i,start)
        pos=bisect_left(anchors,i)
        prev=linked[pos-1] if pos else None
        nxt=linked[pos] if pos<len(linked) else None
        if prev and nxt:
            q=prev[1]+(nxt[1]-prev[1])*(i-prev[0])/(nxt[0]-prev[0]) if prev[1]<=nxt[1] else prev[1]+.001*(i-prev[0])
        elif prev:q=prev[1]+.001*(i-prev[0])
        else:q=nxt[1]-.001*(nxt[0]-i)
        return (0,q,i,start)
    while True:
        covers=defaultdict(list);moved=defaultdict(list)
        for j,(k,c) in enumerate(active):
            covers[k].append((j,c))
            moved[c['r']['id']].append((c['bi'],c['bi']+c['length']))
        units=[]
        for r in rows:
            rid=r['id']
            parent=covers[rid];cut=moved[rid]
            edges=sorted({0,r['span'],*(v for a in cut for v in a),
                          *(v for _,c in parent for v in (c['ai'],c['ai']+c['length']))})
            for a,b in zip(edges,edges[1:]):
                if any(lo<=a<b<=hi for lo,hi in cut):continue
                overlays=[(j,c['r'],c['bi']+a-c['ai']) for j,c in parent if c['ai']<=a<b<=c['ai']+c['length']]
                base_mute=(r['kind']=='audio' and has_picture and (bool(cut) or not overlays)) or any(v['kind']=='audio' for _,v,_ in overlays)
                payload=[(r,a,base_mute)]+[(v,ip,v['kind']!='audio') for _,v,ip in overlays]
                key=block_key(r,a)
                units.append((key,b-a,payload,[j for j,_,_ in overlays]))
        groups={k:{k:0} for k in bundled if covers[k]}
        for k in groups:
            groups[k].update((c['r']['id'],c['ai']-c['bi']) for _,c in covers[k])
        owner={rid:k for k,offsets in groups.items() for rid in offsets}
        runs=defaultdict(list)
        standalone=[]
        for unit in units:
            _,_,payload,_=unit
            row,src,_=payload[0]
            k=owner.get(row['id'])
            if k is None:
                standalone.append([unit])
            else:
                runs[k].append((groups[k][row['id']]+src,unit))
        for run in runs.values():
            run.sort(key=lambda x:x[0])
            boundaries=sorted({v for a,u in run for v in (a,a+u[1])})
            joined=[]
            for a,b in zip(boundaries,boundaries[1:]):
                pieces=[(at,u) for at,u in run if at<=a<at+u[1]]
                payload=[(r,ip+a-at,mute) for at,u in pieces for r,ip,mute in u[2]]
                if not payload or len({r['lane'] for r,_,_ in payload})!=len(payload):
                    raise ValueError('无法连续保留同步组的原画面。')
                # Keep the actual reference as block owner wherever it is present.
                payload.sort(key=lambda part:part[0]['id'] in owner and owner[part[0]['id']]!=part[0]['id'])
                joined.append((run[0][1][0],b-a,payload,[j for _,u in pieces for j in u[3]]))
            standalone.append(joined)
        lanes=defaultdict(list)
        for node,run in enumerate(standalone):
            for _,_,payload,_ in run:
                for rr,ip,_ in payload:
                    if rr['kind']=='video':
                        lanes[rr['lane']].append(((source_key(rr),ip),node))
        # Keep the former node shape for ordering. The first/last payloads
        # supply continuity preferences across compound node boundaries.
        units=[(run[0][0],run[-1][1],run[-1][2],
                [j for unit in run for j in unit[3]]) for run in standalone]
        links=defaultdict(set); indegree=[0]*len(units)
        for group in lanes.values():
            ids=[n for _,n in sorted(group)]
            for a,b in zip(ids,ids[1:]):
                if a!=b and b not in links[a]:
                    links[a].add(b);indegree[b]+=1
        todo=[]
        for i,v in enumerate(indegree):
            if not v:heappush(todo,(units[i][0],i))
        ordered=[];done=set();preferred=None
        while todo:
            if preferred is not None:
                i=preferred;preferred=None
            else:
                _,i=heappop(todo)
                if i in done:continue
            done.add(i);ordered.append(i)
            ready=[]
            for j in links[i]:
                indegree[j]-=1
                if indegree[j]==0:
                    heappush(todo,(units[j][0],j))
                    if any(x['id']==y['id'] and off+units[i][1]==off2
                           for x,off,_ in units[i][2] for y,off2,_ in standalone[j][0][2]):ready.append(j)
            if ready:preferred=min(ready,key=lambda j:(units[j][0],j))
        if len(ordered)==len(units) and rigid:
            offsets=defaultdict(set); position=0
            for unit in ordered:
                for _,length,parts,_ in standalone[unit]:
                    for row,src,_ in parts:
                        if row['kind']=='video':offsets[row['id']].add(position-src)
                    position+=length
            broken={rid for rid,values in offsets.items() if len(values)>1}
            if broken:
                implicated=[j for j,(k,c) in enumerate(active)
                            if k in broken or c['r']['id'] in broken]
                if not implicated:raise ValueError('无法连续保留原画面。')
                j=min(implicated,key=lambda i:(active[i][1].get('confidence',0),active[i][1]['length'],i))
                k,c=active.pop(j);removed_for_order+=1
                if drops is not None:drops[(k,c['r']['id'])]='noncontiguous_source'
                continue
        if len(ordered)==len(units):
            count=len(active)
            audio=sum(c['external'] for _,c in active)
            return [(length,parts) for i in ordered for _,length,parts,_ in standalone[i]],count,audio,removed_for_order
        # Ignore merely downstream blocks: remove a competing overlap only
        # from nodes that participate in an actual precedence cycle.
        live={i for i,v in enumerate(indegree) if v}
        seen=set();cycle=[]
        for first in sorted(live):
            if first in seen:continue
            stack=[(first,iter(sorted(links[first]&live)))]
            path={first:0}
            while stack and not cycle:
                node,it=stack[-1]
                edge=next(it,None)
                if edge is None:
                    stack.pop();path.pop(node);seen.add(node)
                elif edge in path:
                    cycle=[j for j,_ in stack[path[edge]:]]
                elif edge not in seen:
                    path[edge]=len(stack);stack.append((edge,iter(sorted(links[edge]&live))))
            if cycle:break
        conflict={j for i in cycle for j in units[i][3]}
        if not conflict:raise ValueError('无法在保留原顺序的情况下生成同步序列。')
        j=min(conflict,key=lambda i:(active[i][1].get('confidence',0),active[i][1]['length'],i))
        k,c=active.pop(j);removed_for_order+=1
        if drops is not None:drops[(k,c['r']['id'])]='source_order_cycle'


def trusted_clocks(rows,matches,tick_rate):
    """Compare camera clock epochs only where independent direct waveform matches agree."""
    groups=defaultdict(list); epochs={}
    for r in rows:
        if r['kind']=='video':groups[r['camera']].append(r)
    for cam,rr in groups.items():
        previous=None;previous_name=None;n=0
        for r in sorted(rr,key=source_key):
            t=r['capture']
            num=re.fullmatch(r'(.*?)([0-9]+)',Path(r['name']).stem)
            numbered=(num[1].casefold(),int(num[2])) if num else None
            # A large file-number discontinuity can be a new camera card/body
            # in the same folder. It never proves alignment by itself.
            discontinuity=bool(numbered and previous_name and numbered[0]==previous_name[0] and numbered[1]-previous_name[1]>1000)
            if discontinuity or (t is not None and previous is not None and t<previous-300):n+=1
            if t is not None:previous=t
            previous_name=numbered
            epochs[r['id']]=(cam,n)
    ix={r['id']:r for r in rows if r['id'] in epochs and r['capture'] is not None}
    votes=defaultdict(dict); counts=defaultdict(int)
    for r in ix.values():counts[epochs[r['id']]]+=1
    for m in matches:
        a,b=ix.get(m.get('referenceId')),ix.get(m.get('itemId'))
        if not a or not b or m.get('bridgeId') or m.get('validWindows',0)<3 or m.get('score',0)<.33:continue
        try: delta=int(m['relativeStartTicks'])/tick_rate
        except (ValueError,TypeError,KeyError):continue
        ka,kb=epochs[a['id']],epochs[b['id']]
        if ka==kb or a['path']==b['path']:continue
        d=a['capture']+a['trim_seconds']+delta-b['capture']-b['trim_seconds']
        x,y=sorted((ka,kb))
        votes[x,y][tuple(sorted((str(a['path']),str(b['path']))))]=d if x==ka else -d
    edges=defaultdict(list)
    for (a,b),by_source in votes.items():
        vals=sorted(by_source.values())
        if len(vals)<2:continue
        start=0;clusters=[]
        for end,val in enumerate(vals):
            while val-vals[start]>1.5:start+=1
            clusters.append(vals[start:end+1])
        good=max(clusters,key=len)
        if len(good)<2 or len(good)*3<len(vals)*2:continue
        adjust=median(good)
        edges[a].append((b,adjust));edges[b].append((a,-adjust))
    if not counts:return {}
    seed=max(counts,key=lambda k:(len(edges[k]),counts[k],k))
    deltas={seed:0.};queue=[seed]
    for k in queue:
        for k2,d in edges[k]:
            if k2 in deltas:
                if abs(deltas[k]+d-deltas[k2])>1.5:return {}
            else:deltas[k2]=deltas[k]+d;queue.append(k2)
    return {r['id']:r['capture']+r['trim_seconds']+deltas[epochs[r['id']]]
            for r in ix.values() if epochs[r['id']] in deltas}
