const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const nodes={};
function el(id){return nodes[id] ||= {classList:{add(){this.error=true},remove(){this.error=false}},value:'',hidden:true,dataset:{},style:{setProperty(){}},replaceChildren(){},appendChild(){},setAttribute(){},removeAttribute(){}};}
const s={ok:true,scope:'timeline',stamp:'fixture',project:{path:'/tmp/TimeSync.prproj',documentId:'d'},sequenceId:'input',items:[{id:'clip'}]};
const calls=[];
const name='TimeSync-同步 1600000000010-wfspl0bd';
const context={document:{getElementById:el,querySelectorAll:()=>[],querySelector:el,createElement:()=>({textContent:''})},setTimeout,clearTimeout,setInterval,clearInterval,window:{
 TimeSyncWorkbench:{newDraft:x=>({snapshot:x}),plan:(_d,x)=>({source:x}),check(){},MAX_ANALYSIS_ITEMS:100},
 TimeSyncRunner:{executable(){return true;},async exportXML(_c,_cfg,_dir,_out,plan,mode){assert.equal(plan.source.stamp,'fixture');assert.equal(mode,'sync');calls.push('export');return {xml:'/tmp/output.xml',summary:{overlaps:2,review_count:1,not_carried:[]}};}},
 cep:{fs:{}},__adobe_cep__:{getSystemPath:()=>'/tmp',evalScript(code,done) {
  const fn=code.split('(')[0]; calls.push(fn);
  const payload=fn==='timeSyncWorkbenchReadV3'?s:fn==='timeSyncWorkspaceImportHere'?{ok:true,pending:true,ticket:'ticket'}:fn==='timeSyncWorkspaceFinishImport'?{ok:true,opened:false,openPending:true,ticket:'ticket',sequenceId:'output',main:name}:{ok:true,opened:true,sequenceId:'output',main:name,name:'我的序列',backup:'我的序列（同步前）'};
  done(JSON.stringify(payload));
 }},localStorage:{getItem:()=>null},confirm(){throw new Error('unexpected prompt')}
}};
vm.runInNewContext(fs.readFileSync(process.argv[2]||'plugin/workbench-panel.js','utf8'),context);
(async()=>{await el('sync-timeline').onclick();assert.equal(el('work-status').classList.error,false,el('work-status').textContent);assert.match(el('work-status').textContent,/「我的序列」已经是同步好的版本.*备份：「我的序列（同步前）」/);assert.match(el('work-status').textContent,/1 个待核片段/);assert.deepEqual(calls,['timeSyncWorkbenchReadV3','export','timeSyncWorkbenchReadV3','timeSyncWorkspaceImportHere','timeSyncWorkspaceFinishImport','timeSyncWorkspaceCheckOpen','timeSyncWorkspaceKeepMedia','timeSyncWorkspaceTakePlace']);assert.equal(el('open-sync-result').hidden,false);console.log('One-click panel wiring invokes export/host import exactly once and waits: PASS');})().catch(e=>{console.error(e);process.exitCode=1});
