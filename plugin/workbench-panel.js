(() => {
'use strict';
const M=window.TimeSyncWorkbench,R=window.TimeSyncRunner,C=window.cep,B=window.__adobe_cep__;
const $=id=>document.getElementById(id);
const status=$('work-status'), PAGE=60;
const standalone=window.TimeSyncHost?.id==='app';
const hostName=window.TimeSyncHost?.name||'Premiere';
const pinnedSolver=standalone?null:window.TimeSyncPinnedSolver;
const developmentHint='第一次使用：先在下面「引擎设置」里选择 TimeSync 目录和 Python 3。';
const categories={interview:'接亲',walkthrough:'仪式',review:'需要你确认',chapter:'自定义章节'};
const reasons={
  offline:'素材离线',unsupported:'不支持的素材',decoder_timeout:'解码超时',insufficient_audio:'可用音频过短',
  silence_or_very_quiet:'静音或电平太低',insufficient_common_audio:'公共音频不足',ambiguous_or_weak_match:'音频匹配不足或有多个候选',
  conflicting_match_or_clock_drift:'候选位置冲突或存在漂移',decoder_or_media_unavailable:'找不到解码器或素材',
  decode_or_audio_unavailable:'无法解码或没有音频',outside_batch_limit:'超过本次分析范围',not_selected:'未纳入这次分析',
  insufficient_unique_waveform_agreement:'没找到足够的独立匹配',verified_windows_too_close:'匹配过于集中',insufficient_overlap:'有效重叠不足',
  batch_decode_limit:'超过当前处理上限',explicit_reference_unavailable:'所选参照无可用音频',unsupported_speed:'变速片段需要确认',invalid_source_range:'源入出点无效',source_changed_during_decode:'分析时素材发生变化'
};
let draft=null, marked={start:'',end:''}, history=[], selected='', selectedChapter='', page=0, execution=null, generated=null, busy=false;
let config=pinnedSolver||{engine:standalone?B.getSystemPath('engine'):'/Library/Application Support/TimeSync/engine/timesync'};
if(hostName!=='Premiere') {
  for(const el of document.querySelectorAll('[data-host-text]'))
    el.textContent=el.textContent.replace('Premiere',hostName);
  $('folder-import-bar').setAttribute('aria-label',hostName+' 导入预计进度');
}
if(standalone) {
  document.body.classList.add('timesync-app');
  document.documentElement?.classList.add('timesync-app');
  for(const id of ['timeline-flow','advanced-tools']) $(id).hidden=true;
  document.querySelector('.legacy').hidden=true;
  status.textContent='';
  $('folder-sync').textContent='同步并导出';
  $('folder-import-bar').setAttribute('aria-label','导出进度');
  document.querySelector('#folder-phases [data-phase="import"]').textContent='导出';
  $('folder-review').querySelector('summary').textContent='没把握的片段';
}
const label=text=>{
  status.classList.remove('error'); status.textContent=text;
};
let diagnosticErrors=[], diagnosticReasons=[], diagnosticSummary={}, diagnosticGraphRejections={};
const error=text=>{ for(const d of [text?.diagnostic].flat()) if(d?.code) diagnosticErrors.push(d.code); diagnosticErrors=diagnosticErrors.slice(-32); status.classList.add('error'); status.textContent=M.panelError(typeof text==='string'?M.userError(text):text); };
if(!C||!C.fs||!B) {
  error('未连接 '+hostName+'。请在 '+hostName+' 的 TimeSync 扩展中打开本面板。');
  document.querySelectorAll('button').forEach(b=>b.disabled=true);
  return;
}
try {
  const skin=JSON.parse(B.getHostEnvironment()).appSkinInfo;
  const rgb=c=>`rgb(${c.red}, ${c.green}, ${c.blue})`;
  if(skin?.panelBackgroundColor?.color)
    $('folder-workflow').style.setProperty('--folder-surface',rgb(skin.panelBackgroundColor.color));
  if(skin?.systemHighlightColor?.color)
    $('folder-workflow').style.setProperty('--folder-highlight',rgb(skin.systemHighlightColor.color));
} catch(e) {}
$('export-diagnostic').onclick=()=>{
  const message=$('diagnostic-status');
  try {
    const folder=choose('选择诊断包保存位置',true);
    if(!folder){message.textContent='已取消导出。';return;}
    let host='unknown',macos='unknown';
    try {host=JSON.parse(B.getHostEnvironment()).appVersion;} catch(e) {}
    try {const f=C.fs.readFile('/System/Library/CoreServices/SystemVersion.plist');macos=/<key>ProductVersion<\/key>\s*<string>([\d.]+)/.exec(f.data)?.[1]||'unknown';} catch(e) {}
    const payload=window.TimeSyncDiagnostic.zip({version:'2.0.7',host,macos,engine:R.executable(C,config),errors:diagnosticErrors,reasons:diagnosticReasons,summary:diagnosticSummary,graph_rejections:diagnosticGraphRejections});
    const target=folder+'/TimeSync-diagnostic.zip';
    let exists=false; try {exists=C.fs.stat(target).err===0;} catch(e) {}
    if(exists){message.textContent='该位置已有 TimeSync-diagnostic.zip，请选择其他文件夹。';return;}
    const result=C.fs.writeFile(target,payload,'Base64');
    if(result.err!==0) throw Error('write');
    message.textContent='诊断包已保存：'+target+'。请自行发送给技术支持。';
  } catch(e) {message.textContent='导出失败，请检查保存位置权限后重试。';}
};
const importWaitMs=15*60*1000;
const importUncertain=hostName+' 长时间未确认导入。序列可能仍在生成。请查看 '+hostName+' 的导入窗口和项目面板中的 TimeSync 素材箱，确认结果前请勿重复同步。';
const host=(name,args,timeout=30000)=>new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(M.userError(timeout===importWaitMs?importUncertain:
    hostName+' 未在 30 秒内回传结果，请检查有没有打开的对话框',{code:'HOST_TIMEOUT'})),timeout);
  B.evalScript(name+'('+args.map(x=>JSON.stringify(x)).join(',')+')',text=>{
    clearTimeout(timer);
    try {
      const p=JSON.parse(text);
      if(!p||!p.ok) reject(M.userError(hostName==='Premiere'&&p&&p.publicMessage||hostName+' 返回了错误',p?.diagnostic||{code:'HOST_ERROR'}));
      else resolve(p);
    } catch(e) {reject(M.userError('无法读到新工作台的宿主响应，请确认面板和宿主脚本来自同一版本',{code:'HOST_RESPONSE'}));}
  });
});
const read=scope=>host('timeSyncWorkbenchReadV3',[scope]);
const etaKey='timesync.folder.rate.v2';   // v1 rates were learned from the old engine
let lastEstimatedFolderJob=null;
function etaText(seconds) {
  if(!Number.isFinite(seconds))return '计算中';
  if(seconds<55)return '约 '+Math.max(5,Math.ceil(seconds/5)*5)+' 秒';
  return '约 '+Math.max(1,Math.round(seconds/60))+' 分钟';
}
function setEta(line, elapsed, seconds) {
  const estimate=document.createElement('span');
  estimate.textContent='预计总剩余 '+etaText(seconds);
  if(elapsed){
    const clock=document.createElement('span');
    clock.textContent=elapsed;
    line.replaceChildren(clock,estimate);
  } else line.replaceChildren(estimate);
  line.setAttribute('data-eta-seconds',String(seconds));
}
function folderEstimate(plan, fileCount, projectPath, inProject) {
  // Media already in the project only needs its new sequence built.
  const importRate=inProject?'relink':'import', importPrior=inProject?.03:.11;
  const sourceKey=JSON.stringify([projectPath,plan.fileStamps,plan.firstSection,plan.segmentAnchors]);
  const repeat=Boolean(projectPath&&lastEstimatedFolderJob===sourceKey);
  const audioMinutes=Math.max(1,plan.source.items
    .filter(item=>item.kind==='audio'||item.kind==='media')
    .reduce((seconds,item)=>seconds+Math.max(0,(Number(item.outPoint)-Number(item.inPoint))||0)/254016000000,0)/60);
  const files=Math.max(1,Number(fileCount)||plan.source.items.length);
  let rates={};
  try {rates=JSON.parse(window.localStorage.getItem(etaKey)||'{}')||{};} catch(e) {}
  const blend=(stored,observed)=>Number.isFinite(stored)?stored*.65+observed*.35:observed;
  function persist() {
    try {window.localStorage.setItem(etaKey,JSON.stringify(rates));} catch(e) {}
  }
  return {
    analysis(row,elapsed){
      if(row?.stage==='cache'||row?.stage==='xml'&&row.done===row.total)return 0;
      const prior=repeat&&!row?3:audioMinutes*(rates.audio||.065)+files*(rates.probe||.003);
      const remaining=Math.max(prior*.05,prior-elapsed);
      if(!Number.isFinite(row?.job_remaining_seconds)||row.stage!=='audio')return remaining;
      const weight=row.total?Math.min(.85,row.done/row.total):0;
      return remaining*(1-weight)+row.job_remaining_seconds*weight;
    },
    import(elapsed,done=0){
      const fraction=Math.max(0,1-done/files);
      if(repeat)return Math.max(1,fraction*(rates.warmImport||15)-elapsed);
      const typical=files*(rates[importRate]||importPrior);
      const slow=typical*2.5;
      // The XML import call is opaque. As it outlasts the typical case, give
      // more weight to the slower observed regime without inventing media counts.
      const slowWeight=Math.min(1,.08+.92*(elapsed/(typical*.9))**6);
      const remaining=(1-slowWeight)*Math.max(0,typical-elapsed)+
        slowWeight*Math.max(0,slow-elapsed);
      return Math.max(1,fraction*remaining);
    },
    learnedAnalysis(row){
      if(!row||row.stage!=='xml'||row.done!==row.total)return;
      rates.audio=blend(rates.audio,Math.max(.01,row.elapsed-files*(rates.probe||.003))/audioMinutes);
      persist();
    },
    learnedImport(seconds){
      if(repeat)rates.warmImport=blend(rates.warmImport,seconds);
      else rates[importRate]=blend(rates[importRate],Math.min(seconds/files,(rates[importRate]||importPrior)*1.4));
      if(projectPath)lastEstimatedFolderJob=sourceKey;
      persist();
    }
  };
}
async function importHereAndWait(s,xml,n,first,estimate,fileCount){
  const started=Date.now(), progress=$('folder-progress'), cancel=$('folder-cancel');
  let stage='正在导入到 '+hostName;
  const importBar=$('folder-import-bar');
  let estimatedProgress=0;const base=progressFloor;
  const paint=()=>{
    const seconds=Math.floor((Date.now()-started)/1000);
    $('folder-progress-stage').textContent=stage+(fileCount?' · '+fileCount+' 个素材':'');
    const spent=jobStarted?Math.floor((Date.now()-jobStarted)/1000):seconds;
    const elapsed='已用 '+Math.floor(spent/60)+' 分 '+spent%60+' 秒';
    if(estimate)setEta($('folder-progress-time'),elapsed,estimate.import(seconds));
    else $('folder-progress-time').textContent=elapsed;
    if(fileCount&&estimate){
      const remaining=estimate.import(seconds);
      estimatedProgress=Math.min(.95,Math.max(estimatedProgress,seconds/(seconds+remaining)));
      importBar.value=estimatedProgress;
      setFolderProgress(base+(1-base)*estimatedProgress);
      $('folder-percent').title='预计导入进度';
    }
  };
  label('正在导入到 '+hostName+'，请稍候。');
  progress.hidden=false;cancel.hidden=true;
  $('folder-progress-bar').removeAttribute('value');
  progress.dataset.phase='import';picture.importing();showPhase('import');
  importBar.hidden=!fileCount||!estimate;
  $('folder-progress-file').textContent='';
  paint();
  const ticker=setInterval(paint,1000);
  try {
    let report=await (first?first():host('timeSyncWorkspaceImportHere',
      [s.scope,s.project.path,s.project.documentId,s.sequenceId,s.stamp,xml,n],importWaitMs));
    let lastCount=0,lastChange=Date.now();
    while(report.pending){
      if(report.verified>lastCount){lastCount=report.verified;lastChange=Date.now();}
      stage=report.expected?'正在导入到 '+hostName+'：已登记 '+lastCount+' / '+report.expected+' 条序列':hostName+' 正在登记同步序列';
      paint();
      if(Date.now()-lastChange>=importWaitMs)throw M.userError(importUncertain);
      await new Promise(resolve=>setTimeout(resolve,800));
      report=await host('timeSyncWorkspaceFinishImport',[s.project.path,s.project.documentId,report.ticket,false],importWaitMs);
    }
    if(report.openPending){
      stage='正在打开同步序列';paint();
      const opening=Date.now(), ticket=report.ticket;
      while(report.openPending){
        await new Promise(resolve=>setTimeout(resolve,300));
        const elapsed=Date.now()-opening;
        report=await host('timeSyncWorkspaceCheckOpen',[s.project.path,s.project.documentId,ticket,elapsed>=1200,elapsed>=4000],importWaitMs);
      }
    }
    // No synced sequence is finished before its footage carries the owner's colour again.
    stage='正在接回原素材与色彩空间';paint();
    report.media=await keepMedia([s.project.path,s.project.documentId,s.scope==='timeline'?s.sequenceId:'',report.bin]);
    if(estimate)estimate.learnedImport((Date.now()-started)/1000);
    return report;
  } finally {
    clearInterval(ticker);
    progress.hidden=true;importBar.hidden=true;
    delete progress.dataset.phase;
  }
}
async function keepMedia(args){
  const long=20*60*1000;let media;
  try {media=await host('timeSyncWorkspaceKeepMedia',args,long);}
  catch(e) {return {failed:true,problems:[],diagnostics:[e.diagnostic||{code:'MEDIA_ERROR'}]};}
  if(media.temp){
    // Premiere is still taking in the footage changes. With the long sequence on screen that takes minutes and
    // nothing answers meanwhile, so bring it back only once Premiere answers at once, twice in a row.
    try {
      for(let calm=0;calm<2;){
        const asked=Date.now();await host('timeSyncFolderTarget',[],long);
        calm=Date.now()-asked<300?calm+1:0;
        if(calm<2)await new Promise(resolve=>setTimeout(resolve,300));
      }
    } catch(e) {}
    try {await host('timeSyncWorkspaceMediaDone',[args[0],args[1],media.temp,media.front],importWaitMs);}
    catch(e) {(media.problems=media.problems||[]).push('打开同步序列'); (media.diagnostics=media.diagnostics||[]).push(e.diagnostic||{code:'MEDIA_REOPEN'});}
  }
  return media;
}
function mediaNote(media){
  if(!media)return '';
  if(media.failed)return '素材色彩空间没有接回，请先不要调色。';
  const bad=[...new Set(media.problems||[])];
  if(bad.length)return bad.length+' 项没有接回原素材的色彩设置，请先检查再调色。';
  if(!media.unverifiedColors&&media.diagnostics?.length)return '部分宿主步骤未完成，请检查同步结果。';
  return media.unverifiedColors?'Premiere 未提供部分素材的色彩信息，请检查后再调色。':'';
}
function completed(media,text,sections) {
  const warnings=[mediaNote(media),sections?.publicMessage].filter(Boolean);
  if(warnings.length){error(M.userError(warnings.join(' '),[...(media?.diagnostics||[]),sections?.diagnostic].flat()));return;}
  label(text);
}
let progressFloor=0, jobStarted=0;
// One cancel for the whole job: pressed between two steps, or as one ends, it still counts.
let jobCancel={requested:false};
const cancelledText=standalone?'已取消。':'已取消，未导入任何结果。';
const newJob=()=>{progressFloor=0;jobStarted=Date.now();jobCancel={requested:false};$('folder-cancel').disabled=false;};
const stopIfCancelled=()=>{if(jobCancel.requested)throw M.userError(cancelledText);};
$('folder-cancel').onclick=()=>{jobCancel.requested=true;$('folder-cancel').disabled=true;
  $('folder-progress-stage').textContent='正在取消…';};
