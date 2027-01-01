// Folder mode wiring: drop -> scan -> rename sections -> build -> one import into the open project.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const nodes={};
function node(tag) {
  return {tag,children:[],dataset:{},style:{setProperty(){}},value:'',hidden:true,textContent:'',classList:{add(){},remove(){},toggle(){}},
    appendChild(c){this.children.push(c);},append(...c){this.children.push(...c);},replaceChildren(...c){this.children=c;},setAttribute(){},removeAttribute(){}};
}
const el=id=>nodes[id]||=node('#'+id);
const storage=new Map();
const calls=[];let mediaReply=null, built=null, lostCallback=false, selected;
const scan={name:'婚礼',cameras:2,recorders:1,files:5,noCaptureTime:1,mergedSections:0,skipped:[],
  sections:[{title:'时段 01',label:'05-01 18:00 – 18:01',files:3},{title:'时段 02',label:'05-01 19:30 – 19:31',files:2}],
  plan:{version:2,source:{items:[{id:'v:1',name:'long.mp4',path:'/media/A机/long.mp4',kind:'video'},{id:'v:2',name:'short.mp4',path:'/media/B机/short.mp4',kind:'video'}]},segmentAnchors:[{title:'时段 02',starts:['v:1']}],firstSection:'时段 01'}};
const project={ok:true,path:'/p/婚礼.prproj',documentId:'d',name:'婚礼'};
const window={
  TimeSyncWorkbench:require("../plugin/workbench-model.js"),
  TimeSyncRunner:{safePath:p=>p.startsWith('/'),executable:()=>true,
    async folderScan(_c,_cfg,_dir,folder,gap,opts){calls.push('scan:'+folder+':'+gap);assert.deepEqual(Array.from(opts.selectedFolders),['A机','B机']);return JSON.parse(JSON.stringify(scan));},
    async folderBuild(_c,_cfg,_dir,plan,opts){calls.push('build');built=plan;assert.equal(opts.deadlineMs,6*60*60*1000);
      opts.onProgress({stage:'recorder',stage_index:2,stage_count:4,done:0,total:182,elapsed:2,remaining_seconds:null},false);
      assert.match(el('folder-progress-time').children.at(-1).textContent,/计算中/);
      const start=el('folder-progress-bar').value;
      opts.onProgress({stage:'recorder',stage_index:2,stage_count:4,done:52,total:182,elapsed:12,remaining_seconds:25},false);
      assert.match(el('folder-progress-stage').textContent,/已处理 52 \/ 182/);
      assert(el('folder-progress-bar').value>start);
      const middle=el('folder-progress-bar').value;
      opts.onProgress({stage:'audio',stage_index:2,stage_count:4,done:0,total:4,elapsed:37},false);
      assert(el('folder-progress-bar').value>=middle);
      return {xml:'/tmp/TimeSync-chronology-1600000000000-abcde.xml',summary:{chapters:[{},{}],not_carried:[],camera_tracks:2,overlaps:3,candidate_diagnostics:{review_candidates:[{referenceId:'v:1',itemId:'v:2',relativeSeconds:12.5,status:'review_only',globalReview:{status:'complete',windows:[{item_start:2.5,duration:.5,candidate_score:.2,remote_score:.3}]}}]}}};}},
  cep:{fs:{readdir:p=>({err:0,data:p.endsWith('婚礼')?['A机','B机','代理','._hidden']:['clip.mp4']}),stat:p=>({err:0,data:{isDirectory:()=>p==='/Volumes/卡/婚礼'||p==='/Volumes/卡/婚礼/A机'||p==='/Volumes/卡/婚礼/B机'}})}},
  __adobe_cep__:{getSystemPath:()=>'/tmp',evalScript(code,done){
    const fn=code.split('(')[0];calls.push(fn);
    if(fn==='timeSyncWorkspaceLocateClip'){done(JSON.stringify({ok:true,selected}));return;}
    if(fn==='timeSyncFolderImport'&&lostCallback)return;
    const reply=fn==='timeSyncWorkspaceKeepMedia'&&mediaReply?mediaReply:fn==='timeSyncFolderTarget'?project:fn==='timeSyncFolderImport'?{ok:true,pending:true,ticket:'t'}:
      {ok:true,opened:true,sequenceId:'new',main:'TimeSync-锚点同步 1600000000000-abcde'};
    done(JSON.stringify(reply));
  }},
  localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},confirm(){throw Error('unexpected prompt');}
};
const context={window,document:{body:node('body'),getElementById:el,querySelector:()=>node('selector'),querySelectorAll:()=>[],createElement:node},setTimeout:(fn,ms)=>setTimeout(fn,ms===900000?20:ms),clearTimeout,setInterval,clearInterval,URL};
const script=fs.readFileSync(process.argv[2]||'plugin/workbench-panel.js','utf8');
vm.runInNewContext(script.replace('render();renderFolderFlow();\n})();',
  'window.testFolderEstimate=folderEstimate;window.testEtaText=etaText;window.testLocateClip=locateClip;render();renderFolderFlow();\n})();'),context);
