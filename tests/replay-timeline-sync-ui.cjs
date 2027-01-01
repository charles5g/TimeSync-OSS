// Replay the real engine's current-sequence sync events into the real panel with a simulated Premiere.
// Screenshots at 320/480/720 px for every state; every element is checked against overflow/clipping.
//   CHROME=/path/to/chrome PYTHON=.venv/bin/python node tests/replay-timeline-sync-ui.cjs
const fs=require('fs'),path=require('path'),os=require('os'),{spawn,execFileSync}=require('child_process');
const root=path.resolve(__dirname,'..'), out=process.env.OUT||'/tmp/timesync-ui';
const chromePath=process.env.CHROME||['/usr/bin/google-chrome','/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'].find(p=>fs.existsSync(p));
const python=process.env.PYTHON||'python3';
fs.mkdirSync(out,{recursive:true});
const fixturePath=path.join(out,'fixture.json');
execFileSync(python,[path.join(root,'tests/make_timeline_sync_fixture.py'),fixturePath],{cwd:root,stdio:'inherit'});
const fixture=JSON.parse(fs.readFileSync(fixturePath,'utf8'));
// A day with two long rests, laid over the synthetic scene.
{const t=(h,m)=>new Date(2026,10,28,h,m).getTime()/1000,p=(startFrame,clips,first,last,rest,unclocked)=>({startFrame,endFrame:startFrame+9,clips,unclocked,first,last,rest});
 fixture.summary.sections=[p(0,86,t(9,12),t(10,40),null,0),p(120,41,t(12,5),t(12,50),5100,3),p(300,212,t(17,30),t(21,15),16800,0)];}
const profile=fs.mkdtempSync(path.join(os.tmpdir(),'timesync-replay-'));
const chrome=spawn(chromePath,['--headless','--no-sandbox','--disable-gpu','--no-first-run','--remote-debugging-port=0',
  '--user-data-dir='+profile,'about:blank'],{stdio:'ignore'});