function setFolderProgress(fraction){
  // One bar for the whole job: it never jumps back between its steps.
  progressFloor=Math.max(progressFloor,Number.isFinite(fraction)?Math.max(0,Math.min(1,fraction)):0);
  $('folder-percent').textContent=Math.floor(progressFloor*100)+'%';
  $('folder-meter').style.setProperty('--progress',progressFloor*100+'%');
}
const picture=window.TimeSyncStage?window.TimeSyncStage.create({scope:$('folder-scope'),map:$('folder-map'),
    names:$('folder-track-names'),tip:$('folder-map-tip')}):
  {begin(){},feed(){},finish(){},wake(){},importing(){},done(){},clear(){},stats:()=>({mode:'idle'})};
function showPhase(now){
  const order=['read','clocks','lock','import'],at=order.indexOf(now);
  document.querySelectorAll('#folder-phases li').forEach((li,i)=>{
    li.dataset.done=String(i<at);li.setAttribute('aria-current',i===at?'step':'false');
  });
}

function revealTotal(node,count){
  node.textContent=String(count);
  if(typeof node.animate!=='function'||window.matchMedia('(prefers-reduced-motion: reduce)').matches)return;
  node.animate([{transform:'translateY(.34em)',opacity:0},{transform:'translateY(0)',opacity:1}],
    {duration:280,easing:'ease-out'});
}

