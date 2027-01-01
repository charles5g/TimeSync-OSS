const assert=require('node:assert/strict');
const R=require('../plugin/workbench-runner.js');
const cfg={repo:'/repo',python:'/usr/bin/python3'};
function fakeCep(refuse=false) {
  const killed=[]; let running=true;
  return {killed,cep:{
    fs:{stat:p=>{const file=p.endsWith('.py')||p===cfg.python;
          return file||p==='/work'?{err:0,data:{isFile:()=>file,isDirectory:()=>!file}}:{err:3};},
        writeFile:()=>({err:0})},
    process:{createProcess:()=>({err:0,data:7}),isRunning:()=>({err:0,data:running}),terminate:id=>{killed.push(id);if(refuse)throw Error("stop refused");running=false;}}
  }};
}
async function expire(deadlineMs) {
  const {cep,killed}=fakeCep(); let t=0;
  const options={now:()=>t,delay:(f,ms)=>{t+=ms;setImmediate(f);},outputHere:true};
  if(deadlineMs) options.deadlineMs=deadlineMs;
  const plan={chapters:[],execution:{matches:[{}]}};
  await assert.rejects(R.exportXML(cep,cfg,'/work','/work',plan,'sync',options),
    new RegExp('超过 '+Math.round((deadlineMs||720000)/60000)+' 分钟，已停止'));
  assert.deepEqual(killed,[7]);
  return t;
}
(async()=>{
  assert(await expire()<=720000+1000);
  const t=await expire(20*60*1000);
  assert(t>720000&&t<=1200000+1000);
  const scan=fakeCep(); let scanClock=0;
  await assert.rejects(R.folderScan(scan.cep,cfg,'/work','/media',30,
    {now:()=>scanClock,delay:f=>{scanClock+=60*60*1000;setImmediate(f);}}),/超过 360 分钟，已停止/);
  assert.deepEqual(scan.killed,[7]);
  const {cep}=fakeCep(true); let clock=0;
  const opts={now:()=>clock,delay:(f,ms)=>{clock+=ms;setImmediate(f);},deadlineMs:1000};
  const go=()=>R.exportXML(cep,cfg,'/blocked','/blocked',{execution:{matches:[{}]}},'sync',opts);
  cep.fs.stat=p=>p==='/blocked'||p.endsWith('.py')||p===cfg.python
    ?{err:0,data:{isFile:()=>p!=='/blocked',isDirectory:()=>p==='/blocked'}}:{err:3};
  await assert.rejects(go(),/尚未确认停止/);
  assert.throws(go,/未启动第二次/);
  console.log('Runner timeout: default 12 min, honours deadlineMs, terminates the process: PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