const loopback=[127,0,0,1].join('.');
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const assert=(c,m)=>{if(!c)throw Error('ASSERT: '+m)};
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
 const evalJS=async expression=>{const x=await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
   if(x.exceptionDetails)throw Error(x.exceptionDetails.exception?.description||x.exceptionDetails.text);return x.result.value};
 const init=`window.fixture=${JSON.stringify(fixture)};window.hostCalls=[];window.TimeSyncPinnedSolver={repo:'/tmp',python:'/tmp/python'};
 window.cep={fs:{stat:p=>({err:0,data:{isDirectory:()=>false}}),readdir:()=>({err:0,data:[]}),readFile:p=>p.endsWith('SystemVersion.plist')?({err:0,data:'<key>ProductVersion</key><string>13.6.7</string>'}):p.endsWith('.xml')?({err:0,data:fixture.xml}):({err:3}),writeFile:()=>({err:0})}};
 window.__adobe_cep__={getSystemPath:()=>'/tmp',getHostEnvironment:()=>JSON.stringify({appSkinInfo:{},appVersion:window.mockPremiereVersion||'24.6.5'}),evalScript:(s,cb)=>{
   const name=s.split('(')[0];let args=[];try{args=JSON.parse('['+s.slice(s.indexOf('(')+1,s.lastIndexOf(')'))+']')}catch(e){}
   hostCalls.push({name,args});
   if(window.mockHostFailure){cb(JSON.stringify({ok:false,diagnostic:{code:'READ_ERROR',number:21,line:143},message:'fixture-private: /synthetic-home/fixture-private/Hidden Project.prproj'}));return}
   if(name==='timeSyncWorkspaceImportHere'){window.importDone=()=>cb(JSON.stringify({ok:true,opened:true,sequenceId:'out',main:'TimeSync-同步 回放',bin:'TimeSync 自动同步 回放'}));return}
   const result=name==='timeSyncWorkbenchReadV3'?fixture.snapshot:name==='timeSyncWorkspaceOpenResult'?{ok:true,name:'TimeSync-同步 回放',opened:true}:name==='timeSyncWorkspaceSections'?{ok:true,ids:args[3].map((s,i)=>s.id||'n'+hostCalls.length+i),problems:[],bin:'按时段 · 婚礼',binId:'b'}:name==='timeSyncWorkspaceKeepMedia'?{ok:true,problems:[]}:name==='timeSyncWorkspaceTakePlace'?{ok:true,name:'婚礼',backup:'婚礼（同步前）',moved:true}:{ok:true,selected:2};
   cb(JSON.stringify(result))}};`;
 await call('Page.enable');await call('Runtime.enable');
 await call('Page.addScriptToEvaluateOnNewDocument',{source:init});
 await call('Page.navigate',{url:'file://'+root+'/plugin/index.html'});await sleep(1200);
 await evalJS(`TimeSyncRunner.executable=()=>true;TimeSyncRunner.safePath=()=>true;window.exportCalls=[];
   document.getElementById('undo').click();TimeSyncRunner.exportXML=(_c,_cfg,_d,_o,plan,mode,opts)=>new Promise((resolve,reject)=>{
     exportCalls.push({mode,hasProgress:typeof opts.onProgress==='function',timelineSync:opts.timelineSync});
     window.feed=row=>opts.onProgress(row,false);window.live=rows=>opts.onLive(rows);
     window.exportDone=()=>resolve({xml:'/tmp/result.xml',summary:fixture.summary});
     window.watchCancel=setInterval(()=>{if(opts.cancel&&opts.cancel.requested){clearInterval(watchCancel);reject(TimeSyncWorkbench.userError('已取消，未导入任何结果。'))}},50)});
   `);await sleep(600);
 const layouts=[];
 async function capture(state){for(const width of [320,480,720]){
  await call('Emulation.setDeviceMetricsOverride',{width,height:900,deviceScaleFactor:1,mobile:false});await sleep(150);
  const audit=await evalJS(`(()=>{const w=innerWidth,issues=[];for(const e of document.querySelectorAll('body *')){if(e.tagName==='OPTION')continue;const r=e.getBoundingClientRect(),s=getComputedStyle(e);
   if(!r.width||!r.height||s.visibility==='hidden'||s.display==='none')continue;
   if(r.left<-.5||r.right>w+.5)issues.push({kind:'outside',element:e.id||e.className||e.tagName,left:r.left,right:r.right});
   for(let a=e.parentElement;a;a=a.parentElement){const as=getComputedStyle(a),ar=a.getBoundingClientRect();
    if((((as.overflowX==='hidden'||as.overflowX==='clip'||as.overflowX==='scroll'||as.overflowX==='auto')&&(r.left<ar.left-.5||r.right>ar.right+.5))||
        ((as.overflowY==='hidden'||as.overflowY==='clip'||as.overflowY==='scroll'||as.overflowY==='auto')&&(r.top<ar.top-.5||r.bottom>ar.bottom+.5)))){
     issues.push({kind:'clipped',element:e.id||e.className||e.tagName,ancestor:a.id||a.className||a.tagName});break}}}
   return {width:w,issues}})()`);
  const metrics=await call('Page.getLayoutMetrics');audit.contentHeight=Math.ceil((metrics.cssContentSize||metrics.contentSize).height);
  const shot=await call('Page.captureScreenshot',{format:'png',captureBeyondViewport:true,clip:{x:0,y:0,width,height:Math.min(audit.contentHeight,2400),scale:1}});
  fs.writeFileSync(path.join(out,state+'-'+width+'.png'),Buffer.from(shot.data,'base64'));layouts.push({state,...audit});
 }}
 const ui=()=>evalJS(`({percent:document.getElementById('folder-percent').textContent,stage:document.getElementById('folder-progress-stage').textContent,
   file:document.getElementById('folder-progress-file').textContent,time:document.getElementById('folder-progress-time').textContent,
   progressShown:!document.getElementById('folder-progress').hidden,cancelShown:!document.getElementById('folder-cancel').hidden,
   bodySync:document.body.classList.contains('folder-sync-active'),bodyDone:document.body.classList.contains('folder-complete-active'),
   title:document.getElementById('folder-title').textContent,source:document.getElementById('folder-workflow').dataset.source,
   status:document.getElementById('work-status').textContent,tracks:document.querySelectorAll('#folder-tracks .folder-track').length,clips:+document.getElementById('folder-map').dataset.clips,lit:+document.getElementById('folder-map').dataset.aligned,
   visibleDetails:[...document.querySelectorAll('main > details')].filter(d=>getComputedStyle(d).display!=='none').map(d=>d.id)})`);

 await capture('start');
 // 1. A normal run: events drive the screen; first half of the events.
 await evalJS(`document.getElementById('sync-timeline').click()`);await sleep(400);
 let s=await ui();
 assert(s.progressShown&&s.cancelShown&&s.bodySync,'progress screen shown at once '+JSON.stringify(s));
 assert(s.source==='timeline'&&s.tracks>=5,'track lanes for each camera '+JSON.stringify(s));
 assert(s.visibleDetails.length===0,'other sections hidden while syncing: '+s.visibleDetails);
 const events=fixture.events, half=Math.floor(events.length/2), live=fixture.live;
 // The engine's live stream arrives between the counters, as in the panel's own polling.
 const cut=live.findIndex(r=>r.e==='clocks'), locks=live.findIndex(r=>r.e==='lock');
 const matching=events.find(r=>r.stage==='match');
 await evalJS(`live(${JSON.stringify(live.slice(0,cut-3))});feed(${JSON.stringify({...matching,done:500})})`);await sleep(300);
 s=await ui();assert(/正在听每一段声音 \d+ \/ 9/.test(s.stage),'listening counter from measured clips: '+s.stage);
 await capture('listening');
 await evalJS(`live(${JSON.stringify(live.slice(cut-3,locks))});feed(${JSON.stringify({...matching,done:850})})`);await sleep(500);
 await capture('clocks');
 await sleep(1500);await evalJS(`live(${JSON.stringify(live.slice(locks))});feed(${JSON.stringify({...matching,done:930})})`);await sleep(900);
 s=await ui();assert(/已对上 \d+ 处/.test(s.stage)&&s.lit===8,'locks light the clips: '+JSON.stringify(s));
 const seen=[];
 for(const [i,row] of events.slice(0,half).entries()){await evalJS(`feed(${JSON.stringify(row)})`);seen.push(await ui());if(i%4===0)await sleep(20)}
 const stages=[...new Set(seen.map(x=>x.stage.split(' ')[0]))];
 assert(stages.includes('读取声音'),'stages named: '+stages);
 const pct=seen.map(x=>parseInt(x.percent));assert(pct.every((p,i)=>i===0||p>=pct[i-1]),'percent never goes back: '+pct);
 assert(seen[0].time.includes('预计'),'estimate from the first event: '+seen[0].time);
 await capture('syncing');
 await evalJS(`${JSON.stringify(events.slice(half))}.forEach(feed);exportDone()`);await sleep(900);
 s=await ui();assert(s.progressShown&&s.bodySync,'import screen follows '+JSON.stringify(s));
 await capture('importing');
 await evalJS(`importDone()`);await sleep(1800);
 s=await ui();
 assert(s.bodyDone&&s.title==='同步完成'&&!s.progressShown,'completion screen '+JSON.stringify(s));
 const done=await evalJS(`({aligned:document.getElementById('folder-aligned').textContent,review:document.getElementById('folder-unconfirmed').textContent,
   open:!document.getElementById('open-sync-result').hidden,groups:[...document.querySelectorAll('#folder-review-list > li > details > summary')].map(x=>x.textContent),
   opened:[...document.querySelectorAll('#folder-review-list > li > details')].map(d=>d.open),lanes:+document.getElementById('folder-map').dataset.clips,
   reviewLanes:+document.getElementById('folder-map').dataset.review})`);
 assert(s.status.includes(`；${done.review} 个待核片段`),'sentence and counter agree: '+s.status+' / '+done.review);
 assert(s.status.includes('「婚礼」已经是同步好的版本')&&s.status.includes('「婚礼（同步前）」'),'says where the result is: '+s.status);
 assert(Number(done.aligned)===8&&Number(done.review)===1,'8 aligned, 1 to confirm: '+JSON.stringify(done));
 assert(done.open&&done.groups.length===1&&done.groups[0].includes('机位E')&&done.opened.every(x=>!x),'review list grouped, collapsed: '+JSON.stringify(done));
 assert(done.lanes>0&&done.reviewLanes>=1,'tracks lit by real result: '+JSON.stringify(done));
 await capture('complete');
 const rows=()=>evalJS(`[...document.querySelectorAll('#day-list .day-open')].map(b=>b.textContent)`);
 assert(JSON.stringify(await rows())===JSON.stringify(['上午 09:12–10:40','下午 12:05–12:50','下午 17:30–21:15']),'sections listed: '+await rows());
 assert(await evalJS(`document.getElementById('next-review').textContent`)==='下一个待确认（共 1 个）','next to confirm');
 await evalJS(`document.getElementById('day-gap').value=100;document.getElementById('day-recut').click()`);await sleep(200);
 assert(JSON.stringify(await rows())===JSON.stringify(['上午 09:12–12:50','下午 17:30–21:15']),'another pause, without listening: '+await rows());
 await evalJS(`document.getElementById('day-gap').value=30;document.getElementById('day-recut').click()`);await sleep(200);
 assert((await rows()).length===3&&(await evalJS('exportCalls')).length===1,'back again');
 await evalJS(`document.getElementById('day-adjust').click()`);await capture('adjust');await evalJS(`document.getElementById('day-adjust').click()`);
 await evalJS(`document.querySelector('#folder-review-list > li > details').open=true;document.getElementById('folder-review').open=true`);
 await capture('review');
 await evalJS(`hostCalls.length=0;document.querySelector('#folder-review-list .review-item').click()`);await sleep(400);
 const located=await evalJS(`hostCalls.map(c=>c.name)`);
 assert(located.includes('timeSyncWorkspaceLocateClip'),'click locates the clip in Premiere: '+located);
 const locate=await evalJS(`hostCalls.find(c=>c.name==='timeSyncWorkspaceLocateClip').args`);
 assert(locate[2]==='out'&&/^\d+$/.test(locate[3])&&locate[4].endsWith('E0001.MP4'),'locate arguments '+JSON.stringify(locate));
 const called=await evalJS(`exportCalls`);assert(called.length===1&&called[0].mode==='sync'&&called[0].hasProgress&&called[0].timelineSync,'export asked for progress '+JSON.stringify(called));

 // 2. Cancel: back to a normal screen, nothing imported.
 await evalJS(`document.getElementById('folder-restart').click()`);await sleep(200);
 await evalJS(`hostCalls.length=0;document.getElementById('sync-timeline').click()`);await sleep(400);
 await evalJS(`${JSON.stringify(events.slice(0,6))}.forEach(feed)`);
 await evalJS(`document.getElementById('folder-cancel').click()`);await sleep(250);
 const mid=await ui();assert(/取消/.test(mid.stage),'cancel acknowledged on screen: '+mid.stage);
 await capture('cancelling');
 await sleep(900);
 s=await ui();
 const imports=await evalJS(`hostCalls.filter(c=>c.name==='timeSyncWorkspaceImportHere').length`);
 assert(imports===0,'cancel never imports');
 assert(!s.bodySync&&!s.progressShown&&/取消/.test(s.status),'normal screen with a cancel notice: '+JSON.stringify(s));
 await capture('cancelled');

 // Personal data from host replies and thrown engine errors stays off-screen.
 for(const version of ['24.6.5','25.6.4']){
   await evalJS(`window.mockPremiereVersion=${JSON.stringify(version)};window.mockHostFailure=true;
     document.getElementById('scope-timeline').click()`);
   s=await ui();
   assert(s.status.includes('TimeSync 2.0.7 · Premiere '+version+' · macOS 13.6.7\nREAD_ERROR · 21 · L143')&&
     !/fixture-private|Hidden Project|synthetic-home/.test(s.status),'redacted host error with versions: '+s.status);
   await capture('error-premiere-'+version);
 }
 await evalJS(`window.mockHostFailure=false;TimeSyncRunner.exportXML=async()=>{throw Object.assign(TimeSyncWorkbench.userError(
   'TimeSync 引擎执行失败，请确认素材可读并重试。',
   {exit:1,exception:'KeyError',module:'folder_sync',line:383}),{secret:'fixture-private /synthetic-home/Hidden Project'})};
   document.getElementById('sync-timeline').click()`);
 await sleep(450);
 s=await ui();
 assert(s.status.includes('TimeSync 2.0.7 · Premiere 25.6.4 · macOS 13.6.7\nEXIT 1 · KeyError · folder_sync:383')&&
   !/fixture-private|Hidden Project|synthetic-home/.test(s.status),'redacted engine error with versions: '+s.status);
 await capture('error-engine');

 fs.writeFileSync(path.join(out,'layout.json'),JSON.stringify({source:'real engine events and report for synthetic current-sequence sync; simulated Premiere',layouts},null,2));
 const issues=layouts.reduce((n,x)=>n+x.issues.length,0);
 console.log('screenshots:',layouts.length,'layout issues:',issues,'dir:',out);
 if(issues)console.log(JSON.stringify(layouts.filter(x=>x.issues.length),null,1));
 process.exitCode=issues?1:0;
 sock.close();
}finally{
 if(chrome.exitCode===null&&chrome.signalCode===null){
  chrome.kill('SIGTERM');
  await new Promise(resolve=>chrome.once('exit',resolve));
 }
 fs.rmSync(profile,{recursive:true,force:true});
}})().catch(e=>{console.error(e);process.exitCode=1});