function displayPath(path) {
  return folderTarget?.windows&&typeof path==='string'
    ?path.replaceAll('\\','/').replace(/^\/([a-z]:)/i,'$1')
    :path;
}
function displayPlan(plan) {
  if(!folderTarget?.windows)return plan;
  return {...plan,source:{...plan.source,
    items:plan.source.items.map(item=>({...item,path:displayPath(item.path)}))}};
}
function displaySummary(summary) {
  if(!folderTarget?.windows)return summary;
  const normalized={...summary};
  for(const key of ['alone_paths','different_sound_paths','graph_aligned_paths','review_label_paths','disconnected_component_paths']){
    if(Array.isArray(summary[key]))normalized[key]=summary[key].map(displayPath);
  }
  if(Array.isArray(summary.recorder_coverage)){
    normalized.recorder_coverage=summary.recorder_coverage.map(row=>({...row,path:displayPath(row.path)}));
  }
  if(summary.unplaced_recorder_reasons)normalized.unplaced_recorder_reasons=Object.fromEntries(
    Object.entries(summary.unplaced_recorder_reasons).map(([path,reason])=>[displayPath(path),reason]));
  return normalized;
}
function renderFolderTracks(plan,timeline,summary){
  $('folder-tracks').hidden=false;
  const tip=$('folder-map-tip');tip.textContent=tip.dataset.rest='';
  const sources=new Map();
  for(const item of plan.source.items)
    if(!sources.has(item.path)||item.kind!=='audio')sources.set(item.path,item);
  const home=path=>path.split('/').slice(0,-1).join('/');
  const cameras=[...new Set([...sources.keys()].map(home))];
  const names=cameras.map(path=>path.split('/').pop());
  const file=path=>path.split('/').pop();
  if(!timeline){
    const ends=new Map();
    picture.begin({cameras:names,clips:[...sources].map(([path,item])=>{
      const cam=cameras.indexOf(home(path)),start=ends.get(cam)||0;
      const len=Math.max(1,(Number(item.outPoint)-Number(item.inPoint))/254016000000||1);
      ends.set(cam,start+len);
      return {cam,start,len,name:file(path),audio:item.kind==='audio'};
    })});
    return;
  }
  const review=new Set(summary.review_label_paths||[]),alone=new Set(summary.alone_paths||[]);
  const different=new Set(summary.different_sound_paths||[]);
  const second=254016000000/timeline.perFrame;
  picture.finish({cameras:names,clips:timeline.segments.filter(part=>sources.get(part.path)?.kind===part.type).map(part=>({
    cam:cameras.indexOf(home(part.path)),start:part.start/second,len:(part.end-part.start)/second,
    name:file(part.path),audio:part.type==='audio',path:part.path,tick:timeline.tickAt(part.start),
    state:different.has(part.path)?'different':alone.has(part.path)?'alone':!review.has(part.path)?'aligned':'review'}))});
}
function addButton(parent, caption, action) {
  const b=document.createElement('button');b.type='button';b.textContent=caption;b.addEventListener('click',()=>action());parent.appendChild(b);return b;
}
function work(action) {
  return async function(...args) {
    if(busy) return;
    busy=true; markBusy(true);
    try { await action(...args); } catch(e) { error(e); }
    finally { busy=false;markBusy(false);render(); }
  };
}
function markBusy(value) {
  for(const id of ['pick-folder','quick-sync','rescan','folder-sync','suggest-chapters','rerun-chapters','apply-chapters','add-anchor','add-anchor-camera','open-sync-result','order-shoot-time','sync-timeline','sync-project','scope-timeline','scope-project','mark-in','mark-out','use-pr-range','add-chapter','jump-clip','pick-repo','pick-python','run-again','load-result','export-plan','undo','edit-chapter','nudge-left','nudge-right','include-item','use-reference','reset-analysis','export-chapters','export-sync','import-review','day-recut','next-review','restore-check','restore-apply'])
    $(id).disabled=value;
}
function fmt(t) {
  if(!/^-?\d+$/.test(t||'')) return '—';
  const negative=t[0]==='-';
  const n=Math.round(Math.abs(Number(t))/254016000);
  const parts=[Math.floor(n/3600000),Math.floor(n/60000)%60,Math.floor(n/1000)%60];
  return (negative?'−':'')+parts.map(v=>String(v).padStart(2,'0')).join(':')+'.'+String(n%1000).padStart(3,'0');
}
function filePath(input) {
  const raw=Array.isArray(input)?input[0]:input;
  return R.safePath(raw)?raw:'';
}
function choose(title,dir,types=[]) {
  const r=C.fs.showOpenDialog(false,dir,title,'',types);
  if(r.err) throw M.userError('未能打开 Finder 选择框');
  return filePath(r.data);
}
function renderTools() {
  const ready=R.executable(C,config);
  $('solver-status').textContent=ready
    ? '引擎已配置。每次最多分析 '+M.MAX_ANALYSIS_ITEMS+' 项。'
    : config.engine?R.ENGINE_MISSING:'未配置。选好 TimeSync 目录和 Python 3 后就能同步。';
  $('run-again').disabled=busy||!ready||!draft||!draft.snapshot.items.length;
  $('sync-timeline').disabled=$('sync-project').disabled=busy||!ready;$('order-shoot-time').disabled=busy||!ready||!anchorDraft||!anchorDraft.list.length;
  $('folder-sync').disabled=busy||!ready||!folderScan;
}
function updated(next) {
  if(next===draft) return;
  history.push(draft);
  if(history.length>80)history.shift();
  if(draft.analysisItemIds!==next.analysisItemIds||draft.referenceId!==next.referenceId) execution=null;
  draft=next;generated=null;
}
function stopDiscard() {
  return draft && history.length && !window.confirm('读取新范围会放弃尚未保存的这份面板草稿。继续？');
}
function resultLabel(ex) {
  const totals=M.summarizeExecution(ex);
  const anchor=totals.reference?'1 项参照':'无可用参照';
  return [anchor,totals.matched+' 项波形候选',totals.pending+' 项待核',
    totals.notAnalyzed+' 项未分析'].join('，')+'。未改写 '+hostName+'。';
}
function appDataDir() {
  return decodeURI(B.getSystemPath('userData')).replace(/^file:\/\//,'').replace(/\/$/,'')+'/TimeSync-Workbench';
}
async function startAnalysis(continueDraft) {
  if(!R.executable(C,config)||!draft.snapshot.items.length) return;
  const pre=draft, now=continueDraft?await read(pre.snapshot.scope):pre.snapshot;
  const plan=M.plan(pre,now);
  const target=appDataDir();
  execution=null;generated=null;render();
  label('正在本机计算波形候选。不会移动时间线。');
  const out=await R.launch(C,config,target,plan);
  M.check(pre,await read(pre.snapshot.scope));
  execution=out.execution;generated=null;
  diagnosticSummary={overlaps:(execution.matches||[]).length,review:(execution.unknown||[]).length};
  diagnosticGraphRejections={};
  diagnosticReasons=(execution.unknown||[]).map(x=>x.reason).filter(Boolean).slice(0,10000);
  label(resultLabel(execution));
}
function loadScope(scope, outputHere=false) {
  return work(async()=>{
    if(stopDiscard()) return;
    label(scope==='timeline'?'正在读取当前时间线…':'正在读取当前项目的素材箱…');
    const data=await read(scope);
    draft=M.newDraft(data);marked={start:'',end:''};history=[];selected='';selectedChapter='';page=0;execution=null;generated=null;
    $('filter-media').value='';
    if(!data.items.length) {
      label((scope==='timeline'?'该时间线没有可读取的片段':'当前项目没有可读取的本机媒体')+'。没有生成序列。');
      return;
    }
    if(R.executable(C,config)) {
      render();await startAnalysis(false);
      if(outputHere && execution && execution.matches.length) await importHere();
    }
    else label('已读取 '+data.items.length+' 项。尚未对齐；可先手动分段或保存草稿。');
  });
}
async function importHere() {
  const plan=M.plan(draft,await read(draft.snapshot.scope));
  if(!plan.source.stamp) throw M.userError('当前工作台宿主未更新；没有导入。');
  const dir=appDataDir();
  label('正在生成新同步序列。原时间线不动。');
  const output=await R.exportXML(C,config,dir,dir,{...plan,execution},'sync',{outputHere:true});
  M.check(draft,await read(plan.source.scope));
  const source=plan.source;
  const report=await importHereAndWait(source,output.xml,0);
  const placed=output.summary.matched_input_count;
  const skipped=Array.isArray(output.summary.not_carried)?output.summary.not_carried.length:0;
  const independent=output.summary.independent_source_count;
  label((skipped?'部分候选，':'')+'已新增待复核序列「'+report.main+'」'+(report.opened?'':'（请在项目面板打开）')+
    '。'+(independent?independent+' 个独立文件参与；':'')+placed+' 个片段按波形候选放入，'+skipped+
    ' 个未放入。原时间线不动，工程未自动保存。');
}
function itemLabel(item) {
  const tag=item.kind==='audio'?'A'+(item.track+1):item.kind==='video'?'V'+(item.track+1):'';
  const match=execution&&execution.matches.find(x=>x.itemId===item.id);
  const reference=execution&&execution.anchorId===item.id;
  const requested=(draft.analysisItemIds||[]).includes(item.id);
  const outcome=execution&&execution.unknown.find(x=>x.itemId===item.id);
  const notAnalyzed=!execution||(outcome&&M.isNotAnalyzed(outcome.reason));
  const where=item.status==='offline'?'离线':item.status==='unsupported'?'不支持':
    reference?'参照':match?'波形候选':notAnalyzed?'未分析':'待核';
  const shift=draft.offsets[item.id]||0;
  return [tag,item.name||'（未命名）',where,requested?'本批':'',shift?(shift>0?'+':'')+shift+'帧':''].filter(Boolean).join(' · ');
}
function renderMaterials() {
  const q=$('filter-media').value.trim().toLowerCase();
  const items=draft.snapshot.items.filter(i=>!q||(itemLabel(i)+' '+i.path).toLowerCase().includes(q));
  const last=Math.max(0,Math.ceil(items.length/PAGE)-1);page=Math.min(page,last);
  const menu=$('items');menu.textContent='';
  for(const i of items.slice(page*PAGE,(page+1)*PAGE)) {
    const opt=document.createElement('option');opt.value=i.id;opt.textContent=itemLabel(i);menu.appendChild(opt);
  }
  if([...menu.options].some(o=>o.value===selected)) menu.value=selected;
  else {menu.selectedIndex=menu.options.length?0:-1;selected=menu.value;}
  $('page-status').textContent=items.length?(page+1)+' / '+(last+1)+' 页':'无匹配项';
  $('prev-page').disabled=busy||page===0;$('next-page').disabled=busy||page===last;
  renderSelection();
}
function renderSelection() {
  const i=draft.snapshot.items.find(x=>x.id===selected);
  const match=i&&execution&&execution.matches.find(x=>x.itemId===i.id);
  const unknown=i&&execution&&execution.unknown.find(x=>x.itemId===i.id);
  const shift=i?(draft.offsets[i.id]||0):0;
  $('selection-info').textContent=!i?'没有选中片段':
    [itemLabel(i),i.start?'时间线 '+fmt(i.start)+' 至 '+fmt(i.end):'',
     match?'候选相对起点 '+fmt(match.relativeStartTicks)+'，置信得分 '+match.score.toFixed(2):'',
     match&&match.bridgeId?'经外录对齐：'+(draft.snapshot.items.find(x=>x.id===match.bridgeId)||{}).name:'',
     unknown?(reasons[unknown.reason]||'未确认，需复核'):'',
     shift?'手动偏移只保存在草稿':''].filter(Boolean).join('｜');
  $('jump-clip').disabled=busy||!i||!i.start||!/^\d+$/.test(i.start);
  $('include-item').textContent=i&&(draft.analysisItemIds||[]).includes(i.id)?'移出本批':'选入本批';
  $('include-item').disabled=$('use-reference').disabled=busy||!i||i.status!=='pending';
  $('reset-analysis').disabled=busy||(!draft.analysisItemIds&&!draft.referenceId);
  $('nudge-left').disabled=$('nudge-right').disabled=busy||!i||i.status!=='pending'||draft.snapshot.scope!=='timeline';
}
function renderChapters() {
  $('marked-range').textContent='入点 '+fmt(marked.start)+'　出点 '+fmt(marked.end);
  $('edit-chapter').disabled=busy||!selectedChapter;
  const list=$('chapters');list.textContent='';
  draft.chapters.forEach((c,index)=>{
    const li=document.createElement('li'), title=document.createElement('div'), row=document.createElement('div');
    title.textContent=c.title+' · '+categories[c.category]+' · '+fmt(c.inPoint)+' 至 '+fmt(c.outPoint);
    li.appendChild(title);row.className='row';li.appendChild(row);
    const button=(s,f)=>addButton(row,s,f);
    button('改名 / 分类',()=>{selectedChapter=c.id;$('chapter-name').value=c.title;$('chapter-category').value=c.category;$('chapter-name').focus();renderChapters();}).disabled=busy;
    button('定位',work(()=>jump(c.inPoint))).disabled=busy;
    button('上移',()=>{updated(M.moveChapter(draft,c.id,-1));renderChapters();}).disabled=busy||index===0;
    button('下移',()=>{updated(M.moveChapter(draft,c.id,1));renderChapters();}).disabled=busy||index===draft.chapters.length-1;
    button('移出草稿',()=>{updated(M.removeChapter(draft,c.id));if(selectedChapter===c.id)selectedChapter='';renderChapters();}).disabled=busy;
    list.appendChild(li);
  });
}
function render() {
  renderTools();$('workspace').hidden=!draft;
  $('apply-chapters').disabled=true;
  if(!draft) return;
  const d=draft.snapshot,isTimeline=d.scope==='timeline';
  $('context').textContent=d.project.name+(isTimeline?' / '+d.sequenceName:' / 项目素材箱');
  $('material-count').textContent=d.items.length+' 项'+(d.skipped?' · '+d.skipped+' 非本机媒体项已略过':'');
  for(const id of ['chapter-controls','timeline-controls','manual-note']) $(id).hidden=!isTimeline;
  $('undo').disabled=busy||!history.length;
  const specified=draft.referenceId&&d.items.find(i=>i.id===draft.referenceId);
  $('analysis-selection').textContent=(draft.analysisItemIds?'手选 '+draft.analysisItemIds.length+' 项':'自动最多尝试 '+M.MAX_ANALYSIS_ITEMS+' 项')+(specified?'｜指定参照：'+specified.name:'｜自动选参照');
  $('export-chapters').disabled=$('apply-chapters').disabled=busy||!isTimeline||!draft.chapters.length||!R.executable(C,config);
  $('export-sync').disabled=busy||!R.executable(C,config)||!(execution&&execution.matches.length);
  $('import-review').disabled=busy||!generated;
  $('add-chapter').disabled=busy||!marked.start||!marked.end;
  renderMaterials();renderChapters();
}
const suggestChapters=work(async()=>{
  const data=await read('timeline');
  let canReplace=false;
  if(draft) {try{M.check(draft,data);canReplace=true;}catch(e){}}
  if(canReplace&&draft.chapters.length&&!window.confirm('重新分段会替换这一份分段草稿。继续？')) return;
  if(!canReplace&&stopDiscard())return;
  const result=M.timeChapters(canReplace?draft:M.newDraft(data),data,Number($('suggest-gap').value));
  if(canReplace) updated(result.draft);
  else {
    draft=result.draft;marked={start:'',end:''};history=[];selected='';selectedChapter='';page=0;
    execution=null;generated=null;$('filter-media').value='';
  }
  selectedChapter='';
  label('按'+(result.usesPicture?'画面':'声音')+'空档建议 '+draft.chapters.length+' 段。'+
    (result.outsideAudio?'另有 '+result.outsideAudio+' 项独立音频在画面范围外，仍留在原序列。':'')+
    '请核对分界及段名；没有改原序列。');
});
$('suggest-chapters').onclick=$('rerun-chapters').onclick=suggestChapters;
$('apply-chapters').onclick=work(async()=>{
  if(!draft||!draft.chapters.length||draft.snapshot.scope!=='timeline')throw M.userError('请先建立分段草稿。');
  const plan=M.plan(draft,await read('timeline'));
  if(!plan.source.stamp) throw M.userError('当前工作台宿主未更新；没有导入。');
  const dir=appDataDir();
  label('正在生成分段和总序列，原时间线不动。');
  const output=await R.exportXML(C,config,dir,dir,plan,'chapters',{outputHere:true});
  const n=output.summary.chapters.length;
  if(n!==plan.chapters.length) throw M.userError('分段缺少可导入素材，未导入。');
  M.check(draft,await read('timeline'));
  const s=plan.source;
  const report=await importHereAndWait(s,output.xml,n);
  const skipped=output.summary.not_carried.length;
  completed(report.media,'已新增 '+n+' 条分段序列和「'+report.main+'」'+(report.opened?'':'（请在项目面板打开）')+
    '。'+(skipped?skipped+' 个片段未带入，保留在原序列。':'')+'原时间线不动，工程未自动保存。');
});
const changeRange=part=>work(async()=>{
  const data=await read('timeline');M.check(draft,data);
  if(part==='range') marked={start:M.ticks(data.range.inPoint),end:M.ticks(data.range.outPoint)};
  else marked={...marked,[part]:M.ticks(data.range.playhead)};
  renderChapters();
});
async function jump(tick) {
  const d=draft.snapshot;
  await host('timeSyncWorkspaceJump',[d.project.path,d.project.documentId,d.sequenceId,tick]);
  label('已定位 '+fmt(tick)+'。没有修改剪辑。');
}
let anchorDraft=null, lastSyncResult=null, folderScan=null, folderPath='', folderTarget=null;
function renderAnchors(){
  const data=anchorDraft;
  $('anchor-list').textContent='';
  if(!data)return;
  data.list.forEach((entry,j)=>{
    const li=document.createElement('li');
    li.textContent=entry.title+' · '+entry.labels.join(' / ');
    addButton(li,'删除',()=>{data.list.splice(j,1);renderAnchors();});
    $('anchor-list').appendChild(li);
  });
}
function addSectionAnchor(extra){
  return work(async()=>{
    const source=await read('timeline');
    const current=await host('timeSyncWorkspaceSelectedVideo',[]);
    if(current.sequenceId!==source.sequenceId)throw M.userError('序列已经切换，请重新选择画面。');
    const r=source.items.find(i=>i.id===current.id);
    if(!anchorDraft||anchorDraft.stamp!==source.stamp)anchorDraft={stamp:source.stamp,list:[]};
    if(!r||r.kind!=='video'||r.status!=='pending')throw M.userError('请选择在线的画面片段。');
    const li=anchorDraft.list;
    if(extra){
      if(!li.length)throw M.userError('还没有段首。');
      if(li[li.length-1].starts.includes(r.id))throw M.userError('这条已经是本段段落起点。');
      li[li.length-1].starts.push(r.id);li[li.length-1].labels.push(r.name);
    }else{
      const title=$('new-anchor-title').value.trim();
      if(!title)throw M.userError('填一下从这条素材开始的段名。');
      if(li.length>=40)throw M.userError('一次最多设 40 个分界。');
      li.push({title,starts:[r.id],labels:[r.name]});$('new-anchor-title').value='';
    }
    renderAnchors();label('已标出段落边界，原序列不动。');
  });
}
$('add-anchor').onclick=addSectionAnchor(false);$('add-anchor-camera').onclick=addSectionAnchor(true);
const runSimpleSync=useAnchors=>work(async()=>{
  if(stopDiscard())return;
  const s=await read('timeline');
  if(!s.stamp)throw M.userError('未读到当前序列，没导入。');
  if(useAnchors&&anchorDraft&&anchorDraft.list.length&&anchorDraft.stamp!==s.stamp)
    throw M.userError('源序列已变。请删除旧段落起点，重新在当前序列标。');
  const pre=M.newDraft(s),plan=M.plan(pre,s),dir=appDataDir();
  label(useAnchors ? '正在按段落起点分段并核对声音。' : '正在按机位分轨并核对声音。');
  const segmentAnchors=useAnchors&&anchorDraft ? anchorDraft.list.map(({title,starts})=>({title,starts})) : [];
  if(useAnchors&&!segmentAnchors.length)throw M.userError('先添加至少一个段落起点。');
  // Same in-progress screen as the folder sync: ring, tracks lighting up, cancel.
  const view={source:{items:plan.source.items.filter(item=>item.path)}};
  timelineJob=true;folderSyncing=true;resetFolderResult();renderFolderFlow();
  newJob();renderFolderTracks(view,null,null);
  const paths=new Set(view.source.items.map(item=>item.path)),estimate=folderEstimate(view,paths.size,'',true);
  let file;
  try {
    file=await withFolderProgress(options=>R.exportXML(C,config,dir,dir,
      {...plan,segmentAnchors,firstSection:$('first-anchor-title').value.trim()},useAnchors?'chronology':'sync',
      {outputHere:true,...options}),{deadlineMs:20*60*1000,timelineSync:true,fileCount:plan.source.items.length});
    M.check(pre,await read('timeline'));stopIfCancelled();
  } catch(e) {folderSyncing=false;timelineJob=false;renderFolderFlow();throw e;}
  const n=useAnchors?file.summary.chapters.length:0;
  let report;
  renderFolderTracks(view,resultTimeline(file.xml),file.summary);
  try { report=await importHereAndWait(s,file.xml,n,null,estimate,paths.size); }
  catch(e) {folderSyncing=false;timelineJob=false;renderFolderFlow();throw e;}
  folderSyncing=false;
  lastSyncResult={...s.project,id:report.sequenceId};$('open-sync-result').hidden=false;$('simple-sections').hidden=false;
  folderComplete=true;renderFolderFlow();
  const timeline=resultTimeline(file.xml);
  renderFolderTracks(view,timeline,file.summary);
  renderCameraResults(view,{...file.summary,not_carried:(file.summary.not_carried||[]).map(x=>x.itemId||x)},timeline,[]);
  if(!useAnchors){
    // Nothing matched: a copy without a single aligned clip must not replace the owner's sequence.
    let place=null;
    if((file.summary.graph_aligned_paths||[]).length||file.summary.overlaps>0)
      try {place=await host('timeSyncWorkspaceTakePlace',[s.project.path,s.project.documentId,s.sequenceId,report.sequenceId,report.bin]);} catch(e) {}
    const cut=await startSections(s.project,report.sequenceId,file.summary.sections,timeline);
    completed(report.media,(place?'「'+place.name+'」已经是同步好的版本'+(report.opened?'，现在打开的就是它':'，请在项目面板双击打开')+'。同步前的留作备份：「'+place.backup+'」。'
        :(report.opened?'已打开同步结果「':'已生成但未自动打开「')+report.main+'」，在素材箱「'+report.bin+'」里。')+
      (typeof cut==='string'?cut:'')+file.summary.overlaps+' 对波形已核；'+($('folder-camera-results').dataset.review||file.summary.review_count)+' 个待核片段按拍摄先后排好并标橙。'+
      (file.summary.not_carried.length?'另有 '+file.summary.not_carried.length+' 段离线或格式不支持，仍留在原序列。':''),cut);
    return;
  }
  completed(report.media,(report.opened?'已打开同步结果「':'已生成但未自动打开「')+report.main+'」。'+(n?n+' 条分段；':'')+(file.summary.camera_tracks||0)+' 条机位轨，'+file.summary.overlaps+' 处波形已核'+(file.summary.recorder_groups?'（独立录音 '+(file.summary.recorder_overlaps||0)+' 处）':'')+'；其余按顺序保留。'+
      (file.summary.recorder_frames_original_only>0?'外录只放入已对齐部分，完整录音仍在原序列。':'')+
      (file.summary.used_sequence_rule?'没指定机位分界的片段沿用输入序列位置。':'')+
      (file.summary.not_carried.length?'另有 '+file.summary.not_carried.length+' 段离线或格式不支持，仍留在原序列。':''));
});
$('order-shoot-time').onclick=runSimpleSync(true);
$('sync-timeline').onclick=runSimpleSync(false);
$('open-sync-result').onclick=work(async()=>{
  if(!lastSyncResult)return;
  const z=lastSyncResult;const r=await host('timeSyncWorkspaceOpenResult',[z.path,z.documentId,z.id]);
  label(r.opened?'已打开「'+r.name+'」。':'已请求打开「'+r.name+'」，请看时间轴是否已切换。');
});
$('sync-project').onclick=loadScope('project',true);
$('scope-timeline').onclick=loadScope('timeline');
$('scope-project').onclick=loadScope('project');
$('pick-repo').onclick=work(async()=>{
  const path=choose('选择现有 TimeSync 项目目录',true);
  if(!path)return;
  if(C.fs.stat(path+'/engine/manual_sync.py').err!==0)throw M.userError('这个目录里没有 TimeSync 的 engine/manual_sync.py');
  config={...config,repo:path};
});
$('pick-python').onclick=work(async()=>{
  const path=choose('选择本机 python3 可执行文件',false);
  if(!path)return;
  if(!/\/python3(?:\.\d+)?$/.test(path))throw M.userError('请选择 python3 或 python3.x 可执行文件');
  config={...config,python:path};
});
$('items').onchange=()=>{selected=$('items').value;renderSelection();};
$('filter-media').oninput=()=>{page=0;renderMaterials();};
$('prev-page').onclick=()=>{page--;renderMaterials();};
$('next-page').onclick=()=>{page++;renderMaterials();};
$('jump-clip').onclick=work(()=>jump(draft.snapshot.items.find(x=>x.id===selected).start));
$('nudge-left').onclick=work(()=>{updated(M.nudge(draft,selected,-1));label('草稿已记录 −1 帧，原时间线未改。');});
$('nudge-right').onclick=work(()=>{updated(M.nudge(draft,selected,1));label('草稿已记录 +1 帧，原时间线未改。');});
$('mark-in').onclick=changeRange('start');
$('mark-out').onclick=changeRange('end');
$('use-pr-range').onclick=changeRange('range');
$('add-chapter').onclick=work(async()=>{
  const now=await read('timeline');
  updated(M.addChapter(draft,now,$('chapter-name').value,$('chapter-category').value,marked.start,marked.end));
  $('chapter-name').value='';marked={start:'',end:''};
  label('已加入分段草稿。是否有录音不影响保留该段。');
});
$('edit-chapter').onclick=work(()=>{
  updated(M.updateChapter(draft,selectedChapter,$('chapter-name').value,$('chapter-category').value));
  selectedChapter='';$('chapter-name').value='';label('已更新分段草稿。');
});
$('run-again').onclick=work(()=>startAnalysis(true));
$('include-item').onclick=work(()=>{updated(M.toggleAnalysis(draft,selected));label('已改本次分析范围。点「分析这份草稿」复算。');});
$('use-reference').onclick=work(()=>{updated(M.pickReference(draft,selected));label('已指定波形参照。点「分析这份草稿」复算。');});
$('reset-analysis').onclick=work(()=>{updated({...draft,analysisItemIds:null,referenceId:''});label('已恢复自动选参照和分析范围。');});
function generate(mode) {
  return work(async()=>{
    if(mode==='sync'&&!(execution&&execution.matches.length)) throw M.userError('还没有同步候选');
    const output=choose('保存新序列 XML 的文件夹',true);
    if(!output)return;
    const snap=await read(draft.snapshot.scope);
    const plan=M.plan(draft,snap);
    label(mode==='chapters'?'正在生成分段和总序列 XML…':'正在生成同步候选 XML…');
    const result=await R.exportXML(C,config,appDataDir(),output,execution?{...plan,execution}:plan,mode);
    generated={source:plan.source,xml:result.xml};
    const skipped=Array.isArray(result.summary.not_carried)?result.summary.not_carried.length:0;
    const recap=mode==='chapters'
      ? (result.summary.chapters||[]).length+' 段及总序列'
      : (result.summary.matched_input_count||0)+' 项参考或候选';
    label('已生成 '+recap+'；'+skipped+' 项未带入，详见复核报告。可导入空白复核工程：'+result.xml);
  });
}
$('export-chapters').onclick=generate('chapters');
$('export-sync').onclick=generate('sync');
$('import-review').onclick=work(async()=>{
  if(!generated) throw M.userError('请先生成这份草稿的 XML');
  const source=generated.source.project;
  const target=await host('timeSyncWorkspaceReviewTarget',[source.path,source.documentId]);
  if(!window.confirm('只导入到空白复核工程「'+target.name+'」，不改原工程「'+source.name+'」。继续？')) return;
  const report=await host('timeSyncWorkspaceImport',[source.path,source.documentId,target.path,target.documentId,generated.xml]);
  const media=await keepMedia([target.path,target.documentId,'','TimeSync '+(/(\d{10,18}-[a-z0-9]{5,12})\.xml$/.exec(generated.xml)||[])[1]]);
  completed(media,'已在「'+report.name+'」打开 '+report.main+'。新增 '+report.sequenceNames.length+' 条序列；未替你保存该工程。');
});
$('undo').onclick=work(()=>{
  if(!history.length)return;
  const previous=history.pop();
  if(draft.analysisItemIds!==previous.analysisItemIds||draft.referenceId!==previous.referenceId)execution=null;
  draft=previous;selectedChapter='';generated=null;label('已撤销上一项草稿修改。');
});
$('export-plan').onclick=work(async()=>{
  const now=await read(draft.snapshot.scope),plan=M.plan(draft,now),dir=choose('存放 TimeSync 草稿的文件夹',true);
  if(!dir)return;
  const output=dir+'/TimeSync-'+Date.now()+'-'+Math.random().toString(36).slice(2,7)+'-draft.json';
  const checked=await read(draft.snapshot.scope);M.check(draft,checked);
  R.freshFile(C.fs,output,execution?{...plan,execution}:plan);
  label('已保存独立草稿：'+output+'。未改写 '+hostName+' 工程。');
});
$('load-result').onclick=work(async()=>{
  const path=choose('选择 TimeSync 波形分析结果',false,['json']);
  if(!path)return;
  const plan=M.plan(draft,await read(draft.snapshot.scope)), file=C.fs.readFile(path);
  if(file.err!==0)throw M.userError('未能读到分析结果');
  execution=R.validate(JSON.parse(file.data),plan);generated=null;label(resultLabel(execution));
});
// Folder mode: drop or pick a media folder, review the proposed sections, then build and import.
function droppedPath(event) {
  const dt=event.dataTransfer;
  if(!dt) return '';
  const file=dt.files&&dt.files[0];
  if(file&&typeof C.fs.getPathForFile==='function') {
    const path=C.fs.getPathForFile(file);
    if(path) return path;
  }
  if(file&&typeof file.path==='string'&&file.path) return file.path;
  for(const type of ['text/uri-list','text/plain']) {
    const line=(dt.getData(type)||'').split(/\r?\n/).find(x=>x&&x[0]!=='#');
    if(!line) continue;
    if(line.startsWith('file://')) { try {
      const url=new URL(line);
      if(standalone&&url.host&&url.host!=='localhost')return '';
      const path=decodeURIComponent(url.pathname);
      return standalone&&/^\/[a-z]:\//i.test(path)?path.slice(1):path;
    } catch(e) {} }
    if(line[0]==='/') return line;
  }
  return '';
}
function needEngine() {
  if(R.executable(C,config)) return;
  if(!config.engine) $('setup').open=true;
  throw M.userError(config.engine?R.ENGINE_MISSING:developmentHint,{code:'ENGINE_NOT_FOUND'});
}
async function folderProject() {
  const t=await host('timeSyncFolderTarget',[]);
  return {path:t.path,documentId:t.documentId,name:t.name,windows:t.windows};
}
function renderFolder() {
  const r=folderScan;
  $('folder-result').hidden=!r;
  if(!r) return;
  $('folder-summary').textContent=r.name+' · '+r.cameras+' 个机位'+(r.recorders?' · '+r.recorders+' 组录音':'')+' · '+r.files+' 个文件';
  const list=$('segment-list');list.textContent='';
  r.sections.forEach((s,i)=>{
    const li=document.createElement('li'), n=document.createElement('span'), name=document.createElement('input'), meta=document.createElement('span');
    n.className='n';n.textContent=String(i+1).padStart(2,'0');
    name.value=s.title;name.maxLength=60;name.setAttribute('aria-label','第 '+(i+1)+' 段名称');
    name.oninput=()=>{s.title=name.value;};
    meta.className='meta';meta.textContent=s.label+' · '+s.files+' 个画面文件';
    li.appendChild(n);li.appendChild(name);li.appendChild(meta);list.appendChild(li);
  });
  const notes=[];
  if(r.files>96) notes.push('大量素材需要较长分析时间；候选搜索按机位和指纹限制数量，未核对的画面按顺序保留。');
  if(r.noCaptureTime) notes.push(r.noCaptureTime+' 个文件没有拍摄时间。画面按同目录文件顺序排列；外录跨段核对声音。');
  if(r.mergedSections) notes.push(r.mergedSections+' 处停拍无法单独成段，已并入前一段。');
  if(r.cameraAudioOmitted&&r.cameraAudioOmitted.length) notes.push(r.cameraAudioOmitted.length+' 个机内声格式不支持（保留画面）：'+r.cameraAudioOmitted.slice(0,3).map(x=>x.file).join('、')+'。');
  if(r.skipped.length) notes.push('跳过 '+r.skipped.length+' 个文件：'+r.skipped.slice(0,3).map(x=>x.file+'（'+x.reason+'）').join('、')+(r.skipped.length>3?' 等':'')+'。');
  $('folder-notes').textContent=notes.join(' ');
}
async function withFolderProgress(run, options) {
  const box=$('folder-progress'), cancelButton=$('folder-cancel');
  if(!box||!cancelButton)return run(options);
  const cancel=jobCancel;let told=null;
  stopIfCancelled();
  const names={export:'导出文件',prepare:'准备', scan:'扫描和探测', probe:'检查素材', audio:'音频比较',
    recorder:'长外录定位',recorder_short:'短外录定位',
    read:'读取声音',match:'比对声音',solve:'核对与排位',
    layout:'生成时间线', xml:'写出 XML', cache:'复用已验证的时间线'};
  const time=seconds=>Math.floor(seconds/60)+' 分 '+Math.floor(seconds%60)+' 秒';
  const estimate=options.estimate;
  let last=null, recorderStart=null, recorderEnd=null;
  box.hidden=false; cancelButton.hidden=false; cancelButton.disabled=cancel.requested;
  $('folder-progress-bar').value=0;
  const ahead=estimate?estimate.analysis(null,0):0, share=estimate?ahead/(ahead+estimate.import(0)):1;
  setFolderProgress(null);showPhase(options.exporting?'import':'read');
  $('folder-progress-stage').textContent=options.exporting?'正在导出':'准备';
  $('folder-progress-file').textContent='';
  setEta($('folder-progress-time'),'',estimate?estimate.analysis(null,0)+estimate.import(0):(options.fileCount||1)*.04);
  try {
    const done=await run({...options,cancel,onLive(rows){picture.feed(rows);told=picture.stats();if(!options.exporting)showPhase(told.mode==='idle'?'read':told.mode);},onProgress(row,stalled) {
      last=row;
      if(cancel.requested)return;
      const stage=names[row.stage]||row.stage, fraction=row.total?row.done/row.total:0;
      const recorder=row.stage==='recorder'||row.stage==='recorder_short';
      if(recorder&&recorderStart===null)recorderStart=row.elapsed;
      if(!recorder&&recorderStart!==null&&recorderEnd===null)recorderEnd=row.elapsed;
      // Share of the whole job per step: probing is quick, sound analysis dominates,
      // building the layout and writing the XML still count after it.
      const spans=options.timelineSync
        // Current-sequence sync: read 8 %, compare 72 %, check 6 %, write 6 %; Premiere's import is the rest.
        ?{read:[0,.08],match:[.08,.80],solve:[.80,.86],xml:[.86,.92]}
        :{prepare:[0,.02],scan:[0,1],probe:[0,.05],audio:[.05,.82],layout:[.82,.96],xml:[.96,1],cache:[0,1]};
      const span=spans[row.stage];
      let progress=span?span[0]+(span[1]-span[0])*fraction:(row.stage_index-1+fraction)/row.stage_count;
      if(row.stage==='recorder')progress=.05+.07*fraction;
      if(row.stage==='recorder_short')progress=.12+.03*fraction;
      if(row.stage==='audio'&&recorderEnd!==null)progress=.15+.67*fraction;
      const overall=Math.max(0,Math.min(1,progress));
      $('folder-progress-bar').value=overall;
      if(options.exporting) setFolderProgress(.92+.08*overall);
      else if(standalone&&options.building) setFolderProgress(.02+.90*overall);
      else setFolderProgress(options.keepProgress?.02*overall:overall*share);
      // The new engine counts in thousandths of the work, which means nothing to a reader.
      const units=row.total===1000&&(row.stage==='audio'||row.stage==='match');
      const counted=units?{[row.stage]:' '}:{audio:' · 已处理 '+row.done+' / '+row.total,recorder:' · 已处理 '+row.done+' / '+row.total,
        recorder_short:' · 已处理 '+row.done+' / '+row.total,match:' · 已比较 '+row.done+' / '+row.total+' 对',
        read:' · 已读取 '+row.done+' / '+row.total};
      const live=units&&told&&told.total;
      $('folder-progress-stage').textContent=live?(told.mode==='read'?'正在听每一段声音 '+told.read+' / '+told.total:
        told.mode==='clocks'?'正在对准各机位的时钟':'正在对波形 · 已对上 '+told.locked+' 处'):
        stage+(counted[row.stage]||' '+row.done+'/'+row.total);
      $('folder-progress-file').textContent=live&&!stalled?'':(stalled?'仍在处理 ':'')+(row.current||stage);
      const elapsed='已用 '+time(row.elapsed);
      const recorderElapsed=recorderStart===null?0:(recorderEnd??row.elapsed)-recorderStart;
      if(recorder&&!Number.isFinite(row.remaining_seconds)){
        setEta($('folder-progress-time'),elapsed,NaN);
      }else{
        const timingRow=recorder?null:row;
        const otherElapsed=row.elapsed-recorderElapsed;
        const remainder=estimate?estimate.analysis(timingRow,otherElapsed)+estimate.import(0):
          (row.job_remaining_seconds??Math.max(0,(options.fileCount||row.total)*.04-otherElapsed));
        setEta($('folder-progress-time'),elapsed,remainder+(recorder?row.remaining_seconds:0));
      }
    }});
    if(!options.exporting)stopIfCancelled();
    return done;
  } finally {if(estimate)estimate.learnedAnalysis(last);box.hidden=true; cancelButton.hidden=true;}
}
async function scanFolder(path,quick) {
  needEngine();
  $('folder-review').hidden=true;
  path=path.replace(/\/+$/,'');
  const st=C.fs.stat(path);
  if(st.err!==0||!st.data.isDirectory()) throw M.userError('请拖入一个文件夹，而不是单个文件。');
  folderTarget=await folderProject();
  const gap=Number($('gap-minutes').value);
  if(!quick)newJob();
  label('正在读取素材的拍摄时间…');
  resetFolderResult();
  folderScan=null;renderFolder();renderFolderFlow();
  const chosen=folderChoices.filter(x=>x.input.checked);
  const selected=chosen.map(x=>x.name);
  if(!selected.length) throw M.userError('请至少选择一个机位文件夹。');
  folderScan=await withFolderProgress(options=>R.folderScan(C,config,appDataDir(),path,gap,options),{selectedFolders:selected,keepProgress:quick,fileCount:chosen.reduce((sum,row)=>sum+row.count,0)});
  const minutesByName=new Map(), seen=new Set();
  for(const item of folderScan.plan.source.items){
    if(!item.path||seen.has(item.path))continue;
    seen.add(item.path);
    const relative=displayPath(item.path).slice(path.length+1).split('/');
    const name=relative.length>1?relative[0]:'.';
    const duration=(Number(item.outPoint)-Number(item.inPoint))/254016000000;
    if(Number.isFinite(duration)&&duration>0)minutesByName.set(name,(minutesByName.get(name)||0)+duration/60);
  }
  for(const choice of chosen){
    const minutes=minutesByName.get(choice.name);
    if(minutes)choice.meta.textContent=choice.count+' 个文件 · '+(minutes<1?'<1':Math.round(minutes))+' 分钟';
  }
  folderPath=path;renderFolder();
  $('folder-selection').open=false;$('folder-result').open=true;renderFolderFlow();
  if(!quick)label('分成 '+folderScan.sections.length+' 段。给每段起名后点「'+$('folder-sync').textContent+'」。');
}
let folderChoices=[], folderComplete=false, folderSyncing=false, timelineJob=false;
const stepNames=['选素材','选机位','看分段','同步'];
function renderFolderFlow() {
  const state=M.folderStep?M.folderStep({path:folderPath,scanned:folderScan,
      complete:folderComplete,syncing:folderSyncing}):null;
  if(!state)return;
  $('folder-workflow').dataset.source=timelineJob?'timeline':'folder';
  $('folder-workflow').dataset.state=folderComplete?'complete':folderSyncing?'sync':folderScan?'ready':folderPath?'select':'start';
  document.body.classList.toggle('folder-sync-active',folderSyncing);
  document.body.classList.toggle('folder-complete-active',folderComplete);
  $('folder-title').textContent=folderComplete?(standalone?'已导出':'同步完成'):folderSyncing?'正在对齐声音':folderScan?'给每段起名':folderPath?'要同步哪些机位？':'让声音帮你对齐';
  stepNames.forEach((name,i)=>{
    const step=$('folder-step-'+(i+1));
    step.textContent=(i<state.completed?'✓ ':['① ','② ','③ ','④ '][i])+name;
    step.setAttribute('aria-current',i+1===state.current&&i>=state.completed?'step':'false');
  });
  for(const id of ['pick-folder','folder-sync','open-sync-result']){
    const button=$(id);
    if(id===state.primary)button.classList.add('primary');
    else button.classList.remove('primary');
  }
  $('folder-sync').hidden=!folderScan||folderComplete||folderSyncing;
  $('folder-restart').hidden=!folderComplete;
  $('folder-cancel').hidden=!folderSyncing&&$('folder-progress').hidden;
}
$('folder-restart').onclick=()=>{
  timelineJob=false;picture.clear();resetFolderResult();
  if(standalone){
    folderPath='';folderScan=null;
    $('folder-selection').hidden=true;
    $('folder-source-step').open=true;
    $('folder-source-summary').textContent='素材文件夹';
    label('');renderFolder();
  }
  renderFolderFlow();
};
function resetFolderResult() {
  folderComplete=false;
  if(standalone){$('folder-exports').hidden=true;$('folder-exports').textContent='';}
  $('folder-review').hidden=true;
  $('folder-camera-results').hidden=true;
  $('open-sync-result').hidden=true;
  $('folder-totals').hidden=true;
  $('folder-tracks').hidden=true;
  $('folder-imported-total').hidden=true;
  $('next-review').hidden=true;clearSections();
}

function selectFolder(path) {
  needEngine();
  $('folder-review').hidden=true;
  path=path.replace(/\/+$/,'');
  const st=C.fs.stat(path);
  if(st.err!==0||!st.data.isDirectory()) throw M.userError('请拖入一个文件夹，而不是单个文件。');
  const listed=C.fs.readdir(path);
  if(!listed||listed.err!==0||!Array.isArray(listed.data)) throw M.userError('无法读取文件夹列表。');
  const excluded=new Set(['sub','thmbnl','proxy','proxies','代理','adobe premiere pro video previews','adobe premiere pro audio previews','adobe premiere pro auto-save']);
  const dirs=listed.data.filter(name=>!name.startsWith('.')&&!excluded.has(name.toLowerCase())&&C.fs.stat(path+'/'+name).err===0&&C.fs.stat(path+'/'+name).data.isDirectory()).sort();
  const wedding=['A机','定机','B机','C机 白','C机 黑'].every(x=>dirs.includes(x));
  const defaults=new Set(['A机','定机','B机','C机 白','C机 黑']);
  resetFolderResult();
  folderPath=path;folderScan=null;renderFolder();folderChoices=[];
  $('folder-source-summary').textContent=path.split('/').pop();
  $('folder-source-step').open=false;
  $('folder-selection').open=true;
  const list=$('folder-choices'), others=$('folder-other-choices'), otherGroup=$('folder-other-group');
  list.textContent='';others.textContent='';otherGroup.open=false;
  const media=/\.(mp4|mov|mxf|mts|m2ts|m4v|avi|wav|aif|aiff|flac|bwf|caf|rf64|mp3|m4a)$/i;
  const countFiles=(base,children)=>children.filter(file=>{
    if(!media.test(file)||file.startsWith('.'))return false;
    const stat=C.fs.stat(base+'/'+file);
    return stat.err===0&&!stat.data.isDirectory();
  }).length;
  // Sound recorded apart from the cameras, also when the recorder put it in folders of its own; never software output.
  const recordings=(base,entries,depth)=>entries.reduce((n,file)=>{
    if(file.startsWith('.')||/pluraleyes|drift[_ -]?corrected/i.test(file)||excluded.has(file.toLowerCase()))return n;
    const sound=/\.(wav|mp3|aif|aiff|flac|bwf|caf|rf64|m4a)$/i.test(file);
    if(!sound&&(!depth||/\.[a-z0-9]{2,4}$/i.test(file)))return n;
    const stat=C.fs.stat(base+'/'+file);
    if(stat.err!==0)return n;
    if(!stat.data.isDirectory())return n+(sound?1:0);
    const inside=depth?C.fs.readdir(base+'/'+file):null;
    return n+(inside&&inside.err===0&&Array.isArray(inside.data)?recordings(base+'/'+file,inside.data,depth-1):0);
  },0);
  const changed=()=>{
    $('folder-choice-summary').textContent='机位选择（已选 '+folderChoices.filter(row=>row.input.checked).length+'）';
    resetFolderResult();folderScan=null;renderFolder();renderFolderFlow();
  };
  for(const name of [...dirs,'.']) {
    const base=name==='.'?path:path+'/'+name;
    const entries=name==='.'?listed.data:C.fs.readdir(base).data;
    const sounds=name==='.'?0:recordings(base,Array.isArray(entries)?entries:[],2);
    const count=countFiles(base,Array.isArray(entries)?entries:[])||sounds;
    const outputName=/pluraleyes|drift[_ -]?corrected/i;
    const outputEntries=Array.isArray(entries)&&entries.some(file=>outputName.test(file)||/\.ple(?:proj)?$/i.test(file));
    const hasPictures=Array.isArray(entries)&&entries.some(file=>/\.(mp4|mov|mxf|mts|m2ts|m4v|avi)$/i.test(file));
    // A folder with recordings always takes part, whatever it is called; finished exports and stills never do.
    const never=(name==='.'&&!(standalone&&count&&!dirs.length))||count===0||outputName.test(name)||/masks|预告|預告|图片|圖片/i.test(name);
    const other=never||(!sounds&&((!hasPictures&&outputEntries)||/内录|內錄|手机|手機/i.test(name)));
    const label=document.createElement('label'),input=document.createElement('input');
    const text=document.createElement('span'),meta=document.createElement('span');
    label.className='folder-choice';text.className='folder-choice-name';meta.className='folder-choice-meta';
    input.type='checkbox';input.checked=!other&&(!wedding||defaults.has(name)||sounds>0);
    input.onchange=changed;
    text.textContent=name==='.'?'文件夹根目录中的文件':name;
    text.title=text.textContent;
    meta.textContent=count+' 个文件';
    label.appendChild(input);label.appendChild(text);label.appendChild(meta);
    (other?others:list).appendChild(label);
    folderChoices.push({name,input,other,count,meta});
  }
  $('folder-select-all').onclick=()=>{folderChoices.forEach(row=>{if(!row.other)row.input.checked=true;});changed();};
  $('folder-select-none').onclick=()=>{folderChoices.forEach(row=>{row.input.checked=false;});changed();};
  changed();
  $('folder-selection').hidden=false;renderFolderFlow();
  label('勾好机位，点「一键同步」就行。');
}
$('quick-sync').onclick=work(async()=>{
  if(!folderPath)return;
  timelineJob=false;folderSyncing=true;newJob();
  try {await scanFolder(folderPath,true);await buildFolder(true);}
  finally {if(folderSyncing){folderSyncing=false;renderFolderFlow();}}
});
$('scan-selected').onclick=work(async()=>{if(folderPath)await scanFolder(folderPath);});
const dropZone=$('drop-zone');
dropZone.ondragover=e=>{e.preventDefault();if(!busy)dropZone.classList.add('over');};
dropZone.ondragleave=()=>dropZone.classList.remove('over');
dropZone.ondrop=e=>{
  e.preventDefault();dropZone.classList.remove('over');
  const path=droppedPath(e);
  work(async()=>{
    if(!path||!R.safePath(path)) throw M.userError('读不到拖入的路径，请改用「选择文件夹…」。');
    selectFolder(path);
  })();
};
// Keep a stray drop from navigating the panel away.
window.ondragover=window.ondrop=e=>e.preventDefault();
$('pick-folder').onclick=work(async()=>{
  needEngine();
  const path=choose('选择素材总文件夹',true);
  if(path) selectFolder(path);
});
$('rescan').onclick=work(async()=>{if(folderPath)await scanFolder(folderPath);});
function resultTimeline(path) {
  if(!M.folderTimeline||typeof DOMParser==="undefined")return null;
  try {
    const data=C.fs.readFile(path);
    if(data.err!==0)return null;
    const timeline=M.folderTimeline(new DOMParser().parseFromString(data.data,'application/xml'));
    if(folderTarget?.windows)for(const segment of timeline.segments)segment.path=displayPath(segment.path);
    return timeline;
  } catch(e) {return null;}
}
// Review list: grouped by camera, collapsed, count in the group title; each
// item opens the generated sequence, moves the playhead and selects the clip.
// ---- stretches of the day: Premiere cuts them out of the finished main sequence, nothing is listened to again
let day=null;
function clearSections(){day=null;$('day-sections').hidden=true;$('day-list').textContent='';}
async function applySections(list){
  const same=(a,b)=>a.start===b.start&&a.end===b.end&&(a.part||'')===(b.part||'');
  // A stretch that existed before comes back as it was, with whatever was edited in it.
  const back=new Set();
  for(const s of list){
    const old=day.list.find(o=>o.id&&same(o,s))||day.aside.find(o=>same(o,s));
    if(old){s.id=old.id;s.title=s.title||old.title;if(day.aside.includes(old))back.add(old.id);}
  }
  const tick=frame=>String(BigInt(frame)*BigInt(day.perFrame));
  const kept=new Set(list.map(s=>s.id).filter(Boolean)),gone=day.list.filter(s=>s.id&&!kept.has(s.id)),dropped=gone.map(s=>s.id);
  const r=await host('timeSyncWorkspaceSections',[day.path,day.documentId,day.main,
    list.map((s,i)=>({id:s.id||'',back:back.has(s.id),name:M.sectionName(list,i),start:tick(s.start),end:tick(s.end)})),dropped,day.bin||''],importWaitMs);
  list.forEach((s,i)=>{s.id=r.ids[i];});
  day.aside=[...day.aside.filter(s=>!back.has(s.id)),...gone];day.list=list;day.bin=r.binId;day.binName=r.bin;renderSections();
  if(r.problems.length)throw M.userError(r.problems.length+' 个时段没有生成。总序列不受影响。');
}
const recut=()=>M.namedDaySections(day.pieces,Number($('day-gap').value),day.end,day.titles);
function sectionLayout(pieces,timeline,titles=[]){
  if(!timeline||!Array.isArray(pieces)||pieces.length<2)return null;
  return {pieces,titles,perFrame:timeline.perFrame,end:timeline.segments.reduce((max,s)=>Math.max(max,s.end),0)};
}
async function startSections(target,sequenceId,pieces,timeline,titles){
  clearSections();
  const layout=sectionLayout(pieces,timeline,titles);
  if(!layout)return '';
  day={path:target.path,documentId:target.documentId,main:sequenceId,...layout,list:[],aside:[]};
  try {
    const list=recut();
    if(list.length<2){renderSections();return '';}
    await applySections(list);
    return '另按停拍空档分成 '+list.length+' 个时段，放在素材箱「'+day.binName+'」。';
  } catch(e) {renderSections();return M.userError('时段没有分好，请检查生成的序列。',e.diagnostic||{code:'SECTION_ERROR'});}
}
function renderSections(){
  $('day-sections').hidden=!day;
  const box=$('day-list');box.textContent='';
  if(!day)return;
  const several=new Set(day.list.filter(s=>s.first!==null).flatMap(s=>[s.first,s.last]).map(t=>new Date(t*1000).toDateString())).size>1;
  day.list.forEach((s,i)=>{
    const li=document.createElement('li'),row=document.createElement('div'),tools=document.createElement('div');
    row.className='day-row';tools.className='day-tools';
    const no=document.createElement('span'),open=document.createElement('button'),count=document.createElement('span');
    no.className='n';no.textContent=String(i+1).padStart(2,'0');
    open.type='button';open.className='day-open';open.title='在 '+hostName+' 打开这个时段';
    open.textContent=(s.title?s.title+' · ':'')+M.sectionTime(s,several)+(s.part||'');
    open.onclick=work(async()=>{
      const r=await host('timeSyncWorkspaceOpenResult',[day.path,day.documentId,s.id]);
      label('已打开「'+r.name+'」。');
    });
    count.className='meta';count.textContent=s.clips===null?'':s.clips+' 条';
    row.appendChild(no);row.appendChild(open);row.appendChild(count);
    const name=document.createElement('input');
    name.value=s.title;name.maxLength=40;name.placeholder='起个名字，例如：接亲';name.setAttribute('aria-label','第 '+(i+1)+' 个时段的名字');
    name.onchange=work(async()=>{s.title=name.value.replace(/[\r\n]/g,' ').trim();await applySections(day.list.slice());label('已改名。');});
    tools.appendChild(name);
    if(i)addButton(tools,'并入上一段',work(async()=>{
      const a=day.list[i-1],known=[a,s].filter(x=>x.first!==null);
      const one={start:a.start,end:s.end,clips:a.clips===null||s.clips===null?null:a.clips+s.clips,unclocked:a.unclocked+s.unclocked,title:a.title||s.title,
        first:known.length?Math.min(...known.map(x=>x.first)):null,last:known.length?Math.max(...known.map(x=>x.last)):null};
      await applySections([...day.list.slice(0,i-1),one,...day.list.slice(i+1)]);label('已合并。原来的两段放在「合并或拆开前」，没有删除。');
    }));
    addButton(tools,'从播放头拆开',work(()=>splitSection(i)));
    li.appendChild(row);
    if(s.unclocked){const warn=document.createElement('p');warn.className='day-warn';warn.textContent='其中 '+s.unclocked+' 条时间不可靠，按前后顺序放';li.appendChild(warn);}
    li.appendChild(tools);box.appendChild(li);
  });
  $('day-note').textContent=day.list.length?'点时间打开那一段；总序列一直保留。':'没有停拍超过 '+$('day-gap').value+' 分钟的空档，整天就是一段。点「调整」可以把分钟数调小再分。';
}
async function splitSection(i){
  const s=day.list[i],at=await host('timeSyncWorkspacePlayhead',[day.path,day.documentId]);
  if(at.id!==s.id&&at.id!==day.main)throw M.userError('先打开这个时段或总序列，把播放头放到要拆开的地方。');
  let frame=Math.round(Number(at.tick)/day.perFrame)+(at.id===s.id?s.start:0);
  // Close to a rest the cameras took together: cut exactly there, both halves get true times.
  const near=Math.round(3*254016000000/day.perFrame),edge=day.pieces.map(p=>p.startFrame).find(f=>Math.abs(f-frame)<=near&&f>s.start&&f<s.end);
  if(edge!==undefined)frame=edge;
  if(frame<=s.start||frame>=s.end)throw M.userError('播放头不在这个时段里面，没有拆开。');
  let halves;
  if(edge!==undefined&&!s.part){
    const half=(lo,hi)=>M.daySections(day.pieces.filter(p=>p.startFrame>=lo&&p.startFrame<hi),1e9,hi)[0];
    halves=[half(s.start,frame),half(frame,s.end)];halves[0].start=s.start;halves[1].start=frame;
  }else halves=['（前）','（后）'].map((part,n)=>({...s,id:'',clips:null,unclocked:0,start:n?frame:s.start,end:n?s.end:frame,part:(s.part||'')+part}));
  halves[0].title=s.title;halves[1].title='';
  await applySections([...day.list.slice(0,i),...halves,...day.list.slice(i+1)]);label('已拆成两段。原来那段放在「合并或拆开前」，没有删除。');
}
$('day-adjust').onclick=()=>{const on=$('day-adjust').getAttribute('aria-expanded')!=='true';$('day-adjust').setAttribute('aria-expanded',String(on));$('day-sections').classList.toggle('adjusting',on);};
$('day-recut').onclick=work(async()=>{
  if(!day)return;
  const list=recut();
  if(list.length<2&&!day.list.length){renderSections();return;}
  await applySections(list.length<2?[]:list);label(day.list.length?'已重新分成 '+day.list.length+' 个时段。':'按这个间隔整天就是一段；之前的时段放在「合并或拆开前」。');
});
// ---- one after the other through the clips that need a look
let reviewQueue=[],reviewAt=-1;
$('next-review').onclick=work(async()=>{
  if(!reviewQueue.length)return;
  reviewAt=(reviewAt+1)%reviewQueue.length;
  const item=reviewQueue[reviewAt];
  $('next-review').textContent='下一个待确认（'+(reviewAt+1)+' / '+reviewQueue.length+'）';
  await locateClip(item.tick,item.path||'',item.name);
});
async function locateClip(tick,path,name) {
  const z=lastSyncResult;
  if(!z)throw M.userError('请先打开已生成的序列。');
  const result=await host('timeSyncWorkspaceLocateClip',[z.path,z.documentId,z.id,tick,path]);
  label((result.selected===false?'已定位到 ':'已定位并选中 ')+name+'。');
  const tip=$('folder-map-tip');tip.textContent='已跳到 '+name;
}
function addReviewItem(list,camera,item) {
  let group=Array.from(list.children).find(li=>li.dataset.camera===camera.camera);
  if(!group){
    group=document.createElement('li');group.dataset.camera=camera.camera;group.dataset.count='0';
    const details=document.createElement('details'),title=document.createElement('summary');
    details.open=false;details.appendChild(title);details.appendChild(document.createElement('ul'));
    group.appendChild(details);list.appendChild(group);
  }
  group.dataset.count=String(Number(group.dataset.count)+1);
  group.querySelector('summary').textContent=camera.camera+' · '+group.dataset.count+' 个';
  const entry=document.createElement('li'),reason=document.createElement('p');
  reason.textContent=item.reason;
  if(!standalone&&item.tick!=null){
    const button=document.createElement('button');
    button.type='button';button.className='review-item';button.textContent=item.name;
    button.title='在 '+hostName+' 中定位 '+item.name;
    button.onclick=work(()=>locateClip(item.tick,item.path||'',item.name));
    entry.appendChild(button);
  }else{
    const file=document.createElement('strong');file.textContent=item.name;entry.appendChild(file);
  }
  entry.appendChild(reason);
  group.querySelector('ul').appendChild(entry);
}
function renderCameraResults(plan,summary,timeline,skipped) {
  const box=$('folder-camera-results');
  box.textContent='';box.dataset.review='';             // files, as on the screen; the report counts picture and sound apart
  box.hidden=false;
  const title=document.createElement('h3');title.textContent='各机位结果';box.appendChild(title);
  if(!timeline||!M.folderCameraResults){
    const p=document.createElement('p');p.textContent=standalone?'读取机位明细失败。':'读取机位明细失败，仍可打开已生成的序列。';box.appendChild(p);return;
  }
  const cameras=M.folderCameraResults(plan.source.items,summary,timeline,skipped);
  // Optional engine contract: unique source paths in internally synced groups not connected to the main line.
  const disconnected=Array.isArray(summary.disconnected_component_paths)?new Set(summary.disconnected_component_paths):null;
  const disconnectedTotal=$('folder-disconnected');
  disconnectedTotal.hidden=!disconnected;
  if(disconnected)disconnectedTotal.textContent='组内已同步（未连主线）'+disconnected.size+' 片';
  revealTotal($('folder-aligned'),cameras.reduce((n,c)=>n+c.aligned,0));
  const unsure=cameras.reduce((n,c)=>n+c.review,0);
  revealTotal($('folder-unconfirmed'),unsure);box.dataset.review=String(unsure);
  if(standalone)$('folder-unconfirmed').parentElement.hidden=unsure===0;
  const different=cameras.reduce((n,c)=>n+c.different,0);
  $('folder-different').textContent=String(different);$('folder-different-row').hidden=!different;
  const alone=cameras.reduce((n,c)=>n+c.alone,0);
  $('folder-alone').textContent=String(alone);$('folder-alone-row').hidden=!alone;
  const spent=Math.max(1,Math.round((Date.now()-jobStarted)/1000));
  const tip=$('folder-map-tip');
  tip.textContent=tip.dataset.rest='用时 '+(spent<60?'':Math.floor(spent/60)+' 分 ')+spent%60+' 秒'+(standalone?'':' · 点任意一段，直接跳到时间线上');
  picture.done(standalone?null:work(clip=>locateClip(clip.tick,clip.path,clip.name)));
  $('folder-totals').hidden=false;
  const review=$('folder-review-list');review.textContent='';
  for(const camera of cameras){
    const section=document.createElement('details'),name=document.createElement('summary');
    section.open=false;
    section.className=Boolean(camera.review+camera.omitted)?'camera-result attention':'camera-result';
    name.textContent=camera.camera+' · '+camera.aligned+'/'+camera.total+' 已对齐';
    if(camera.review)name.textContent+=' · '+camera.review+' 没把握';
    if(camera.different)name.textContent+=' · '+camera.different+' 声音不同';
    if(camera.alone)name.textContent+=' · '+camera.alone+' 单独拍摄';
    if(camera.omitted)name.textContent+=' · '+camera.omitted+' 未放入';
    name.title=name.textContent;
    const list=document.createElement('ul');
    list.tabIndex=0;list.setAttribute('aria-label',camera.camera+' 文件明细');
    for(const item of camera.items){
      const li=document.createElement('li'),file=document.createElement('strong'),reason=document.createElement('p');
      file.textContent=item.name;reason.textContent=item.reason;
      if(item.status==='different')li.className='different-sound';
      li.appendChild(file);li.appendChild(reason);list.appendChild(li);
      if(item.status==='review')addReviewItem(review,camera,item);
    }
    section.appendChild(name);
    if(disconnected){
      const count=new Set(plan.source.items.filter(item=>item.path&&item.path.split('/').slice(-2,-1)[0]===camera.camera&&disconnected.has(item.path)).map(item=>item.path)).size;
      const info=document.createElement('p');info.textContent='组内已同步（未连主线）'+count+' 片';section.appendChild(info);
    }
    section.appendChild(list);box.appendChild(section);
  }
  reviewQueue=cameras.flatMap(c=>c.items).filter(x=>x.status==='review'&&x.tick!=null).sort((a,b)=>Number(a.tick)-Number(b.tick));reviewAt=-1;
  $('next-review').hidden=standalone||!reviewQueue.length;$('next-review').textContent='下一个待确认（共 '+reviewQueue.length+' 个）';
  $('folder-review').hidden=!review.childElementCount;
  $('folder-review').open=false;
}
function renderExports(report) {
  const box=$('folder-exports');
  box.textContent='';
  const cards=document.createElement('div');
  cards.className='export-cards';
  for(const [format,name,instructions] of [
    ['premiere','Premiere Pro','在 Premiere Pro 中选「文件 → 导入」，选择导出的 XML。若 Log 素材未自动识别色彩空间，可在 Premiere 的 TimeSync 面板点「修复素材色彩空间」一键还原。'],
    ['resolve','DaVinci Resolve','在 DaVinci Resolve 中选「文件 → 导入 → 时间线」，选择导出的 XML。'],
    ['fcp','Final Cut Pro','在 Final Cut Pro 中选「文件 → 导入 → XML」，选择导出的 FCPXML。']
  ]){
    const card=document.createElement('article'),title=document.createElement('h3'),step=document.createElement('p');
    title.textContent=name;step.textContent=instructions;
    card.append(title,step);
    addButton(card,folderTarget.windows?'在文件资源管理器中显示':'在 Finder 中显示',work(()=>host('timeSyncAppReveal',[format])));
    if(format==='fcp'&&report.finalCutInstalled) {
      addButton(card,'在 Final Cut Pro 中打开',work(()=>host('timeSyncAppOpenFinalCut',[])));
    }
    if(format==='resolve'&&report.sections.length){
      const note=document.createElement('p');
      note.textContent='每个时段另有单独文件，在「按时段」文件夹里';
      card.appendChild(note);
      const list=document.createElement('ul');
      for(const section of report.sections){
        const row=document.createElement('li');row.textContent=section.name;list.appendChild(row);
      }
      card.appendChild(list);
    }
    cards.appendChild(card);
  }
  box.appendChild(cards);
  if(report.warnings.length){
    const list=document.createElement('ul');
    for(const warning of report.warnings){
      const row=document.createElement('li');row.textContent=String(warning);list.appendChild(row);
    }
    box.appendChild(list);
  }
  box.hidden=false;
}
async function finishAppFolder(plan,out,timeline,titles){
  let report;
  try {
    const layout=sectionLayout(out.summary.sections,timeline,titles);
    const list=layout?M.namedDaySections(layout.pieces,Number($('gap-minutes').value),layout.end,layout.titles):[];
    const sections=list.map((s,i)=>({name:M.sectionName(list,i),start:s.start,end:s.end}));
    const args=[folderTarget.path,folderTarget.documentId,out.xml,sections.length,folderPath,sections];
    setFolderProgress(.92);
    picture.importing();
    report=await withFolderProgress(async options=>{
      const job=await host('timeSyncFolderImport',args);
      return R.waitFolderExport(C,appDataDir(),job,options,()=>host('timeSyncFolderImportStatus',args.slice(0,4)));
    },{exporting:true});
  } finally {
    folderSyncing=false;renderFolderFlow();
  }
  setFolderProgress(1);
  folderComplete=true;renderFolderFlow();
  diagnosticReasons=(out.summary.candidate_diagnostics?.review_candidates||[]).map(x=>x.reason).filter(Boolean).slice(0,10000);
  renderCameraResults(displayPlan(plan),displaySummary(out.summary),timeline,folderScan.skipped);
  renderExports(report);
  label('已导出三种格式 · '+report.clips+' 个片段'+(report.sections.length?' · '+report.sections.length+' 个时段':''));
}
async function buildFolder(quick) {
  needEngine();
  if(!folderScan) throw M.userError('先拖入素材文件夹。');
  const now=await folderProject();
  if(now.path!==folderTarget.path||now.documentId!==folderTarget.documentId) throw M.userError(hostName+' 工程已切换，请重新拖入文件夹。');
  const titles=folderScan.sections.map((s,i)=>s.title.trim()||'时段 '+String(i+1).padStart(2,'0'));
  const plan=JSON.parse(JSON.stringify(folderScan.plan));
  // The day is cut into stretches after the clocks are settled by sound; names given beforehand go along.
  const starts=[null,...plan.segmentAnchors.map(b=>b.starts[0])],named=titles.map((title,i)=>[starts[i],title]).filter(([,title])=>!/^时段 \d+$/.test(title));
  plan.segmentAnchors=[];delete plan.firstSection;
  label('正在按声音对齐各机位…');
  if(!quick)newJob();
  timelineJob=false;folderSyncing=true;$('folder-result').open=false;renderFolderFlow();
  renderFolderTracks(displayPlan(plan),null,null);
  const importKey='timesync.folder.import.v1:'+folderTarget.path;
  let pending=null;
  if(!standalone)try {pending=JSON.parse(window.localStorage.getItem(importKey)||'null');} catch(e) {}
  const estimate=standalone?null:folderEstimate(plan,folderScan.files,folderTarget.path);
  let out=pending&&pending.out;
  try { if(!out)out=await withFolderProgress(options=>R.folderBuild(C,config,appDataDir(),plan,options),{deadlineMs:6*60*60*1000,estimate,building:standalone}); }
  catch(e){folderSyncing=false;renderFolderFlow();throw e;}
  diagnosticSummary={ranked:out.summary.ranked,overlaps:out.summary.overlaps,unique_verified_pairs:out.summary.unique_verified_pairs,review:out.summary.review_label_paths?.length,alone:out.summary.alone_paths?.length,different_sound:out.summary.different_sound_paths?.length};
  diagnosticGraphRejections=window.TimeSyncDiagnostic?window.TimeSyncDiagnostic.graphCounts(out.summary):{};
  diagnosticReasons=(out.summary.candidate_diagnostics?.review_candidates||[]).map(x=>x.reason).filter(Boolean).slice(0,10000);
  const timeline=resultTimeline(out.xml);
  renderFolderTracks(displayPlan(plan),timeline,displaySummary(out.summary));
  const byId=new Map(plan.source.items.map(x=>[x.id,x]));
  const spot=id=>{
    const path=displayPath(id&&byId.get(id)?.path);
    return id===null?0:timeline?Math.min(...timeline.segments.filter(x=>x.path===path).map(x=>x.start)):Infinity;
  };
  const namedFrames=named.map(([id,title])=>[spot(id),title]);
  if(standalone)return finishAppFolder(plan,out,timeline,namedFrames);
  const diagnostics=out.summary.candidate_diagnostics||{};
  const candidates=diagnostics.review_candidates||[];
  const review=$('folder-review-list');review.textContent='';
  let reviewCount=0;
  function position(path){
    if(!timeline||!path)return null;
    const starts=timeline.segments.filter(x=>x.path===path).map(x=>x.start);
    return starts.length?timeline.tickAt(Math.min(...starts)):null;
  }
  for(const candidate of candidates){
    const a=byId.get(candidate.referenceId),b=byId.get(candidate.itemId);
    if(!a||!b)continue;
    const li=document.createElement('li'), pair=document.createElement('strong');
    const name=x=>x.path?x.path.split('/').slice(-2).join('/'):x.name;
    pair.textContent=name(a)+' ↔ '+name(b);li.appendChild(pair);
    const why=document.createElement('p'),next=document.createElement('p');
    const checked=candidate.globalReview;
    const competing=checked&&Array.isArray(checked.windows)&&checked.windows.some(w=>w.remote_score>=w.candidate_score);
    why.textContent=competing?'别处也有相似声音，无法确定这两段是同一时刻。':
      checked&&checked.status!=='complete'?'这一对还没得到足够的声音证据。':
      '只有部分声音相似，未自动对齐。';
    next.textContent='建议：先定位片段，听同一句话或查看同一个动作，再决定是否手动对齐。';
    li.appendChild(why);li.appendChild(next);
    const target=position(b.path), ref=position(a.path);
    const jump=document.createElement('button');jump.type='button';
    jump.textContent='在时间线定位';
    jump.disabled=target===null&&ref===null;
    if(target===null&&ref!==null) jump.title='待确认片段未进入序列，将定位参考片段';
    if(jump.disabled) jump.title='两段都没有可用的时间线位置';
    jump.onclick=work(async()=>{
      const z=lastSyncResult;
      if(!z)throw M.userError('请先打开已生成的序列。');
      await host('timeSyncWorkspaceOpenResult',[z.path,z.documentId,z.id]);
      await host('timeSyncWorkspaceJump',[z.path,z.documentId,z.id,target===null?ref:target]);
      label(target===null?'已定位参考片段，请核对另一段素材。':'已定位 '+name(b)+'。请核对画面和声音。');
    });
    li.appendChild(jump);
    const preview=candidate.jointReview&&candidate.jointReview.audio_preview;
    if(preview&&typeof togglePreview==='function'){
      const listen=document.createElement('button');listen.type='button';listen.textContent='试听';
      listen.onclick=()=>togglePreview(preview,out.xml,listen);li.appendChild(listen);
    }
    review.appendChild(li);reviewCount++;
  }
  $('folder-review').hidden=!reviewCount;
  $('folder-review').open=Boolean(reviewCount);
  const n=out.summary.chapters.length;
  const target={project:folderTarget};
  if(jobCancel.requested){folderSyncing=false;renderFolderFlow();throw M.userError(cancelledText);}
  if(!pending)window.localStorage.setItem(importKey,JSON.stringify({out}));
  const expected=new Set(plan.source.items.map(item=>item.path));
  let report;
  try {
    report=await importHereAndWait(target,out.xml,n,()=>host(
      pending?'timeSyncFolderImportStatus':'timeSyncFolderImport',
      [folderTarget.path,folderTarget.documentId,out.xml,n],importWaitMs),estimate,expected.size);
  } finally {folderSyncing=false;renderFolderFlow();}
  window.localStorage.removeItem(importKey);
  lastSyncResult={...folderTarget,id:report.sequenceId};$('open-sync-result').hidden=false;
  folderComplete=true;renderFolderFlow();
  renderCameraResults(plan,out.summary,timeline,folderScan.skipped);
  // Counted in Premiere while the colours were checked; reading the whole sequence once more would take ten seconds.
  if(report.media&&report.media.files!==undefined){
    $('folder-imported-total').textContent='已导入 '+report.media.files+' / '+expected.size;
    $('folder-imported-total').hidden=false;
  }
  $('day-gap').value=$('gap-minutes').value;
  const cut=await startSections(folderTarget,report.sequenceId,out.summary.sections,timeline,namedFrames);
  const missed=out.summary.not_carried.length;
  completed(report.media,(report.opened?'已打开「':'已生成「')+report.main+'」'+
    (n?'，另有 '+n+' 条分段序列。':'。')+(typeof cut==='string'?cut:'')+
    (missed?missed+' 个文件未放入。':'')+
    (out.summary.review_label_paths?.length?'需要你确认的片段在时间线上以橙色标出。':'')+'请记得保存工程。',cut);
}
$('folder-sync').onclick=work(()=>buildFolder());
// Restore picture size: Premiere only, host script only, no engine.
let restorePlan=null;
const restoreSay=(text,bad)=>{$('restore-status').classList[bad?'add':'remove']('error');$('restore-status').textContent=text;};
const restoreReset=()=>{restorePlan=null;$('restore-preview').hidden=true;};
const restoreWait=10*60*1000;   // thousands of clips take longer than an ordinary host call
const restoreCall=(action,busyText)=>work(async()=>{
  restoreSay(busyText);
  try {await action();}
  catch(e) {
    restoreReset();
    restoreSay(M.panelError(e?.diagnostic?.code==='HOST_TIMEOUT'?M.userError('Premiere 长时间没有回应。请先看项目面板里的序列，确认后再操作。',e.diagnostic):e),true);
  }
});
const restoreReasons={right:'缩放已经正确',small:'不比序列大',notVideo:'图片等非视频',noMedia:'字幕、图形、调整图层',nested:'处理不了的嵌套序列或合并剪辑',multicam:'多机位',offline:'离线',noSize:'读不到尺寸',noMotion:'读不到缩放'};
const restorePercent=n=>Number(n.toFixed(2))+'%';
function restoreScale(line) {
  if(!line.factor) return '按所在序列的大小缩小';
  const by='×'+restorePercent(line.factor*100);
  if(line.keyed) return '缩放 '+by+'（含关键帧）';
  if(line.scales.length!==1) return '多种缩放值 '+by;
  const now=line.scales[0].split(' / ').map(Number);
  return now.map(restorePercent).join(' / ')+' → '+now.map(n=>restorePercent(n*line.factor)).join(' / ');
}
function restoreRender(found) {
  const add=(parent,tag,text)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;parent.appendChild(e);return e;};
  const files=$('restore-files');files.replaceChildren();
  const boxes=found.lines.map(line=>{
    const row=add(files,'label');row.className='restore-row';
    const box=add(row,'input');box.type='checkbox';box.checked=line.kind==='auto';
    const text=add(row,'span',line.name+'　'+line.size);
    add(text,'small',restoreScale(line)+' · '+line.clips+' 个片段'+(line.nested?'，其中 '+line.nested+' 个在嵌套里':'')+(line.kind==='check'?' · 缩放低于 100%，请看一下':''));
    return {box,key:line.key};
  });
  const look=$('restore-look-list');look.replaceChildren();
  for(const row of found.shape) add(look,'li',row.name+'　'+row.size+' · '+row.clips+' 个片段');
  $('restore-look').hidden=!found.shape.length;
  const rest=$('restore-untouched-list');rest.replaceChildren();
  let count=0;
  for(const [key,reason] of Object.entries(restoreReasons)) if(found.untouched[key]) {
    count+=found.untouched[key];add(rest,'li',reason+' · '+found.untouched[key]+' 个片段');
  }
  $('restore-untouched-title').textContent='不改的 '+count+' 个片段';
  $('restore-untouched').hidden=!count;
  $('restore-apply').hidden=!boxes.length;
  $('restore-preview').hidden=false;
  return boxes;
}
if(!window.TimeSyncHost) {
  $('restore-scale').hidden=false;
  $('restore-color').hidden=false;
  const colorSay=(text,bad)=>{$('restore-color-status').classList[bad?'add':'remove']('error');$('restore-color-status').textContent=text;};
  $('restore-color-apply').onclick=work(async()=>{
    colorSay('正在重新读取当前序列素材的色彩空间，请稍候…');
    try {
      const done=await host('timeSyncRestoreColorSpace',['',''],20*60*1000);
      if(done.temp){
        try {
          for(let calm=0;calm<2;){
            const asked=Date.now();await host('timeSyncFolderTarget',[],20*60*1000);
            calm=Date.now()-asked<300?calm+1:0;
            if(calm<2)await new Promise(resolve=>setTimeout(resolve,300));
          }
        } catch(e) {}
        try {await host('timeSyncWorkspaceMediaDone',[done.projectPath,done.documentId,done.temp,done.front],importWaitMs);}
        catch(e) {(done.problems=done.problems||[]).push('打开原序列');}
      }
      const summary=(done.colors||[]).map(c=>c.name+' × '+c.items).join('、');
      const warn=done.problems&&done.problems.length;
      const head='「'+done.sequenceName+'」：已重新读取 '+done.refreshed+' 个素材'+(done.alreadyOk?'（'+done.alreadyOk+' 个原本正常）':'')+(done.settingsUpdated?'，已开启序列色彩管理':'')+'。';
      const detail=(summary?'识别结果：'+summary+'。':'')+(done.shifted?' 警告：有 '+done.shifted+' 个片段位置变化，请撤销检查。':' 时间线位置未变动。')+(warn?' 未处理项：'+done.problems.slice(0,10).join('、')+'。':' 请记得保存工程。');
      colorSay(head+detail,Boolean(warn||done.shifted));
    } catch(e) {
      colorSay(M.panelError(e),true);
    }
  });
  $('restore-check').onclick=restoreCall(async()=>{
    restoreReset();
    // Premiere's recorded size can be out of date, so the files are asked first.
    const {paths}=await host('timeSyncRestoreMediaPaths',[],restoreWait);
    const extension=decodeURI(B.getSystemPath('extension')).replace(/^file:\/\//,'');
    const probed=await R.probeSizes(C,config,appDataDir(),extension+'/probe_sizes.sh',paths,
      (done,total)=>restoreSay('正在读取原片的实际尺寸 '+done+'/'+total+'…'));
    const sizes=probed||{};
    const unread=paths.filter(path=>!sizes[path]).length;
    restoreSay('正在检查…');
    const found=await host('timeSyncRestoreScaleCheck',[sizes],restoreWait);
    restorePlan={found,sizes,boxes:restoreRender(found)};
    const ready=found.lines.filter(line=>line.kind==='auto').reduce((n,line)=>n+line.clips,0);
    const again=found.lines.some(line=>line.kind==='again'), nested=found.lines.some(line=>line.nested);
    restoreSay('「'+found.name+'」'+found.width+'×'+found.height+'：'+(ready?'默认改 '+ready+' 个片段。':
      found.lines.length?'没有默认要改的片段，需要的话请打勾。':'没有需要改的片段，不会生成新序列。')+
      (again?'\n有复原过的序列，再改会越缩越小：那里的片段不默认打勾，只勾之后新换的素材。':'')+
      (nested?'\n嵌套序列也会另外复制，原来的不改动。':'')+
      (unread?'\n有 '+unread+' 个文件没读到实际尺寸，按 Premiere 记录的尺寸判断（换过文件后它可能过时）。':''));
  },'正在检查…');
  $('restore-apply').onclick=restoreCall(async()=>{
    if(!restorePlan)return;
    const {found,sizes,boxes}=restorePlan;
    const keys=boxes.filter(x=>x.box.checked).map(x=>x.key);
    if(!keys.length) return restoreSay('还没有勾选文件。');
    restoreReset();restoreSay('正在复制序列并修改缩放，请别切换序列…');
    const done=await host('timeSyncRestoreScaleApply',[found.projectPath,found.documentId,found.sequenceId,found.stamp,keys,sizes],restoreWait);
    if(done.made) return restoreSay('改好 '+done.changed+' 个片段，新序列是「'+done.name+'」'+
      (done.nested?'（另外复制了 '+done.nested+' 个嵌套序列）':'')+
      (done.opened?'，现在打开的就是它':'，请在项目面板双击打开')+'。\n原来的「'+done.original+'」没有改动。请记得保存工程。');
    const failed=done.problems.length;
    restoreSay('没有生成新序列：原序列保持原样。'+
      (done.sequence!==found.name||!failed&&!done.missing?'\n出问题的序列：「'+done.sequence+'」。':'')+
      (!failed&&!done.missing?'换成嵌套副本时，片段不接受或位置、缩放有变化。':'')+
      (failed?'\n'+failed+' 个片段的缩放没写进去：'+done.problems.slice(0,30).join('、')+(failed>30?' 等':''):'')+
      (done.missing?'\n副本里少了 '+done.missing+' 个待改片段。':'')+
      (done.leftover?'\n请在项目面板删掉「'+done.leftover+'」。':''),true);
  },'正在核对…');
}
const engineReady=R.executable(C,config);
$('setup').hidden=!!config.engine||engineReady;
if(!engineReady) {
  if(!config.engine) $('setup').open=true;
  if(config.engine)error(M.userError(R.ENGINE_MISSING,{code:'ENGINE_NOT_FOUND'}));else label(developmentHint);
}
render();renderFolderFlow();
})();