const settle=()=>new Promise(r=>setTimeout(r,30));
(async()=>{
  const media=[{kind:'audio',path:'/media/A/clip.mp4',inPoint:'0',outPoint:'15240960000000'}];
  const eta=window.testFolderEstimate({source:{items:media}},1064);
  assert(Number.isFinite(eta.analysis(null,0))&&eta.analysis(null,0)>0);
  assert.equal(eta.analysis({stage:'cache',done:1,total:1},1),0);
  assert(eta.import(30,600)<eta.import(30,0));
  assert.equal(window.testEtaText(32),'约 35 秒');
  assert.equal(window.testEtaText(121),'约 2 分钟');
  eta.learnedAnalysis({stage:'xml',done:1,total:1,elapsed:100});
  eta.learnedImport(100);
  const trained=window.testFolderEstimate({source:{items:media}},1064);
  assert.notEqual(trained.import(0),1064*.11);
  assert(trained.analysis({stage:'audio',done:2,total:4,job_remaining_seconds:20},60)>0);
  el('gap-minutes').value='45';
  el('drop-zone').ondrop({preventDefault(){},dataTransfer:{files:[],getData:t=>t==='text/uri-list'?'file:///Volumes/%E5%8D%A1/%E5%A9%9A%E7%A4%BC/\r\n':''}});
  await settle();
  assert.equal(el('work-status').classList.error,undefined);
  assert.equal(el('folder-selection').hidden,false);
  await el('scan-selected').onclick();
  assert.match(el('work-status').textContent,/分成 2 段/);
  assert.equal(el('folder-result').hidden,false);
  const inputs=el('segment-list').children.map(li=>li.children[1]);
  inputs[0].value='接亲';inputs[0].oninput();inputs[1].value='  ';inputs[1].oninput();
  await el('folder-sync').onclick();
  assert.equal(built.firstSection,undefined);assert.equal(built.segmentAnchors.length,0);   // cut after listening, not before
  assert.deepEqual(calls,['timeSyncFolderTarget','scan:/Volumes/卡/婚礼:45','timeSyncFolderTarget','build','timeSyncFolderImport','timeSyncWorkspaceFinishImport','timeSyncWorkspaceKeepMedia']);
  assert.match(el('work-status').textContent,/已打开「TimeSync-锚点同步.*另有 2 条分段序列/);
  assert.equal(el('open-sync-result').hidden,false);
  assert.equal(el('folder-review').hidden,false);
  assert.match(el('folder-review-list').children[0].children[0].textContent,/long.mp4 ↔ B机\/short.mp4/);
  assert.match(el('folder-review-list').children[0].children[1].textContent,/别处也有相似声音/);
  assert.match(el('work-status').textContent,/请记得保存工程/);
  assert.equal(el('folder-step-4').textContent,'✓ 同步');
  for(const [result,message] of [[false,'已定位到 long.mp4。'],[2,'已定位并选中 long.mp4。'],[undefined,'已定位并选中 long.mp4。']]){
    selected=result;
    await window.testLocateClip('1000','/media/A机/long.mp4','long.mp4');
    assert.equal(el('work-status').textContent,message);
  }
  calls.length=0;
  lostCallback=true;
  await el('folder-sync').onclick();
  assert.match(el('work-status').textContent,/序列可能仍在生成/);
  assert([...storage.keys()].some(k=>k.startsWith('timesync.folder.import.')));
  await el('folder-sync').onclick();
  assert.deepEqual(calls,['timeSyncFolderTarget','build','timeSyncFolderImport','timeSyncFolderTarget','timeSyncFolderImportStatus','timeSyncWorkspaceKeepMedia']);
  assert(![...storage.keys()].some(k=>k.startsWith('timesync.folder.import.')));
  assert.match(el('work-status').textContent,/已打开/);
  // Cancel pressed while the scan is ending: the job stops there, nothing is built or imported.
  calls.length=0;lostCallback=false;
  const scanning=window.TimeSyncRunner.folderScan;
  window.TimeSyncRunner.folderScan=async(...x)=>{const r=await scanning(...x);el('folder-cancel').onclick();return r;};
  await el('quick-sync').onclick();
  assert.match(el('work-status').textContent,/已取消，未导入任何结果/);assert(!calls.includes('build')&&!calls.includes('timeSyncFolderImport'));
  // The next job starts clean. The long sequence returns only after Premiere answered twice.
  window.TimeSyncRunner.folderScan=scanning;calls.length=0;mediaReply={ok:true,problems:[],temp:'T',front:'new'};
  await el('quick-sync').onclick();
  assert.deepEqual(calls.slice(calls.indexOf('timeSyncWorkspaceKeepMedia')),['timeSyncWorkspaceKeepMedia','timeSyncFolderTarget','timeSyncFolderTarget','timeSyncWorkspaceMediaDone']);
  mediaReply=null;
  const wedding='/Volumes/卡/婚礼素材';
  window.cep.fs.readdir=p=>({err:0,data:p===wedding?['A机','定机','B机','C机 白','C机 黑','内录','采访','手机素材','pluraleyes','导出工具','代理','Adobe Premiere Pro Video Previews','示例 预告']:p.endsWith('导出工具')?['take_drift_corrected.wav']:p.endsWith('内录')?['ZOOM0005']:p.endsWith('ZOOM0005')?['ZOOM0005.WAV']:p.endsWith('采访')?['voice.mp3']:p.endsWith('预告')?['a.mp4','music.mp3']:['clip.mp4']});
  window.cep.fs.stat=p=>({err:0,data:{isDirectory:()=>!/\.(mp4|wav|mp3)$/i.test(p)}});
  const before=el('folder-choices').children.length;
  el('drop-zone').ondrop({preventDefault(){},dataTransfer:{files:[{path:wedding}],getData:()=>''}});
  await settle();
  const added=el('folder-choices').children.slice(before);
  assert.deepEqual(added.filter(x=>x.children[0].checked).map(x=>x.children[1].textContent).sort(),['A机','定机','B机','C机 白','C机 黑','内录','采访'].sort());   // recordings take part by themselves
  assert.equal(el('folder-other-group').open,false);
  assert.equal(el('folder-other-choices').children.filter(x=>x.children[0].checked).length,0);
  assert.match(el('folder-choice-summary').textContent,/已选 7/);
  for(const name of ['pluraleyes','导出工具','手机素材','示例 预告']){
    const row=el('folder-other-choices').children.find(x=>x.children[1].textContent===name);
    assert(row&&!row.children[0].checked,name);
  }
  assert(!added.some(x=>x.children[1].textContent==='代理'||x.children[1].textContent==='Adobe Premiere Pro Video Previews'));
  // Electron returns the path for the original File, which has no .path.
  const nativeFile=new File([],'素材');
  let bridgedFile;
  window.cep.fs.getPathForFile=file=>{bridgedFile=file;return wedding;};
  el('drop-zone').ondrop({preventDefault(){},dataTransfer:{files:[nativeFile],getData:()=>''}});
  await settle();
  assert.equal(bridgedFile,nativeFile);
  assert.match(el('work-status').textContent,/勾好机位/);
  // An empty response falls back to .path. A dropped media file is still refused.
  window.cep.fs.getPathForFile=()=> '';
  window.cep.fs.stat=()=>({err:0,data:{isDirectory:()=>false}});
  el('drop-zone').ondrop({preventDefault(){},dataTransfer:{files:[{path:'/Volumes/卡/a.mp4'}],getData:()=>''}});
  await settle();
  assert.match(el('work-status').textContent,/请拖入一个文件夹/);
  console.log('Folder flow: drop path decoding, scan, section renaming, build and single import: PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
