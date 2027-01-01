const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const XML=require('./timeline-xml');

const TICKS=254016000000n;
const kinds=['video','audio'];
const fail=(code,message)=>Object.assign(Error(message),{code});
const unsupported=message=>{throw fail('UNSUPPORTED',message);};
const resolveName=name=>name.replaceAll(':','.').replaceAll('/','-');
function rate(input) {
  const text=String(input??'').replace(/\s*DF$/i,'');
  const nominal=({'23.976':24,'23.98':24,'29.97':30,'47.952':48,'47.95':48,'59.94':60,'119.88':120})[Number(text)];
  if (nominal) return {base:nominal,step:TICKS*1001n/(BigInt(nominal)*1000n)};
  if (!/^\d+(?:\.0+)?$/.test(text)||Number(text)<1||Number(text)>240||TICKS%BigInt(Number(text)))
    throw fail('UNSUPPORTED_RATE','达芬奇返回了无法精确换算的帧率：'+text);
  return {base:Number(text),step:TICKS/BigInt(Number(text))};
}
function whole(value,field) {
  if (!Number.isSafeInteger(value)||value<0) throw Error('达芬奇未返回有效的'+field+'。');
  return value;
}
const ticks=(frames,step)=>String(BigInt(whole(frames,'帧位置'))*step);
const rounded=(n,d)=>(n+d/2n)/d;
function frameAt(tick,step) {
  if (typeof tick!=='string'||!/^\d+$/.test(tick)) throw fail('BAD_TICK','播放头位置无效。');
  return whole(Number(rounded(BigInt(tick),step)),'帧位置');
}
function timecodeFrames(text,base) {
  const m=/^(\d{2}):(\d{2}):(\d{2})([:;])(\d{2,3})$/.exec(text);
  if (!m) throw Error('达芬奇未返回有效的时间码。');
  const h=Number(m[1]),min=Number(m[2]),s=Number(m[3]),f=Number(m[5]), total=h*60+min;
  const drop=m[4]===';'?base/15:0;
  if (h>=24||min>=60||s>=60||f>=base||(drop&&(![30,60].includes(base)||(min%10&&s===0&&f<drop))))
    throw Error('达芬奇未返回有效的时间码。');
  return (total*60+s)*base+f-drop*(total-Math.floor(total/10));
}
function frameTimecode(frame,base,df) {
  const drop=df?base/15:0, ten=base*600-drop*9, minute=base*60-drop;
  frame=(frame%(ten*144)+ten*144)%(ten*144);
  if (drop) frame+=drop*(9*Math.floor(frame/ten)+Math.max(0,Math.floor((frame%ten-drop)/minute)));
  const parts=[Math.floor(frame/(3600*base)),Math.floor(frame/(60*base))%60,Math.floor(frame/base)%60,frame%base];
  return parts.slice(0,3).map(x=>String(x).padStart(2,'0')).join(':')+(df?';':':')+String(parts[3]).padStart(2,'0');
}
async function timing(sequence, withPlayhead=true) {
  const fps=rate(await sequence.GetSetting('timelineFrameRate'));
  const origin=whole(await sequence.GetStartFrame(),'序列起点');
  const end=whole(whole(await sequence.GetEndFrame(),'序列结尾')-origin,'序列长度');
  if (!withPlayhead) return {...fps,origin,end};
  const startTC=await sequence.GetStartTimecode();
  const current=await sequence.GetCurrentTimecode();
  const df=String(current).includes(';')||String(startTC).includes(';')||
    ([30,60].includes(fps.base)&&['1','true'].includes(String(await sequence.GetSetting('timelineDropFrameTimecode')).toLowerCase()));
  const normalize=value=>df?String(value).replace(/:(\d+)$/,';$1'):value;
  const tcStart=timecodeFrames(normalize(startTC),fps.base);
  const tcNow=timecodeFrames(normalize(current),fps.base);
  const day=fps.base*86400-(df?fps.base/15*1296:0);
  const playhead=(tcNow-tcStart+day)%day;
  return {...fps,origin,end,tcStart,df,playhead};
}
async function inspect(sequence,kind,time,max=10000,includeEnd=false) {
  const count=whole(await sequence.GetTrackCount(kind),'轨道数量'), rows=[];
  for (let track=1;track<=count;track++) {
    const items=await sequence.GetItemListInTrack(kind,track)??[];
    if (!Array.isArray(items)) throw Error('无法读取达芬奇轨道片段。');
    if (rows.length+items.length>max) throw Error('超过 10,000 个时间线片段。');
    for (const item of items) {
      const media=await item.GetMediaPoolItem();
      const id=await item.GetUniqueId();
      if (!id) throw Error('无法识别达芬奇片段。');
      const file=String(await media?.GetClipProperty('File Path')||'');
      const source=await sourceTiming(item,media,time,includeEnd&&Boolean(file));
      rows.push({item,media,track,id:String(id),
        name:String(await item.GetName()||''),path:file,
        start:whole(await item.GetStart(),'片段起点'),end:whole(await item.GetEnd(),'片段结尾'),
        source});
    }
  }
  return {count,rows};
}
async function mediaTiming(media,fallback) {
  const fps=await media?.GetClipProperty('FPS');
  const format=fps&&Number(fps)?rate(fps):fallback;
  const text=String(await media?.GetClipProperty('Start TC')||'00:00:00:00');
  return {...format,text,origin:timecodeFrames(text,format.base),ntsc:format.step*BigInt(format.base)!==TICKS};
}
async function sourceTiming(item,media,fallback,includeEnd=false) {
  const format=await mediaTiming(media,fallback);
  const toFrame=(seconds,field)=>seconds==null?null:
    whole(Math.round(Number(seconds)*Number(TICKS)/Number(format.step))-format.origin,field);
  return {step:format.step,start:toFrame(await item.GetSourceStartTime(),'源入点'),
    end:includeEnd?toFrame(await item.GetSourceEndTime(),'源出点'):null};
}
async function current(resolve) {
  const manager=await resolve.GetProjectManager();
  return manager&&await manager.GetCurrentProject();
}
async function info(project) {
  const documentId=String(await project?.GetUniqueId()||'');
  if (!documentId) throw fail('NO_PROJECT','请先在达芬奇打开工程。');
  return {name:String(await project.GetName()||''),path:'resolve-project://'+encodeURIComponent(documentId),documentId};
}
const activeId=async project=>String(await (await project.GetCurrentTimeline())?.GetUniqueId()||'');
async function list(project) {
  const count=whole(await project.GetTimelineCount(),'时间线数量'), result=new Map();
  for (let i=1;i<=count;i++) {
    const sequence=await project.GetTimelineByIndex(i);
    const id=await sequence?.GetUniqueId();
    if (!id) throw Error('无法核对达芬奇时间线列表。');
    result.set(String(id),sequence);
  }
  return result;
}
async function open(project,sequence) {
  const id=String(await sequence.GetUniqueId()||'');
  if (!id) throw Error('无法识别达芬奇时间线。');
  if (await activeId(project)!==id) await project.SetCurrentTimeline(sequence);
  if (await activeId(project)!==id) throw fail('OPEN_ERROR','达芬奇未切换到请求的时间线。');
}
async function rawSnapshot(resolve,project,scope) {
  if (!['timeline','project'].includes(scope)) throw fail('BAD_SCOPE','输入范围无法识别。');
  const identity=await info(project);
  const snapshot={ok:true,scope,project:identity,premiereVersion:String(await resolve.GetVersionString()||''),
    sequenceId:'',sequenceName:'',range:null,items:[],skipped:0};
  if (scope==='timeline') {
    const s=await project.GetCurrentTimeline();
    if (!s) throw fail('NO_SEQUENCE','请先在达芬奇打开要处理的时间线。');
    snapshot.sequenceId=String(await s.GetUniqueId()||'');
    if (!snapshot.sequenceId) throw Error('无法识别达芬奇时间线。');
    snapshot.sequenceName=String(await s.GetName()||'');
    const time=await timing(s), marks=(await s.GetMarkInOut())?.video;
    snapshot.range={inPoint:ticks(marks?.in??0,time.step),outPoint:ticks(marks?.out==null?time.end:Math.min(marks.out+1,time.end),time.step),
      playhead:ticks(time.playhead<time.end?time.playhead:0,time.step),timebase:String(time.step),end:ticks(time.end,time.step),
      width:Number(await s.GetSetting('timelineResolutionWidth'))||0,height:Number(await s.GetSetting('timelineResolutionHeight'))||0};
    for (const kind of kinds) {
      const {rows}=await inspect(s,kind,time,10000-snapshot.items.length,true), counts=new Map(), enabled=new Map();
      for (const row of rows) {
        const j=counts.get(row.track)||0;
        counts.set(row.track,j+1);
        if (!enabled.has(row.track)) enabled.set(row.track,await s.GetIsTrackEnabled(kind,row.track));
        const {start,end,step}=row.source;
        const duration=BigInt(row.end-row.start)*time.step;
        const source=row.path?whole(start,'源入点'):start??0;
        const sourceEnd=row.path?whole(end,'源出点'):source;
        const sourceDuration=BigInt(sourceEnd-source)*step;
        // Resolve builds can expose the last source frame or the exclusive edge.
        const regular=[sourceDuration,sourceDuration+step].some(n=>n>=duration-step/2n&&n<=duration+step/2n);
        snapshot.items.push({id:kind+':'+(row.track-1)+':'+j+':'+row.id,nodeId:String(await row.media?.GetUniqueId()||''),
          name:row.name,path:row.path,status:mediaStatus(row.path),kind,track:row.track-1,
          start:ticks(row.start-time.origin,time.step),end:ticks(row.end-time.origin,time.step),
          inPoint:ticks(source,step),outPoint:String(BigInt(source)*step+(regular?duration:sourceDuration)),
          disabled:await row.item.GetClipEnabled()===false,trackMuted:enabled.get(row.track)===false,speed:regular?1:null});
      }
    }
  } else {
    let traversed=0;
    async function walk(folder) {
      if (!folder) throw Error('无法读取达芬奇素材箱。');
      const clips=await folder.GetClipList()??[],sub=await folder.GetSubFolderList()??[];
      if (!Array.isArray(clips)||!Array.isArray(sub)) throw Error('无法读取达芬奇素材箱。');
      for (const item of clips) {
        if (++traversed>10000) throw Error('当前工程超过 10,000 个素材项。');
        const mediaPath=String(await item.GetClipProperty('File Path')||'');
        if (!mediaPath) {snapshot.skipped++;continue;}
        const nodeId=String(await item.GetUniqueId()||'');
        snapshot.items.push({id:'media:'+nodeId,nodeId,name:String(await item.GetName()||''),path:mediaPath,status:mediaStatus(mediaPath),kind:'media'});
      }
      for (const child of sub) if (!/^TimeSync (自动同步 )?\d{10,18}-[a-z0-9]{5,12}$/.test(await child.GetName())) await walk(child);
    }
    await walk(await (await project.GetMediaPool()).GetRootFolder());
  }
  if ((await info(await current(resolve))).documentId!==identity.documentId||
      (scope==='timeline'&&await activeId(project)!==snapshot.sequenceId))
    throw fail('STALE','读取时工程或时间线已切换，请重试。');
  const stable=JSON.stringify([scope,identity.path,identity.documentId,snapshot.sequenceId,snapshot.range?.timebase??null,
    snapshot.range?.end??null,snapshot.items]);
  let a=5381,b=0;
  for (let i=0;i<stable.length;i++) {a=((a<<5)+a+stable.charCodeAt(i))|0;b=(stable.charCodeAt(i)+(b<<6)+(b<<16)-b)|0;}
  snapshot.stamp=stable.length+':'+a+':'+b;
  return snapshot;
}
const mediaStatus=file=>!file?'unsupported':fs.existsSync(file)?'pending':'offline';

