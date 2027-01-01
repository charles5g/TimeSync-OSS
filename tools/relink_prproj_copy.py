"""Repair Premiere A/V link groups in a NEW project copy, never an open source."""
import argparse,gzip,os,tempfile
from collections import Counter,defaultdict
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from lxml import etree as E

LINK_CLASS='149d4ea5-a7d4-4b34-9bb7-16d783904bf2'
def read(p):
    with gzip.open(p,'rb') as f: return E.parse(f,E.XMLParser(huge_tree=True,resolve_entities=False,no_network=True)).getroot()

def indices(root):
    return ({a.get('ObjectID'):a for a in root if a.get('ObjectID')},
            {a.get('ObjectUID'):a for a in root if a.get('ObjectUID')})

def identity(source):
    if source is None: return None
    for k,node in [('media',source.find('MediaSource/Media')),('nest',source.find('.//Sequence'))]:
        if node is not None and node.get('ObjectURef'): return k,node.get('ObjectURef')

def native_links(s, ids):
    groups={}
    for l in s.findall('PersistentGroupContainer/LinkContainer/Links/Link'):
        root=ids[l.get('ObjectRef')]
        keys=frozenset(q.get('ObjectRef') for q in root.findall('TrackItemGroup/TrackItems/TrackItem'))
        for k in keys: groups.setdefault(k,set()).add(keys)
    return groups

def all_candidates(s, ids, uids):
    groups=defaultdict(lambda:defaultdict(list))
    for g in s.findall('TrackGroups/TrackGroup/Second'):
        tg=ids[g.get('ObjectRef')]
        kind={'VideoTrackGroup':'V','AudioTrackGroup':'A'}.get(tg.tag)
        if not kind: continue
        for tr in tg.findall('TrackGroup/Tracks/Track'):
            tn=uids[tr.get('ObjectURef')]
            for el in tn.findall('ClipTrack/ClipItems/TrackItems/TrackItem'):
                node=ids[el.get('ObjectRef')]
                it=node.find('ClipTrackItem')
                if it is None:continue
                sub=ids[it.find('SubClip').get('ObjectRef')]
                c=ids[sub.find('Clip').get('ObjectRef')].find('Clip')
                src=c.find('Source')
                key=identity(ids.get(src.get('ObjectRef'))) if src is not None else None
                if key is None: continue
                v=[int(it.findtext('TrackItem/'+k,'0')) for k in ('Start','End')]
                trim=[int(c.findtext(k,'0')) for k in ('InPoint','OutPoint')]
                groups[(key,*v,*trim)][kind].append(node)
    return groups

def fingerprint(root):
    # Only link containers, LinkRefCount, and link records may differ.
    for el in list(root):
        if el.tag=='Link':root.remove(el)
    for el in list(root.iter()):
        if el.tag in ('LinkContainer','LinkRefCount'):el.getparent().remove(el)
    return sha256(E.tostring(root,method='c14n')).hexdigest()

def relink(source,out):
    if source.resolve()==out.resolve() or out.exists():raise FileExistsError('Must write a new .prproj copy')
    before=sha256(source.read_bytes()).hexdigest()
    r=read(source); start=fingerprint(deepcopy(r));ids,uids=indices(r);no=max(map(int,ids))+1
    totals=Counter(); want={}; reports={}
    for s in r.findall('Sequence'):
        items=all_candidates(s,ids,uids);linked=native_links(s,ids);counts=Counter()
        for by in items.values():
            if not by['A'] or not by['V']:continue  # No cross-source/recorder linking.
            if len(by['A'])!=1 or len(by['V'])!=1:counts['ambiguous']+=1;continue
            pair=by['V']+by['A'];keys=frozenset(x.get('ObjectID') for x in pair)
            live=[linked.get(p.get('ObjectID'),set()) for p in pair]
            if all(keys in l for l in live):counts['already']+=1;continue
            if any(live) or any(int(p.findtext('ClipTrackItem/LinkRefCount','0')) for p in pair):
                counts['existing_other_link']+=1;continue
            lc=s.find('PersistentGroupContainer/LinkContainer')
            if lc is None:raise ValueError('Unsupported Premiere link container')
            li=lc.find('Links')
            if li is None:li=E.SubElement(lc,'Links',Version='1')
            oid=str(no);no+=1
            E.SubElement(li,'Link',Index=str(len(li)),ObjectRef=oid)
            obj=E.SubElement(r,'Link',ObjectID=oid,ClassID=LINK_CLASS,Version='1')
            group=E.SubElement(E.SubElement(obj,'TrackItemGroup',Version='1'),'TrackItems',Version='1')
            for idx,p in enumerate(pair):
                E.SubElement(group,'TrackItem',Index=str(idx),ObjectRef=p.get('ObjectID'))
                it=p.find('ClipTrackItem');v=it.find('LinkRefCount')
                if v is None:v=E.SubElement(it,'LinkRefCount')
                v.text='1'
            want.setdefault(s.get('ObjectUID'),set()).add(keys)
            counts['relinked']+=1
        reports[s.findtext('Name')]=dict(counts);totals.update(counts)
    assert start==fingerprint(deepcopy(r))
    fd,tmp=tempfile.mkstemp(prefix='.timesync-av-',suffix='.tmp',dir=out.parent);os.close(fd)
    try:
        with gzip.open(tmp,'wb',compresslevel=5) as f: f.write(E.tostring(r,encoding='UTF-8',xml_declaration=True))
        result=read(tmp);resultidx,_=indices(result)
        assert start==fingerprint(deepcopy(result))
        for s in result.findall('Sequence'):
            for group in want.get(s.get('ObjectUID'),[]):
                his=native_links(s,resultidx)
                assert all(group in his[v] and resultidx[v].findtext('ClipTrackItem/LinkRefCount')=='1' for v in group)
        assert sha256(source.read_bytes()).hexdigest()==before
        os.link(tmp,out)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return dict(totals),reports

if __name__=='__main__':
    import json
    p=argparse.ArgumentParser();p.add_argument('source',type=Path);p.add_argument('new_project',type=Path)
    a=p.parse_args()
    print(json.dumps(dict(zip(('totals','sequences'),relink(a.source,a.new_project))),ensure_ascii=False,indent=2))
