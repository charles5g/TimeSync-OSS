const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');

const plugin=path.join(__dirname,'../plugin');
const source=name=>fs.readFileSync(path.join(plugin,name),'utf8');
const engine='/Library/Application Support/TimeSync/engine/timesync';
const pinned={repo:'/dev',python:'/usr/bin/python3'};
const hostStrings=Array.from(source('index.html').matchAll(/data-host-text[^>]*>([^<]+)/g),m=>m[1]);

function panel({paths=[],resolve=false,development=false,version,reply}={}) {
  const nodes={}, stats=[];
  const node=()=>({hidden:false,textContent:'',dataset:{},classList:{add(){},remove(){},toggle(){}},
    attributes:{},setAttribute(key,value){this.attributes[key]=value;}});
  const el=id=>nodes[id]||=node();
  const hostNodes=hostStrings.map(textContent=>({...node(),textContent}));
  el('work-status').textContent='先在 Premiere 打开并保存一个工程。';
  el('folder-import-bar').setAttribute('aria-label','Premiere 导入预计进度');
  const window={
    cep:{fs:{stat(p){stats.push(p);return paths.includes(p)?{err:0,data:{isFile:()=>true}}:{err:3};},
      readFile(){return {err:0,data:'<key>ProductVersion</key><string>13.6.7</string>'};}},process:{}},
    __adobe_cep__:{getHostEnvironment:()=>JSON.stringify({appVersion:version}),
      evalScript(_code,done){done(JSON.stringify(reply||{ok:false}));}},
  };
  if(resolve) window.TimeSyncHost={id:'resolve',name:'达芬奇'};
  const document={body:node(),getElementById:el,querySelectorAll:()=>hostNodes};
  const context=vm.createContext({window,document,setTimeout,clearTimeout});
  const run=script=>vm.runInContext(script,context);
  run(source('workbench-model.js'));
  run(source('workbench-runner.js'));
  run(development?'window.TimeSyncPinnedSolver='+JSON.stringify(pinned):source('simple-preview-config.js'));
  run(source('workbench-panel.js'));
  return {window,el,hostNodes,stats};
}

(async()=>{
  const missing=panel();
  const hint='未找到 TimeSync 引擎，请重新运行安装包。';
  assert.equal(missing.el('work-status').textContent,hint+'\nTimeSync 2.0.7 · Premiere 未知 · macOS 13.6.7\nENGINE_NOT_FOUND');
  assert(missing.el('setup').hidden);
  assert(missing.el('sync-timeline').disabled);
  await missing.el('pick-folder').onclick();
  assert.equal(missing.el('work-status').textContent,hint+'\nTimeSync 2.0.7 · Premiere 未知 · macOS 13.6.7\nENGINE_NOT_FOUND');

  const development=panel({paths:[engine,pinned.python,pinned.repo+'/engine/manual_sync.py'],development:true});
  assert(!development.stats.includes(engine));
  assert(development.stats.includes(pinned.python));
  assert(!development.el('sync-timeline').disabled);
  assert(development.el('setup').hidden);

  assert(hostStrings.length>0);
  for(const resolve of [false,true]) {
    const host=resolve?'达芬奇':'Premiere';
    const ready=panel({paths:[engine],resolve});
    assert(ready.el('setup').hidden);
    assert(!ready.el('sync-timeline').disabled);
    assert(ready.stats.every(p=>p===engine));
    assert.deepEqual(ready.hostNodes.map(n=>n.textContent),hostStrings.map(text=>text.replace('Premiere',host)));
    assert.equal(ready.el('folder-import-bar').attributes['aria-label'],host+' 导入预计进度');
    await ready.el('scope-timeline').onclick();
    assert.equal(ready.el('work-status').textContent,host+' 返回了错误\nTimeSync 2.0.7 · Premiere 未知 · macOS 13.6.7\nHOST_ERROR');
    const M=ready.window.TimeSyncWorkbench;
    const snapshot={scope:'project',project:{path:'/project'},items:[]};
    assert.throws(()=>M.timeChapters(M.newDraft(snapshot),snapshot),{message:'请先在 '+host+' 打开要分段的序列'});
  }
  for(const version of ['24.6.5','25.6.4']) {
    const bad=panel({paths:[engine],version,reply:{ok:false,diagnostic:{code:'READ_ERROR',number:21,line:143,path:'/synthetic-home/privateuser'},message:'privateuser: file:///synthetic-home/privateuser/My%20Project/a.prproj'}});
    await bad.el('scope-timeline').onclick();
    assert.equal(bad.el('work-status').textContent,
      'Premiere 返回了错误\nTimeSync 2.0.7 · Premiere '+version+' · macOS 13.6.7\nREAD_ERROR · 21 · L143');
  }
  console.log('Packaged engine selection, development priority, and host names: PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