async function verifyTimeline(sequence,document,expected) {
  const time=await timing(sequence,false);
  const xmlRate=XML.child(expected,'rate'), base=Number(XML.value(xmlRate,'timebase'));
  const scaled=XML.value(xmlRate,'ntsc')==='TRUE'?TICKS*1001n/1000n:TICKS;
  if (!Number.isInteger(base)||base<1||scaled!==BigInt(base)*time.step) throw Error('导入后的时间线帧率与 XML 不符。');
  const pairs=[];
  for (const kind of kinds) {
    const actual=await inspect(sequence,kind,time);
    const wanted=XML.clips(document,expected,kind), tracks=XML.tracks(expected,kind).length;
    if (actual.rows.length!==wanted.length||(tracks?actual.count!==tracks:actual.count>1))
      throw Error(kind+' 轨道数或片段数与 XML 不符。');
    actual.rows.sort((a,b)=>a.track-b.track||a.start-b.start);
    wanted.sort((a,b)=>a.track-b.track||a.start-b.start);
    for (let i=0;i<wanted.length;i++) {
      const a=actual.rows[i],w=wanted[i];
      if (a.track!==w.track||a.start-time.origin!==w.start||a.end-time.origin!==w.end||
          a.source.start===null||BigInt(a.source.start)!==rounded(BigInt(w.source)*time.step,a.source.step)||
          (w.path&&a.path!==w.path)||(w.nest&&a.name!==w.nest))
        throw Error(kind+' '+w.track+' 轨、'+w.start+' 帧：片段位置、源入点或素材与 XML 不符。');
      pairs.push({kind,actual:a,wanted:w});
    }
  }
  return pairs;
}
async function setColor(item,color) {
  if (await item.GetClipColor()!==color) await item.SetClipColor(color);
  if (await item.GetClipColor()!==color) throw Error('达芬奇未接受片段颜色 '+color+'。');
}
async function setFolder(pool,folder) {
  const id=await folder?.GetUniqueId();
  if (!id) throw Error('无法核对素材箱。');
  await pool.SetCurrentFolder(folder);
  if (await (await pool.GetCurrentFolder())?.GetUniqueId()!==id) throw Error('达芬奇未切换到指定素材箱。');
}
async function move(pool,sequence,target,guard) {
  const media=await sequence.GetMediaPoolItem(),id=await media?.GetUniqueId();
  if (!id) throw Error('无法识别时间线素材项。');
  async function contains() {
    for (const item of await target.GetClipList()??[]) if (await item.GetUniqueId()===id) return true;
    return false;
  }
  if (await contains()) return;
  await guard();
  await pool.MoveClips([media],target);
  if (!await contains()) throw Error('达芬奇未确认移动时间线。');
}
async function importOne(project,pool,document,expected,dir,index,guard,media,target,attempt) {
  const name=resolveName(XML.value(expected,'name')), before=await list(project);
  const timecodes=new Map();
  for (const node of document.files.values()) {
    const file=XML.filePath(node), entry=media.get(file);
    if (!entry) continue;
    const xmlRate=XML.child(node,'rate')||XML.child(expected,'rate');
    const base=Number(XML.value(xmlRate,'timebase'));
    const step=(XML.value(xmlRate,'ntsc')==='TRUE'?TICKS*1001n/1000n:TICKS)/BigInt(base);
    timecodes.set(file,await mediaTiming(entry.media,{base,step}));
  }
  const used=new Set(),visited=new Set();
  function collect(sequence) {
    if (visited.has(sequence)) return;
    visited.add(sequence);
    for (const kind of kinds) for (const clip of XML.clips(document,sequence,kind)) {
      if (clip.path) used.add(clip.path);
      const nested=document.ids.get(XML.child(clip.node,'sequence')?.attrs.id);
      if (nested) collect(nested);
    }
  }
  collect(expected);
  const folders=new Map(), audioBins=new Map(), audio=new Map();
  for (const file of used) {
    const entry=media.get(file),id=await entry?.folder.GetUniqueId();
    if (!id) throw Error('找不到 XML 素材所在的素材箱：'+path.basename(file));
    folders.set(id,entry.folder);
    if (!await entry.media.GetClipProperty('Video Codec')&&await entry.media.GetClipProperty('Audio Codec')) {
      audio.set(file,id);
      audioBins.set(id,(audioBins.get(id)||0)+1);
    }
  }
  const targetId=await target.GetUniqueId();
  let currentId=targetId;
  for (const [id,count] of audioBins) if (count>(audioBins.get(currentId)||0)) currentId=id;
  const file=path.join(dir,index+'.xml');
  fs.writeFileSync(file,XML.xmlFor(document,expected,timecodes),{flag:'wx'});
  await guard();
  await setFolder(pool,folders.get(currentId)||target);
  const options={timelineName:name,importSourceClips:true,sourceClipsFolders:[...folders.values()]};
  const made=await pool.ImportTimelineFromFile(file,options);
  await guard();
  const id=String(await made?.GetUniqueId()||'');
  if (id&&!before.has(id)) attempt?.add(id);
  if (!id||before.has(id)||!(await list(project)).has(id)||await made.GetName()!==name)
    throw Error('达芬奇未确认新时间线「'+name+'」。');
  await move(pool,made,target,guard);
  return {sequence:made,copyable:new Set([...audio].filter(([,id])=>id!==currentId).map(([file])=>file))};
}
async function checkMedia(actual,expected,copyable,before) {
  const id=await mediaId(actual);
  if (!id||actual.path!==expected.file||!await online(actual)) throw Error('未确认链接在线素材：'+path.basename(expected.file));
  if (id===String(await expected.media.GetUniqueId())) return true;
  if (!copyable.has(expected.file)||before.has(id)) throw Error('未确认复用原素材：'+path.basename(expected.file));
  return false;
}
async function mediaFolders(folder,byPath,folders) {
  for (const media of await folder.GetClipList()??[]) {
    const file=String(await media.GetClipProperty('File Path')||''), ids=byPath.get(file);
    if (!ids) continue;
    const id=String(await media.GetUniqueId()||'');
    if (id&&(!ids.size||ids.has(id))) folders.set(id,{folder,file,media});
  }
  for (const child of await folder.GetSubFolderList()??[]) await mediaFolders(child,byPath,folders);
}
const mediaId=async row=>String(await row.media?.GetUniqueId()||'');
async function online(row) {
  return Boolean(row.path&&fs.existsSync(row.path)&&
    !/\boffline\b/i.test(String(await row.media?.GetClipProperty('Online Status')||'')));
}
async function prepareMedia(pool,folder,files,existing,guard) {
  const entries=new Map();
  for (const entry of existing.values()) if (!entries.has(entry.file)&&await online({path:entry.file,media:entry.media}))
    entries.set(entry.file,entry);
  const missing=[...files].filter(file=>!entries.has(file));
  if (missing.length) {
    await guard();
    if (await (await pool.GetCurrentFolder())?.GetUniqueId()!==await folder.GetUniqueId())
      await setFolder(pool,folder);
    await pool.ImportMedia(missing);
    await guard();
    const wanted=new Set(missing);
    for (const media of await folder.GetClipList()??[]) {
      const file=String(await media.GetClipProperty('File Path')||'');
      if (wanted.has(file)&&await media.GetUniqueId()&&await online({path:file,media})) {
        entries.set(file,{folder,file,media});
        wanted.delete(file);
      }
    }
    if (wanted.size) throw Error('达芬奇未确认导入素材：'+[...wanted].map(file=>path.basename(file)).join('、'));
  }
  return entries;
}
async function deleteNewTimelines(project,pool,before,names,attempt,guard) {
  await guard();
  const created=new Map();
  for (const [id,s] of await list(project))
    if (!before.has(id)&&(attempt.has(id)||names.has(await s.GetName()))) created.set(id,s);
  if (created.size) {
    await guard();
    await pool.DeleteTimelines([...created.values()]);
  }
  const remaining=await list(project);
  if ([...remaining.keys()].some(id=>!before.has(id))) throw Error('无法确认清理此次失败的新时间线，未重试。');
}
async function poolItems(folder,items=new Map()) {
  for (const media of await folder.GetClipList()??[]) {
    const id=await media.GetUniqueId();
    if (!id) throw Error('无法核对媒体池素材 ID。');
    items.set(String(id),media);
  }
  for (const child of await folder.GetSubFolderList()??[]) await poolItems(child,items);
  return items;
}
async function deleteNewMedia(pool,root,before,paths,guard) {
  await guard();
  const created=new Map();
  for (const [id,item] of await poolItems(root))
    if (!before.has(id)&&paths.has(await item.GetClipProperty('File Path'))) created.set(id,item);
  if (!created.size) return;
  await guard();
  await pool.DeleteClips([...created.values()]);
  const remaining=await poolItems(root);
  if ([...created.keys()].some(id=>remaining.has(id))) throw Error('无法确认清理此次失败的新素材。');
}
function createHost(getResolve) {
  const receipts=new Map(), imported=new Map(), mediaReports=new Map();
  const badProject=()=>fail('STALE','请切回生成结果的达芬奇工程。');
  async function projectFor(resolve,projectPath,documentId) {
    const project=await current(resolve), identity=await info(project);
    if (identity.path!==projectPath||identity.documentId!==documentId) throw badProject();
    return project;
  }
  const missing=()=>fail('NO_SEQUENCE','找不到达芬奇时间线，可能已删除。');
  async function review(resolve,sourcePath,sourceId,targetPath,targetId) {
    const project=await current(resolve), identity=await info(project);
    if (identity.path===sourcePath||identity.documentId===sourceId) throw fail('SOURCE_PROJECT','请先新建并打开空白达芬奇复核工程。');
    if (targetPath&&(identity.path!==targetPath||identity.documentId!==targetId)) throw fail('REVIEW_SWITCHED','确认后工程已切换。');
    const root=await (await project.GetMediaPool()).GetRootFolder();
    if (await project.GetTimelineCount()!==0||(await root.GetClipList()??[]).length||(await root.GetSubFolderList()??[]).length)
      throw fail('REVIEW_NOT_EMPTY','只允许导入到空白复核工程。');
    return {ok:true,...identity};
  }
  async function generated(resolve,projectPath,doc,file,chapterCount,reviewMode=false,source) {
    const match=/^TimeSync-(sync|chapters|chronology)-(\d{10,18}-[a-z0-9]{5,12})\.xml$/.exec(path.basename(file));
    if (!path.isAbsolute(file)||!match||!fs.existsSync(file)) throw fail('BAD_XML','找不到这次同步生成的 XML。');
    const ticket=match[2], key=doc+':'+ticket, bin=(reviewMode?'TimeSync ':'TimeSync 自动同步 ')+ticket;
    const guard=()=>projectFor(resolve,projectPath,doc);
    const project=await guard();
    if (receipts.has(key)) throw fail('DUPLICATE','这个结果已经尝试导入，请在素材箱中检查。');
    const document=XML.parse(fs.readFileSync(file,'utf8'));
    for (const s of document.sequences) XML.child(s,'name').text=resolveName(XML.value(s,'name'));
    const named=new Map(document.sequences.map(s=>[XML.value(s,'name'),s]));
    if (named.size!==document.sequences.length) throw fail('BAD_XML','规范化后的时间线名称重复。');
    const expectedName=match[1]==='chapters'?'00-TimeSync 分段总序列':match[1]==='chronology'?
      (chapterCount>0?'TimeSync-锚点同步':'TimeSync-机位上下分轨'):'TimeSync-同步';
    const mainName=reviewMode?(match[1]==='chapters'?expectedName:'TimeSync-同步候选'):expectedName+' '+ticket;
    if (!named.has(mainName)||(!reviewMode&&chapterCount>0&&document.sequences.filter(s=>XML.value(s,'name').endsWith(' · '+ticket)).length!==chapterCount))
      throw fail('BAD_XML','XML 的总序列名称或分段数量不符。');
    const previous=await list(project), saved=await project.GetCurrentTimeline();
    for (const s of previous.values()) if (named.has(await s.GetName())) throw fail('DUPLICATE','项目中已有同名时间线。');
    const pool=await project.GetMediaPool(), root=await pool.GetRootFolder(), home=await pool.GetCurrentFolder();
    for (const folder of await root.GetSubFolderList()??[]) if (await folder.GetName()===bin) throw fail('DUPLICATE','项目中已有本次素材箱。');
    const originals=new Map(), foldersById=new Map();
    const files=new Set([...document.files.values()].map(XML.filePath));
    for (const file of files) originals.set(file,new Set());
    if (source?.sequenceId) {
      for (const item of source.items) {
        if (item.nodeId) originals.get(item.path)?.add(item.nodeId);
      }
    }
    await mediaFolders(root,originals,foldersById);
    if (source?.sequenceId) {
      const poolOnly=new Set([...originals].filter(([,ids])=>ids.size===0).map(([file])=>file));
      for (const [id,{file}] of foldersById) if (poolOnly.has(file)) originals.get(file).add(id);
    }
    const dir=fs.mkdtempSync(path.join(os.tmpdir(),'timesync-resolve-'));
    const failed={ok:false,code:'IMPORT_UNVERIFIED',message:'未确认导入。请检查本次素材箱。'};
    receipts.set(key,failed);
    let result=failed;
    let beforeMedia;
    const attempt=new Set();
    try {
      await guard();
      if ((source?.sequenceId&&await activeId(project)!==source.sequenceId)||(saved&&await activeId(project)!==String(await saved.GetUniqueId())))
        throw badProject();
      const folder=await pool.AddSubFolder(root,bin);
      const folderId=await folder?.GetUniqueId();
      let found=false;
      for (const f of await root.GetSubFolderList()??[]) if (await f.GetUniqueId()===folderId&&await f.GetName()===bin) found=true;
      if (!folderId||!found) throw Error('达芬奇未建立本次独立素材箱。');
      await guard();
      await setFolder(pool,folder);
      beforeMedia=await poolItems(root);
      const media=await prepareMedia(pool,folder,files,foldersById,guard);
      // A nested main can create its child sequences during import.
      const ordered=[named.get(mainName),...document.sequences.filter(s=>XML.value(s,'name')!==mainName)];
      const sequenceNames=[], verified=[], problems=new Set(), copyable=new Set();
      let main;
      for (const expected of ordered) {
        const name=XML.value(expected,'name');
        let sequence;
        for (const [id,s] of await list(project)) if (!previous.has(id)&&await s.GetName()===name) sequence=s;
        if (!sequence) {
          const next=await importOne(project,pool,document,expected,dir,sequenceNames.length,guard,media,folder,attempt);
          sequence=next.sequence;
          for (const file of next.copyable) copyable.add(file);
        } else await move(pool,sequence,folder,guard);
        const paired=await verifyTimeline(sequence,document,expected);
        for (const {wanted,actual} of paired) {
          if (wanted.path) {
            const reused=await checkMedia(actual,media.get(wanted.path),copyable,beforeMedia);
            const ids=originals.get(wanted.path);
            if (reused&&source?.sequenceId&&ids?.size&&!ids.has(await mediaId(actual))) problems.add(path.basename(wanted.path));
          }
          const enabled=await actual.item.GetClipEnabled();
          if (typeof enabled!=='boolean') throw Error('无法核对片段启用状态。');
          if (enabled!==wanted.enabled) throw Error('导入后的片段启用状态与 XML 不符。');
          if (wanted.color) {await guard();await setColor(actual.item,wanted.color);}
        }
        sequenceNames.push(name);
        verified.push([String(await sequence.GetUniqueId()),{document,expected,folder}]);
        if (name===mainName) main=sequence;
      }
      await guard();
      await open(project,main);
      await guard();
      await setFolder(pool,home);
      for (const [id,data] of verified) imported.set(doc+':'+id,{...data,media});
      mediaReports.set(doc+':'+bin,[...problems].sort());
      result={ok:true,main:mainName,sequenceId:String(await main.GetUniqueId()),bin,opened:true};
      if (reviewMode) Object.assign(result,{name:await project.GetName(),path:projectPath,sequenceNames});
    } catch(error) {
      result={...failed,message:'未确认导入：'+error.message+' 请检查「'+bin+'」。'};
      if (beforeMedia) {
        try {
          await deleteNewTimelines(project,pool,previous,named,attempt,guard);
          await deleteNewMedia(pool,root,beforeMedia,files,guard);
        } catch(cleanupError) {result.message+=' '+cleanupError.message;}
      }
      try {
        await guard();
        try {if (saved) await open(project,saved);}
        finally {await setFolder(pool,home);}
      } catch (restoreError) {result.message+=' 未恢复原素材箱或时间线：'+restoreError.message;}
    } finally {
      fs.rmSync(dir,{recursive:true,force:true});
      receipts.set(key,result);
    }
    return result;
  }
  async function jump(project,sequence,tick) {
    const time=await timing(sequence), frame=frameAt(tick,time.step);
    if (BigInt(tick)>BigInt(time.end)*time.step||frame>=time.end) throw fail('BAD_TICK','播放头位置超出时间线。');
    await sequence.SetCurrentTimecode(frameTimecode(time.tcStart+frame,time.base,time.df));
    if ((await timing(sequence)).playhead!==frame||await activeId(project)!==String(await sequence.GetUniqueId()))
      throw fail('JUMP_ERROR','达芬奇未确认播放头位置。');
  }
  async function sections(resolve,projectPath,doc,mainId,wanted,dropped,binId) {
    const guard=()=>projectFor(resolve,projectPath,doc);
    const project=await guard(), all=await list(project), main=all.get(mainId);
    if (!main) throw missing();
    const record=imported.get(doc+':'+mainId);
    if (!record) return unsupported('请在本次面板会话导入总时间线后再分段。');
    if (!Array.isArray(wanted)||wanted.length>60||!Array.isArray(dropped)) throw fail('BAD_SECTIONS','时段参数无效。');
    const paired=await verifyTimeline(main,record.document,record.expected), time=await timing(main,false);
    const saved=await project.GetCurrentTimeline(), pool=await project.GetMediaPool(), home=await pool.GetCurrentFolder();
    const sources=new Map(), byId=new Map(), foldersById=new Map();
    for (const {wanted,actual} of paired) {
      const id=await mediaId(actual);
      byId.set(wanted.node.attrs.id,{item:actual.item,id});
      if (wanted.path&&id) {
        if (!sources.has(wanted.path)) sources.set(wanted.path,new Set());
        sources.get(wanted.path).add(id);
      }
    }
    const root=await pool.GetRootFolder();
    await mediaFolders(root,sources,foldersById);
    async function bin(parent,name) {
      for (const f of await parent.GetSubFolderList()??[]) if (await f.GetName()===name) return f;
      await guard();
      const f=await pool.AddSubFolder(parent,name), id=await f?.GetUniqueId();
      for (const found of await parent.GetSubFolderList()||[]) if (id&&await found.GetUniqueId()===id&&await found.GetName()===name) return found;
      throw Error('达芬奇未建立时段素材箱。');
    }
    for (const id of [...wanted.map(s=>s.id).filter(Boolean),...dropped])
      if (imported.get(doc+':'+id)?.sectionOf!==mainId||!all.has(id)) throw missing();
    const folderName='按时段 · '+await main.GetName();
    let folder;
    for (const f of await record.folder.GetSubFolderList()??[]) if (binId&&await f.GetUniqueId()===binId) folder=f;
    if (!folder) folder=await bin(record.folder,folderName);
    const out={ok:true,ids:[],problems:[],bin:await folder.GetName(),binId:String(await folder.GetUniqueId())};
    const dir=fs.mkdtempSync(path.join(os.tmpdir(),'timesync-sections-'));
    try {
      await guard();
      await setFolder(pool,folder);
      if (dropped.length) {
        const aside=await bin(folder,'合并或拆开前');
        for (const id of dropped) {
          const sequence=all.get(id), archived='TimeSync 时段备份 '+id;
          await move(pool,sequence,aside,guard);
          await guard();
          if (await sequence.GetName()!==archived) await sequence.SetName(archived);
          if (await sequence.GetName()!==archived) throw Error('达芬奇未确认时段备份名称。');
        }
      }
      for (const w of wanted) {
        let id=w.id||'';
        const name=resolveName(w.name);
        try {
          let sequence=all.get(id);
          if (sequence) {
            if (w.back) await move(pool,sequence,folder,guard);
            if (await sequence.GetName()!==name) {await guard();await sequence.SetName(name);}
            if (await sequence.GetName()!==name) throw Error('达芬奇未接受时段名称。');
          } else {
            const start=frameAt(w.start,time.step), end=frameAt(w.end,time.step);
            if (end<=start||end>time.end) throw Error('时段边界无效。');
            const before=await list(project);
            for (const s of before.values()) if (await s.GetName()===name) throw Error('已有同名时段。');
            const expected=XML.section(record.document,record.expected,name,start,end);
            const media=new Map(record.media);
            for (const kind of kinds) for (const clip of XML.clips(record.document,expected,kind)) {
              if (!clip.path) continue;
              const entry=foldersById.get(byId.get(clip.node.attrs.id).id);
              if (!entry||!await online({path:clip.path,media:entry.media})) throw Error('主时间线素材不在线或无法找到原素材箱：'+path.basename(clip.path));
              media.set(clip.path,entry);
            }
            const attempt=new Set();
            const beforeMedia=await poolItems(root);
            try {
              const next=await importOne(project,pool,record.document,expected,dir,out.ids.length,guard,media,folder,attempt);
              sequence=next.sequence;
              for (const {wanted,actual} of await verifyTimeline(sequence,record.document,expected)) {
                const source=byId.get(wanted.node.attrs.id);
                if (wanted.path) await checkMedia(actual,foldersById.get(source.id),next.copyable,beforeMedia);
                else if (!source.id||await mediaId(actual)!==source.id)
                  throw Error('未确认复用主时间线素材：'+actual.name);
                const color=await source.item.GetClipColor();
                if (color) {await guard();await setColor(actual.item,color);}
              }
            } catch(error) {
              await deleteNewTimelines(project,pool,before,new Set([name]),attempt,guard);
              await deleteNewMedia(pool,root,beforeMedia,new Set(media.keys()),guard);
              throw error;
            }
            id=String(await sequence.GetUniqueId());
            imported.set(doc+':'+id,{sectionOf:mainId});
          }
        } catch(error) {out.problems.push(w.name+'（'+error.message+'）');}
        out.ids.push(id);
      }
      return out;
    } finally {
      fs.rmSync(dir,{recursive:true,force:true});
      await guard();
      try {if (saved) await open(project,saved);}
      finally {await setFolder(pool,home);}
    }
  }
  const handlers={
    timeSyncWorkbenchReadV3:async(resolve,scope)=>rawSnapshot(resolve,await current(resolve),scope),
    timeSyncWorkspaceRead:async(resolve,scope)=>rawSnapshot(resolve,await current(resolve),scope),
    timeSyncFolderTarget:async resolve=>({ok:true,...await info(await current(resolve))}),
    timeSyncFolderImport:(resolve,p,doc,file,count)=>generated(resolve,p,doc,file,count),
    async timeSyncFolderImportStatus(resolve,p,doc,file,count) {
      await projectFor(resolve,p,doc);
      const ticket=/-(\d{10,18}-[a-z0-9]{5,12})\.xml$/.exec(file)?.[1];
      return receipts.get(doc+':'+ticket)||generated(resolve,p,doc,file,count);
    },
    async timeSyncWorkspaceImportHere(resolve,scope,p,doc,id,stamp,file,count) {
      const project=await projectFor(resolve,p,doc), now=await rawSnapshot(resolve,project,scope);
      if (!stamp||now.stamp!==stamp||now.sequenceId!==id) throw fail('STALE','工程、时间线或素材已变化，没导入；请重新同步。');
      return generated(resolve,p,doc,file,count,false,now);
    },
    timeSyncWorkspaceReviewTarget:review,
    async timeSyncWorkspaceImport(resolve,source,sourceId,p,doc,file) {
      await review(resolve,source,sourceId,p,doc);
      return generated(resolve,p,doc,file,undefined,true);
    },
    async timeSyncWorkspaceFinishImport(resolve,p,doc,ticket) {
      await projectFor(resolve,p,doc);
      const result=receipts.get(doc+':'+ticket);
      if (!result) throw fail('STALE','未找到本次导入记录。');
      return result;
    },
    timeSyncWorkspaceCheckOpen:(...args)=>handlers.timeSyncWorkspaceFinishImport(...args),
    async timeSyncWorkspaceKeepMedia(resolve,p,doc,_sourceId,bin) {
      await projectFor(resolve,p,doc);
      const problems=mediaReports.get(doc+':'+bin);
      if (!problems) throw fail('STALE','未找到本次导入的素材核对记录。');
      return {ok:true,problems};
    },
    timeSyncWorkspaceMediaDone:()=>unsupported('达芬奇不支持 Premiere 的临时时间线回接。'),
    timeSyncWorkspaceTakePlace:()=>unsupported('已生成独立的同步时间线，达芬奇保留原时间线。'),
    timeSyncRun:()=>unsupported('达芬奇不支持旧版 Premiere 工具，请使用 TimeSync 工作台。'),
    async timeSyncWorkspaceOpenResult(resolve,p,doc,id) {
      const project=await projectFor(resolve,p,doc), sequence=(await list(project)).get(id);
      if (!sequence) throw missing();
      await open(project,sequence);
      return {ok:true,name:await sequence.GetName(),opened:true};
    },
    async timeSyncWorkspaceJump(resolve,p,doc,id,tick) {
      const project=await projectFor(resolve,p,doc), sequence=await project.GetCurrentTimeline();
      if (!sequence||String(await sequence.GetUniqueId())!==id) throw badProject();
      await jump(project,sequence,tick);
      return {ok:true};
    },
    async timeSyncWorkspacePlayhead(resolve,p,doc) {
      const project=await projectFor(resolve,p,doc), sequence=await project.GetCurrentTimeline();
      if (!sequence) throw missing();
      const time=await timing(sequence);
      return {ok:true,id:String(await sequence.GetUniqueId()),tick:ticks(time.playhead<time.end?time.playhead:0,time.step)};
    },
    async timeSyncWorkspaceSelectedVideo(resolve) {
      const project=await current(resolve), sequence=await project?.GetCurrentTimeline();
      if (!sequence) throw missing();
      if (typeof sequence.GetSelectedClips!=='function') return unsupported('此版达芬奇无法读取时间线选区。');
      const selected=await sequence.GetSelectedClips(), ids=new Set();
      for (const item of selected||[]) ids.add(String(await item.GetUniqueId()));
      const snapshot=await rawSnapshot(resolve,project,'timeline');
      const matches=snapshot.items.filter(item=>item.kind==='video'&&ids.has(item.id.split(':').slice(3).join(':')));
      if (matches.length!==1) throw fail('NO_SELECTION','请在时间线上只选中一条画面，再添加段落起点。');
      return {ok:true,id:matches[0].id,sequenceId:snapshot.sequenceId};
    },
    async timeSyncWorkspaceLocateClip(resolve,p,doc,id,tick,file) {
      const project=await projectFor(resolve,p,doc), sequence=(await list(project)).get(id);
      if (!sequence) throw missing();
      await open(project,sequence);
      await jump(project,sequence,tick);
      const time=await timing(sequence);
      for (const kind of kinds) {
        const {rows}=await inspect(sequence,kind,time);
        if (rows.some(row=>row.start-time.origin===time.playhead&&row.path===file))
          return {ok:true,selected:false};
      }
      throw fail('NO_CLIP','播放头已移动，但没找到对应片段。');
    },
    timeSyncWorkspaceSections:sections
  };
  return {async dispatch(script) {
    try {
      const call=typeof script==='string'&&/^\s*(timeSync\w+)\(([\s\S]*)\)\s*$/.exec(script);
      if (!call||!Object.hasOwn(handlers,call[1])) throw fail('BAD_CALL','达芬奇不支持此面板调用。');
      let args;
      try {args=JSON.parse('['+call[2]+']');}
      catch (error) {throw fail('BAD_CALL','面板调用只接受 JSON 参数。');}
      return JSON.stringify(await handlers[call[1]](await getResolve(),...args));
    } catch(error) {
      return JSON.stringify({ok:false,code:error.code||'RESOLVE_ERROR',message:error.message||String(error)});
    }
  }};
}
module.exports={createHost,verifyTimeline,frameTimecode,timecodeFrames,prepareMedia,importOne,sourceTiming,timing,
  poolItems,deleteNewTimelines,deleteNewMedia,setFolder};
