// Replay one real folder job (its plan, live stream, counters, report and XML) into the real
// panel with a simulated Premiere: every screen at 320/480/720 px, overflow audit, frame rate.
//   CHROME=... node tests/replay-folder-ui.cjs JOB_DIR     (plan.json progress.jsonl progress.jsonl.live report.json out.xml)
const fs=require('fs'),path=require('path'),os=require('os'),{spawn}=require('child_process');
const root=path.resolve(__dirname,'..'),job=process.argv[2],out=process.env.OUT||'/tmp/ts-folder-ui';
if(!job){console.error('usage: node tests/replay-folder-ui.cjs JOB_DIR');process.exit(2);}
fs.mkdirSync(out,{recursive:true});
const text=name=>fs.readFileSync(path.join(job,name),'utf8'),lines=name=>text(name).trim().split('\n').map(x=>JSON.parse(x));
const plan=JSON.parse(text('plan.json')),live=lines('progress.jsonl.live');
const paths=[...new Set(plan.source.items.map(x=>x.path))],folder=path.dirname(path.dirname(paths[0]));
const entries={};for(const p of paths)(entries[path.basename(path.dirname(p))]||=[]).push(path.basename(p));
const titles=[plan.firstSection,...plan.segmentAnchors.map(x=>x.title)];
const scan={name:path.basename(folder),folder,cameras:Object.keys(entries).length,recorders:0,files:paths.length,skipped:[],plan,
  sections:titles.map(title=>({title,label:'',files:1}))};
const fixture={scan,summary:JSON.parse(text('report.json')),xml:text('out.xml'),events:lines('progress.jsonl').filter(r=>r.stage!=='end'),folder,entries,names:Object.keys(entries)};
const chromePath=process.env.CHROME||['/usr/bin/google-chrome','/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'].find(p=>fs.existsSync(p));
const profile=fs.mkdtempSync(path.join(os.tmpdir(),'timesync-replay-'));
const chrome=spawn(chromePath,['--headless','--no-sandbox','--disable-gpu','--no-first-run','--remote-debugging-port=0',
  '--user-data-dir='+profile,'about:blank'],{stdio:'ignore'});
