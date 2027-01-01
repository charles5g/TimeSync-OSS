/* Logical draft state only: never changes a Premiere file or the playhead. */
(function(root, factory) {
  const api=factory(root);
  if(typeof module==="object" && module.exports) module.exports=api;
  else root.TimeSyncWorkbench=api;
})(typeof window==="undefined"?globalThis:window, function(root) {
  'use strict';
  const hostName=()=>root.TimeSyncHost?.name||'Premiere';
  function userError(message, diagnostic) {
    return Object.assign(Error(message), {publicMessage:message,diagnostic});
  }
  function safeErrorText(error) {
    return error?.publicMessage || '操作失败，请检查素材、工程和引擎状态后重试。';
  }
  const fixedCodes=new Set('PANEL_ERROR LEGACY_ERROR HOST_ERROR HOST_TIMEOUT HOST_RESPONSE HOST_OFFLINE READ_ERROR JUMP_ERROR REVIEW_TARGET_ERROR IMPORT_ERROR MEDIA_ERROR OPEN_ERROR RENAME_ERROR SECTION_ERROR LOCATE_ERROR NO_PROJECT NO_SEQUENCE NO_SELECTION UNSAVED_PROJECT BAD_SCOPE STALE BAD_TICK BAD_XML NO_REVIEW_PROJECT SOURCE_PROJECT REVIEW_SWITCHED REVIEW_NOT_EMPTY BIN_ERROR IMPORT_UNVERIFIED BAD_CHAPTERS DUPLICATE NO_BIN NO_CLIP MEDIA_IDENTIFY MEDIA_REFRESH MEDIA_TEMP MEDIA_RELINK MEDIA_RESTORE MEDIA_EFFECT MEDIA_SETTINGS MEDIA_CLEANUP MEDIA_COLOR MEDIA_REOPEN SECTION_MOVE SECTION_RESTORE RENAME_MOVE ENGINE_NOT_FOUND ENGINE_NOT_EXECUTABLE ENGINE_START ENGINE_STATUS ENGINE_TIMEOUT ENGINE_CANCELLED RESTORE_API RESTORE_INPUT RESTORE_CLONE RESTORE_PROBE RESTORE_ERROR'.split(' '));
  function diagnosticText(row) {
    if(!row || typeof row!=='object')return '';
    const integer=(v,max)=>Number.isSafeInteger(v)&&Math.abs(v)<=max;
    if(fixedCodes.has(row.code))return [row.code,integer(row.number,2147483648)?row.number:null,
      integer(row.line,999999)&&row.line>0?'L'+row.line:null].filter(v=>v!==null).join(' · ');
    const parts=[];
    if(integer(row.signal,127)&&row.signal>0)parts.push('SIGNAL '+row.signal);
    else if(integer(row.exit,4294967295))parts.push('EXIT '+row.exit);
    if(typeof row.exception==='string' && /^(?:Exception|[A-Za-z][A-Za-z0-9]{0,60}(?:Error|Exception|Interrupt|Exit))$/.test(row.exception))
      parts.push(row.exception);
    if(typeof row.module==='string' && /^[a-z][a-z0-9_]{0,63}$/.test(row.module) && integer(row.line,999999)&&row.line>0)
      parts.push(row.module+':'+row.line);
    return parts.join(' · ');
  }
  function panelError(error) {
    const version=value=>typeof value==='string' && /^\d{1,3}(?:\.\d{1,6}){0,3}$/.test(value)?value:'未知';
    let premiere='未知', macos='未知';
    try {
      if(root.TimeSyncHost?.id!=='resolve' && root.TimeSyncHost?.id!=='app')
        premiere=version(JSON.parse(root.__adobe_cep__.getHostEnvironment()).appVersion);
    } catch(e) {}
    try {
      const result=root.cep.fs.readFile('/System/Library/CoreServices/SystemVersion.plist');
      if(result.err===0)
        macos=version(/<key>ProductVersion<\/key>\s*<string>([\d.]+)<\/string>/.exec(result.data)?.[1]);
    } catch(e) {}
    const diagnostics=[...new Set([error?.diagnostic].flat().map(diagnosticText).filter(Boolean))];
    return safeErrorText(error)+'\nTimeSync 2.0.7 · Premiere '+premiere+' · macOS '+macos+
      '\n'+(diagnostics.join('；')||'PANEL_ERROR');
  }
  const MAX_ANALYSIS_ITEMS=96;
  const categories=['interview','walkthrough','review','chapter'];
  function ticks(value) {
    if(typeof value !== 'string'||!/^\d+$/.test(value)) throw userError('请选择有效的入点和出点');
    return value.replace(/^0+(?=\d)/,'');
  }
  function compare(a,b) {
    a=ticks(a); b=ticks(b);
    return a.length!==b.length?Math.sign(a.length-b.length):a>b?1:a<b?-1:0;
  }
  function snapshotKey(source) {
    return JSON.stringify([source.scope,source.project.path,source.project.documentId,source.sequenceId,
      (source.range||{}).timebase, (source.range||{}).end,
      source.items.map(x=>[x.id,x.nodeId,x.path,x.kind,x.status,x.track,x.start,x.end,x.inPoint,x.outPoint,x.disabled,x.trackMuted,x.speed])]);
  }
  function newDraft(source) {
    return {snapshot:source,key:snapshotKey(source),offsets:{},chapters:[],nextChapter:1,analysisItemIds:null,referenceId:""};
  }
  function check(draft, now) {
    const before=draft.snapshot;
    if(now.project.path!==before.project.path||now.project.documentId!==before.project.documentId)
      throw userError(hostName()+' 工程已切换，草稿没有应用或导出');
    if(now.scope!==before.scope||now.sequenceId!==before.sequenceId)
      throw userError(hostName()+' 序列已切换，草稿没有应用或导出');
    if(snapshotKey(now)!==draft.key)
      throw userError('时间线在同步途中被改动过，这次没有生成新序列。请再同步一次');
  }
  function nudge(draft,id,amount) {
    const item=draft.snapshot.items.find(x=>x.id===id);
    if(!item) throw userError('该片段已不在当前输入范围');
    if(item.status!=='pending'||draft.snapshot.scope!=='timeline')
      throw userError('只有时间线中的在线源片段可以记录逐帧微调');
    if(!Number.isInteger(amount)||Math.abs(amount)>100000)
      throw userError('请输入有效的整数帧偏移');
    const offsets={...draft.offsets}, next=(offsets[id]||0)+amount;
    if(Math.abs(next)>100000) throw userError('偏移超出可记录范围');
    if(next) offsets[id]=next;
    else delete offsets[id];
    return {...draft,offsets};
  }
  function addChapter(draft,now,title,category,start,end) {
    check(draft,now);
    if(now.scope!=='timeline') throw userError('请从当前时间线建立分段');
    start=ticks(start); end=ticks(end);
    if(compare(end,start)<=0) throw userError('出点必须晚于入点');
    if(compare(end,now.range.end)>0) throw userError('出点超出序列结尾');
    title=String(title||'').trim();
    if(!title||title.length>80||!categories.includes(category)) throw userError('请填写有效的分段名称和分类');
    if(draft.chapters.some(x=>compare(start,x.outPoint)<0&&compare(x.inPoint,end)<0))
      throw userError('分段范围重叠，请先修改已有分段');
    if(!now.items.some(x=>x.start&&x.end&&/^\d+$/.test(x.start)&&/^\d+$/.test(x.end)&&compare(start,x.end)<0&&compare(x.start,end)<0))
      throw userError('这个分段区间没有片段');
    const chapter={id:'chapter-'+draft.nextChapter,title,category,inPoint:start,outPoint:end,recording:'unverified'};
    return {...draft,chapters:[...draft.chapters,chapter],nextChapter:draft.nextChapter+1};
  }
  function timeChapters(draft,now,gapSeconds=30) {
    check(draft,now);
    if(now.scope!=='timeline') throw userError('请先在 '+hostName()+' 打开要分段的序列');
    if(!Number.isInteger(gapSeconds)||gapSeconds<1||gapSeconds>3600) throw userError('分段空档须为 1 到 3600 秒');
    const limit=BigInt(gapSeconds)*254016000000n;
    const valid=now.items.filter(i=>/^\d+$/.test(i.start||'')&&/^\d+$/.test(i.end||'')&&compare(i.start,i.end)<0);
    const picture=valid.filter(i=>i.kind==='video');
    const rows=(picture.length?picture:valid.filter(i=>i.kind==='audio')).slice()
      .sort((a,b)=>compare(a.start,b.start)||compare(a.end,b.end));
    const ranges=[];
    for(const row of rows) {
      const last=ranges[ranges.length-1];
      const a=BigInt(row.start), b=BigInt(row.end);
      if(last&&a-last[1]<limit) {if(b>last[1])last[1]=b;}
      else ranges.push([a,b]);
    }
    if(!ranges.length) throw userError('没有可用于分段的时间线片段');
    if(ranges.length>200) throw userError('找到超过 200 段。请调大空档阈值或分批处理');
    const chapters=ranges.map(([a,b],i)=>({id:'chapter-'+(i+1),title:'时段 '+String(i+1).padStart(2,'0'),
      category:'chapter', inPoint:String(a), outPoint:String(b), recording:'unverified'}));
    const outside=valid.filter(i=>i.kind==='audio'&&!ranges.some(([a,b])=>a<BigInt(i.end)&&b>BigInt(i.start))).length;
    return {draft:{...draft,chapters,nextChapter:chapters.length+1},usesPicture:!!picture.length,outsideAudio:outside};
  }
  function updateChapter(draft,id,title,category) {
    title=String(title||'').trim();
    if(!title||title.length>80||!categories.includes(category)) throw userError('请填写有效的分段名称和分类');
    if(!draft.chapters.some(x=>x.id===id)) throw userError('没找到该分段');
    return {...draft,chapters:draft.chapters.map(x=>x.id===id?{...x,title,category}:x)};
  }
  function removeChapter(draft,id) {
    return {...draft,chapters:draft.chapters.filter(x=>x.id!==id)};
  }
  function moveChapter(draft,id,direction) {
    if(direction!==1&&direction!==-1) throw userError('排序方向无效');
    const entries=[...draft.chapters], from=entries.findIndex(x=>x.id===id), to=from+direction;
    if(from<0||to<0||to>=entries.length) return draft;
    [entries[from],entries[to]]=[entries[to],entries[from]];
    return {...draft,chapters:entries};
  }
  function toggleAnalysis(draft,id) {
    if(!draft.snapshot.items.some(x=>x.id===id&&x.status==='pending')) throw userError('只能选入在线素材');
    const list=draft.analysisItemIds||[];
    if(!list.includes(id)&&list.length>=MAX_ANALYSIS_ITEMS) throw userError('每次最多选择 '+MAX_ANALYSIS_ITEMS+' 项');
    const analysisItemIds=list.includes(id)?list.filter(x=>x!==id):[...list,id];
    return {...draft,analysisItemIds:analysisItemIds.length?analysisItemIds:null,
      referenceId:draft.referenceId===id?'':draft.referenceId};
  }
  function pickReference(draft,id) {
    if(!id) return {...draft,referenceId:''};
    if(!draft.snapshot.items.some(x=>x.id===id&&x.status==='pending')) throw userError('只能选在线素材作参照');
    let list=draft.analysisItemIds;
    if(list&&!list.includes(id)){
      if(list.length>=MAX_ANALYSIS_ITEMS)throw userError('请先把一个片段移出本批，给参照素材留一个名额');
      list=[id,...list];
    }
    return {...draft,referenceId:id,analysisItemIds:list};
  }
  function plan(draft,now) {
    check(draft,now);
    return {
      version:2,source:draft.snapshot,chapters:draft.chapters,manualOffsetsFrames:draft.offsets,
      execution:{status:'not_run'},outputs:{policy:'new-sequences-only'},
      ...(draft.analysisItemIds?{analysisItemIds:draft.analysisItemIds}:{}),
      ...(draft.referenceId?{referenceId:draft.referenceId}:{})
    };
  }
  function isNotAnalyzed(reason) {
    return reason==='not_selected'||reason==='batch_decode_limit'||
      reason==='outside_batch_limit'||reason==='explicit_reference_unavailable';
  }
  function summarizeExecution(ex) {
    const notAnalyzed=ex.unknown.filter(x=>isNotAnalyzed(x.reason)).length;
    return {reference:ex.anchorId?1:0,matched:ex.matches.length,
      pending:ex.unknown.length-notAnalyzed,notAnalyzed};
  }
  function folderTimeline(xml) {
    const direct=(node,tag)=>Array.from(node.children).filter(c=>c.localName===tag);
    const child=(node,tag)=>direct(node,tag)[0];
    const text=(node,tag)=>child(node,tag).textContent;
    const sequence=child(child(child(xml.documentElement,'project'),'children'),'sequence');
    const rate=child(sequence,'rate');
    // Premiere finds a clip by its exact tick, so whole numbers all the way: a float is one off after a few hours.
    const base=BigInt(text(rate,'timebase')),perFrame=(text(rate,'ntsc')==='TRUE'?254270016000n:254016000000n)/base;
    const files=new Map();
    for(const node of xml.getElementsByTagName('file')) {
      const url=child(node,'pathurl');
      if(url&&/^file:\/\/(?:localhost)?\//.test(url.textContent))
        files.set(node.getAttribute('id'),decodeURIComponent(url.textContent.replace(/^file:\/\/(?:localhost)?/,'')));
    }
    const segments=[];
    const media=child(sequence,'media');
    for(const type of ['video','audio']){
      const element=child(media,type);
      if(!element)continue;
      direct(element,'track').forEach((track,index)=>{
        for(const clip of direct(track,'clipitem')){
          const path=files.get(child(clip,'file').getAttribute('id'));
          const start=Number(text(clip,'start')),end=Number(text(clip,'end'));
          if(path&&end>start)segments.push({path,type,index,start,end});
        }
      });
    }
    return {perFrame:Number(perFrame),tickAt:frame=>String(BigInt(frame)*perFrame),segments};
  }
  function folderCameraResults(items, summary, timeline, skipped=[]) {
    const videos=new Set(items.filter(r=>r.kind==='video').map(r=>r.path));
    const sources=new Map();
    for(const r of items)if(r.path&&(r.kind==='video'||!videos.has(r.path)))sources.set(r.path,r);
    const omitted=new Set(summary.not_carried||[]);
    const alone=new Set(summary.alone_paths||[]);
    const different=new Set(summary.different_sound_paths||[]);
    const unplaced=new Map(Object.entries(summary.unplaced_recorder_reasons||{}));
    const unknown=new Map((summary.waveform_unknown||[]).map(r=>[r.itemId,r.reason]));
    const coverage=new Map((summary.recorder_coverage||[]).map(r=>[r.path,r]));
    const candidates=(summary.candidate_diagnostics||{}).review_candidates||[];
    const reviewIds=new Set(candidates.map(x=>x.itemId));
    const missingWitness=new Set();
    for(const section of summary.candidate_diagnostics?.placementSections||[]){
      for(const pair of section.dropped||[]){
        if(pair.reason==='independent_audio_edge_missing'){
          missingWitness.add(pair.itemId);
          missingWitness.add(pair.referenceId);
        }
      }
    }
    const starts=new Map(), aligned=new Set(summary.graph_aligned_paths||[]);
    let active=[];
    for(const segment of timeline.segments.slice().sort((a,b)=>a.start-b.start)){
      const {start,type,path,end,index}=segment;
      if(type!=='video'&&videos.has(path))continue;
      if(!starts.has(path))starts.set(path,timeline.tickAt(start));
      active=active.filter(x=>x.end>start);
      if(type==='video'&&!Array.isArray(summary.graph_aligned_paths)){
        for(const other of active){
          if(other.type==='video'&&other.index!==index&&other.path!==path){
            aligned.add(path);aligned.add(other.path);
          }
        }
      }
      if(end>start)active.push(segment);
    }
    const groups=new Map();
    function add(camera,item){
      if(!groups.has(camera))groups.set(camera,{camera,total:0,aligned:0,review:0,alone:0,different:0,omitted:0,items:[]});
      const group=groups.get(camera);
      group.total++;group[item.status]++;group.items.push(item);
    }
    for(const [path,r] of sources){
      const recorder=coverage.get(path);
      const placed=starts.has(path), paired=aligned.has(path)||(recorder&&recorder.placed_seconds>0);
      const status=!placed||omitted.has(r.id)?'omitted':paired?'aligned':different.has(path)?'different':alone.has(path)?'alone':'review';
      const reason=status==='omitted'?(unplaced.get(path)||'素材未进入生成序列，请检查文件是否在线或格式受支持。'):
                   status==='different'?'同时在拍，但声音不同（多半不在一处），已按时间放好':
                   status==='aligned'?'已在生成序列中和其他机位对齐。':
                   status==='alone'?'当时没有别的机位在录，已按拍摄时间放好。':
                   missingWitness.has(r.id)?'找到相似声音，但没有另一条独立音频证据，已按顺序保留。':
                   reviewIds.has(r.id)?'找到了相似声音，但还需要你确认。':
                   unknown.get(r.id)==='silence_or_very_quiet'?'机内声音太轻，已按顺序保留。':
                   '声音不足以确认同一时刻，已按顺序保留。';
      const parent=path.split('/').slice(0,-1).join('/');
      add(parent,{name:r.name||path.split('/').pop(),status,reason,tick:starts.get(path),path});
    }
    for(const x of skipped)add('无法识别机位',{name:x.file,status:'omitted',reason:x.reason||'扫描时无法读取文件。'});
    const result=Array.from(groups.values());
    const names=result.map(g=>g.camera.split('/').pop());
    result.forEach((g,i)=>{
      if(names.indexOf(names[i])===names.lastIndexOf(names[i]))g.camera=names[i];
      g.items.sort((a,b)=>['omitted','review','different','alone','aligned'].indexOf(a.status)-['omitted','review','different','alone','aligned'].indexOf(b.status));
    });
    return result.sort((a,b)=>Number(!!(b.review+b.omitted))-Number(!!(a.review+a.omitted))||
         b.omitted-a.omitted||b.review-a.review||a.camera.localeCompare(b.camera));
  }
  // Stretches of the day. pieces: every rest of a minute or more, as the engine listed them.
  function daySections(pieces, gapMinutes, last){
    const out=[];
    for(const p of pieces||[]){
      const now=out[out.length-1];
      if(now&&p.rest<gapMinutes*60){
        now.clips+=p.clips;now.unclocked+=p.unclocked;
        if(p.first!==null){now.first=now.first===null?p.first:Math.min(now.first,p.first);now.last=now.last===null?p.last:Math.max(now.last,p.last);}
      }else out.push({start:out.length?p.startFrame:0,clips:p.clips,unclocked:p.unclocked,first:p.first,last:p.last,title:''});
    }
    out.forEach((s,i)=>{s.end=i+1<out.length?out[i+1].start:last;});
    return out;
  }
  function namedDaySections(pieces,gap,last,titles){
    if(!(gap>=1&&gap<=720))throw userError('停拍间隔须在 1 到 720 分钟之间。');
    const list=daySections(pieces,gap,last);
    if(list.length>60)throw userError('按这个间隔会分出 '+list.length+' 段，太碎了。请把停拍间隔调大。');
    for(const [frame,title] of titles){
      const section=list.find(row=>frame>=row.start&&frame<row.end);
      if(section&&!section.title)section.title=title;
    }
    return list;
  }
  function sectionTime(s, several){
    if(s.first===null)return '时间未知';
    const a=new Date(s.first*1000),b=new Date(s.last*1000),two=n=>String(n).padStart(2,'0');
    const clock=d=>two(d.getHours())+':'+two(d.getMinutes()),h=a.getHours();
    return (several?two(a.getMonth()+1)+'-'+two(a.getDate())+' ':'')+(h<6?'凌晨':h<12?'上午':h<18?'下午':'晚上')+' '+clock(a)+'–'+(several&&a.toDateString()!==b.toDateString()?two(b.getMonth()+1)+'-'+two(b.getDate())+' ':'')+clock(b);
  }
  function sectionName(list, i){
    const days=new Set(list.filter(s=>s.first!==null).flatMap(s=>[s.first,s.last]).map(t=>new Date(t*1000).toDateString()));
    const s=list[i];
    return String(i+1).padStart(2,'0')+' '+(s.title?s.title+' ':'')+sectionTime(s,days.size>1)+(s.part||'');
  }
  function folderStep({path,scanned,complete,syncing}){
    const current=complete||syncing?4:scanned?3:path?2:1;
    return {current,completed:complete?4:syncing?3:scanned?2:path?1:0,
            primary:complete?'open-sync-result':scanned?'folder-sync':path?'scan-selected':'pick-folder'};
  }
  return {userError,safeErrorText,panelError,daySections,namedDaySections,sectionTime,sectionName,folderTimeline,folderCameraResults,folderStep,MAX_ANALYSIS_ITEMS,isNotAnalyzed,summarizeExecution,ticks,compare,newDraft,check,nudge,addChapter,timeChapters,updateChapter,moveChapter,removeChapter,toggleAnalysis,pickReference,plan};
});