const loopback=[127,0,0,1].join('.');
const sleep=ms=>new Promise(r=>setTimeout(r,ms)),assert=(c,m)=>{if(!c)throw Error('ASSERT: '+m)};
(async()=>{try{
 let target;
 for(let i=0;i<150&&!target;i++){
   try{
     const port=fs.readFileSync(path.join(profile,'DevToolsActivePort'),'utf8').split('\n')[0];
     const tabs=await(await fetch(`http://${loopback}:${port}/json`)).json();
     target=tabs.find(tab=>tab.type==='page'&&tab.webSocketDebuggerUrl);
   } catch(e) {}
   if(!target)await sleep(100);
 }
 if(!target)throw Error('Chromium did not expose a headless page');
 const sock=new WebSocket(target.webSocketDebuggerUrl);await new Promise((r,j)=>{sock.onopen=r;sock.onerror=j});
 let id=0;const pending=new Map();
 sock.onmessage=e=>{const m=JSON.parse(e.data);if(pending.has(m.id)){const [r,j]=pending.get(m.id);pending.delete(m.id);m.error?j(Error(JSON.stringify(m.error))):r(m.result)}};
 const call=(method,params={})=>new Promise((r,j)=>{const n=++id;pending.set(n,[r,j]);sock.send(JSON.stringify({id:n,method,params}))});
 const js=async expression=>{const x=await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
   if(x.exceptionDetails)throw Error(x.exceptionDetails.exception?.description||x.exceptionDetails.text);return x.result.value};
 const init=`window.fixture=${JSON.stringify(fixture)};window.hostCalls=[];window.TimeSyncPinnedSolver={repo:'/tmp',python:'/tmp/python'};
 window.cep={fs:{stat:p=>({err:0,data:{isDirectory:()=>!/\\.[A-Za-z0-9]{3,4}$/.test(p)||p===fixture.folder}}),
   readdir:p=>({err:0,data:p===fixture.folder?fixture.names:(fixture.entries[p.split('/').pop()]||[])}),
   readFile:p=>p.endsWith('.xml')?({err:0,data:fixture.xml}):({err:3}),writeFile:()=>({err:0})}};
 window.__adobe_cep__={getSystemPath:()=>'/tmp',getHostEnvironment:()=>'{"appSkinInfo":{}}',evalScript:(s,cb)=>{const f=s.split('(')[0];hostCalls.push(s);
   if(f==='timeSyncFolderImport'){window.importDone=()=>cb(JSON.stringify({ok:true,opened:true,sequenceId:'out',main:'TimeSync 回放'}));return}
   cb(JSON.stringify(f==='timeSyncFolderTarget'?{ok:true,path:'/tmp/test.prproj',documentId:'doc'}:
     {ok:true,project:{path:'/tmp/test.prproj',documentId:'doc'},sequenceId:'out',items:fixture.scan.plan.source.items.map(x=>({path:x.path}))}))}};`;
 await call('Page.enable');await call('Runtime.enable');await call('Page.addScriptToEvaluateOnNewDocument',{source:init});
 // The runner is replaced before the panel starts, so the start screen is the configured one.
 await call('Page.addScriptToEvaluateOnNewDocument',{source:`let R;Object.defineProperty(window,'TimeSyncRunner',{get:()=>R,set:v=>{R=v;R.executable=()=>true;R.safePath=()=>true;
   R.folderScan=async()=>fixture.scan;R.folderBuild=(_c,_cfg,_d,_p,opts)=>new Promise(resolve=>{window.feed=row=>opts.onProgress(row,false);window.live=rows=>opts.onLive(rows);
   window.buildDone=()=>resolve({xml:'/tmp/result.xml',summary:fixture.summary})});}});`});
 await call('Page.navigate',{url:'file://'+root+'/plugin/index.html'});await sleep(1700);
 const layouts=[];
 async function capture(state,widths=[320,480,720]){for(const width of widths){
  await call('Emulation.setDeviceMetricsOverride',{width,height:900,deviceScaleFactor:1,mobile:false});await sleep(120);
  const issues=await js(`(()=>{const issues=[];for(const e of document.querySelectorAll('body *')){const r=e.getBoundingClientRect(),s=getComputedStyle(e);
   if(!r.width||!r.height||s.visibility==='hidden')continue;if(r.left<-.5||r.right>innerWidth+.5)issues.push({outside:e.id||e.className||e.tagName});
   if(s.textOverflow!=='ellipsis'&&e.scrollWidth>e.clientWidth+1&&s.overflowX!=='visible')issues.push({clipped:e.id||e.className||e.tagName});}return issues})()`);
  const m=await call('Page.getLayoutMetrics');
  const shot=await call('Page.captureScreenshot',{format:'png',captureBeyondViewport:true,clip:{x:0,y:0,width,height:Math.min(1100,Math.ceil((m.cssContentSize||m.contentSize).height)),scale:1}});
  fs.writeFileSync(path.join(out,state+'-'+width+'.png'),Buffer.from(shot.data,'base64'));layouts.push({state,width,issues});}}
 const stage=()=>js(`document.getElementById('folder-progress-stage').textContent`),percent=()=>js(`parseInt(document.getElementById('folder-percent').textContent)`);
 await capture('start');
 await js(`document.getElementById('drop-zone').ondrop({preventDefault(){},dataTransfer:{files:[{path:fixture.folder}],getData:()=>''}})`);await sleep(200);
 await capture('cameras');
 await js(`document.getElementById('quick-sync').click()`);await sleep(400);
 assert(await js(`document.body.classList.contains('folder-sync-active')`),'one click goes straight to the sync screen');
 await js(`window.frames=0;(function tick(){frames++;requestAnimationFrame(tick)})()`);
 const seen=[await percent()],cut=live.findIndex(r=>r.e==='clocks'),audio=fixture.events.filter(r=>r.stage==='audio');
 const row=done=>({...audio[0],done,elapsed:40*done/1000});
 async function play(rows,from,to,steps,wait){const size=Math.ceil(rows.length/steps);
  for(let i=0;i<steps;i++){await js(`live(${JSON.stringify(rows.slice(i*size,(i+1)*size))});feed(${JSON.stringify(row(Math.round(from+(to-from)*(i+1)/steps)))})`);seen.push(await percent());await sleep(wait);}}
 await js(`frames=0;window.t0=performance.now()`);
 await play(live.slice(0,Math.floor(cut*.6)),0,480,10,250);
 const fps=await js(`frames/((performance.now()-t0)/1000)`);
 assert(/正在听每一段声音 \d+ \/ \d+/.test(await stage()),'listening: '+await stage());await capture('listening');
 await play(live.slice(Math.floor(cut*.6),cut),480,800,4,200);
 await play([live[cut]],800,920,1,1500);await capture('clocks',[480]);await sleep(700);
 await play(live.slice(cut+1),920,1000,8,300);assert(/已对上 \d+ 处/.test(await stage()),'matching: '+await stage());await capture('matching');
 for(const e of fixture.events.filter(r=>r.stage==='xml')){await js(`feed(${JSON.stringify(e)})`);seen.push(await percent());}
 await js(`buildDone()`);await sleep(1300);seen.push(await percent());await capture('importing');
 assert(seen.every((p,i)=>!i||p>=seen[i-1])&&seen[seen.length-1]<100,'one bar, never backwards, not full before Premiere is done: '+seen);
 await js(`importDone()`);await sleep(1200);await capture('complete');
 const done=await js(`({aligned:+document.getElementById('folder-aligned').textContent,review:+document.getElementById('folder-unconfirmed').textContent,alone:+document.getElementById('folder-alone').textContent,different:+document.getElementById('folder-different').textContent})`);
 assert(done.aligned+done.review+done.alone+done.different===paths.length,'every clip counted once: '+JSON.stringify(done));
 await js(`document.getElementById('folder-review').open=true`);await capture('review',[480]);
 // A click on the map must locate that very clip.
 await js(`hostCalls.length=0;(()=>{const m=document.getElementById('folder-map'),b=m.getBoundingClientRect();for(let x=2;x<b.width&&!hostCalls.length;x+=7)m.dispatchEvent(new MouseEvent('click',{clientX:b.left+x,clientY:b.top+8,bubbles:true}))})()`);await sleep(200);
 assert((await js(`hostCalls`)).some(c=>c.startsWith('timeSyncWorkspaceLocateClip')),'map click locates a clip');
 const issues=layouts.filter(x=>x.issues.length);
 console.log(JSON.stringify(done),'frames/s while listening',Math.round(fps),'screens',layouts.length,'layout issues',issues.length,'dir',out);
 if(issues.length){console.log(JSON.stringify(issues));process.exitCode=1;}sock.close();
}finally{
 if(chrome.exitCode===null&&chrome.signalCode===null){
  chrome.kill('SIGTERM');
  await new Promise(resolve=>chrome.once('exit',resolve));
 }
 fs.rmSync(profile,{recursive:true,force:true});
}})().catch(e=>{console.error(e);process.exitCode=1});
