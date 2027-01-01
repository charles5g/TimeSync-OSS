const assert=require('node:assert/strict');
const {performance}=require('node:perf_hooks');
const R=require('../plugin/workbench-runner.js');

const row={stage:'audio',elapsed:4,done:1,total:3};
const prefix=JSON.stringify(row)+'\n';
assert.deepEqual(R.readProgress({fs:{readFile:()=>({err:0,data:prefix+'{"torn":'})}},'/progress',null),row);

const timings=[];
const payload=prefix.repeat(3000);
for(let i=0;i<200;i++) {
  const start=performance.now();
  R.readProgress({fs:{readFile:()=>({err:0,data:payload})}},'/progress',null);
  timings.push(performance.now()-start);
}
timings.sort((a,b)=>a-b);
console.log('JSONL in-memory read/parse p95 ms:',timings[189].toFixed(4));

(async()=>{
  let t=0,running=true,seen=0,requests=0;
  const opts={now:()=>t,delay:(f,ms)=>{t+=ms;setImmediate(f);},cancel:{requested:false},
              onProgress(value){seen++;assert.equal(value.done,1);opts.cancel.requested=true;}};
  const cep={fs:{stat:p=>p === '/output' || p.endsWith('.py') || p.endsWith('python3')
      ? {err:0,data:{isDirectory:()=>p==='/output',isFile:()=>p!=='/output'}}:{err:3},
    readFile:p=>{assert(p.endsWith('.progress.jsonl'));return {err:0,data:prefix};},
    writeFile:p=>{if(p.endsWith('.cancel.json')){requests++;running=false;}return {err:0};}},
    process:{createProcess:()=>({err:0,data:1}),isRunning:()=>({err:0,data:running}),
             terminate:()=>{throw new Error('Expected group-aware cancel marker');}}};
  await assert.rejects(R.folderBuild(cep,{repo:'/repo',python:'/usr/bin/python3'},'/output',{},opts),/已取消/);
  assert.equal(seen,1);
  assert.equal(requests,1);
  // Premiere keeps saying the process runs (seen on a real Mac) or cannot tell: the job's end line decides.
  for(const answer of [{err:0,data:true},{err:102}]) {
    t=0;let polls=0,files={},stages=[];
    const ok={err:0,data:{isDirectory:()=>false,isFile:()=>true}};
    const stuck={fs:{stat:p=>p==='/output'?{err:0,data:{isDirectory:()=>true}}:p.endsWith('.py')||p.endsWith('python3')||p.endsWith('.xml')&&polls>1?ok:{err:3},
      readFile:p=>p.endsWith('.live')?{err:3}:p.endsWith('.progress.jsonl')?{err:0,data:prefix+(polls>3?JSON.stringify({stage:'end',elapsed:4,done:1,total:1})+'\n':'')}:{err:0,data:'{"overlaps":7}'},
      writeFile:()=>({err:0})},process:{createProcess:()=>({err:0,data:1}),isRunning:()=>{polls++;return answer;},terminate(){throw Error('must not kill');}}};
    const done=await R.folderBuild(stuck,{repo:'/repo',python:'/usr/bin/python3'},'/output',{},
      {now:()=>t,delay:(f,ms)=>{t+=ms;setImmediate(f);},onProgress:r=>stages.push(r.stage)});
    assert.equal(done.summary.overlaps,7);assert(polls<8&&!stages.includes('end'),polls+' '+stages);
  }
  console.log('A finished job is taken over at once even if Premiere still reports it running.');
  // Same through launch_engine.sh (packaged Premiere panel): the status file or the end line decides.
  const failed=[];
  for(const answer of [{err:0,data:true},{err:102}]) for(const name of ['status+end','end only','scan','exit 1','cancel']) {
    let time=0,polls=0,ended=null,asked=null;const cancel={requested:false};
    const file={err:0,data:{isDirectory:()=>false,isFile:()=>true}};
    // The launcher's number is complete only with its newline.
    const status=()=>name==='end only'?null:name==='cancel'?(asked!==null&&polls>asked?'0\n':null):
      polls<2?null:polls<4?'1':name==='exit 1'?'1\n':'0\n';
    const dir='/output/'+name.replace(/\W/g,'-')+(answer.err||'');   // a failed case must not block the next
    const launched={fs:{stat:p=>p===dir?{err:0,data:{isDirectory:()=>true}}:
        p==='/fixture/timesync'||p==='/fixture/launch_engine.sh'||p.endsWith('.xml')&&polls>1?file:{err:3},
      readFile:p=>{
        if(p.endsWith('.status'))return status()===null?{err:3}:{err:0,data:status()};
        if(p.endsWith('.live')||p.includes('diagnostic-'))return {err:3};
        if(p.endsWith('.progress.jsonl')) {
          if(name==='cancel'||polls<=3)return {err:0,data:prefix};
          if(ended===null)ended=time;
          return {err:0,data:prefix+JSON.stringify({stage:'end',elapsed:4,done:1,total:1})+'\n'};
        }
        return name==='exit 1'||name==='scan'&&status()!=='0\n'?{err:3}:{err:0,data:'{"overlaps":7}'};
      },
      writeFile:p=>{if(p.endsWith('.cancel.json'))asked=polls;return {err:0};}},
      process:{createProcess:(...a)=>{assert.equal(a[1],'/fixture/launch_engine.sh');return {err:0,data:1};},
               isRunning:()=>{polls++;return answer;},terminate(){throw Error('must not kill');}}};
    const clock={cancel,now:()=>time,delay:(f,ms)=>{time+=ms;setImmediate(f);}};
    const config={engine:'/fixture/timesync'};
    try {
      const job=name==='scan'||name==='exit 1'?
        R.folderScan(launched,config,dir,'/media',2,clock):
        R.folderBuild(launched,config,dir,{},{...clock,onProgress:()=>{if(name==='cancel')cancel.requested=true;}});
      if(name==='exit 1')await assert.rejects(job,e=>e.diagnostic.exit===1);
      else if(name==='cancel')await assert.rejects(job,e=>e.diagnostic?.code==='ENGINE_CANCELLED');
      else {const done=await job;assert.equal((done.summary||done).overlaps,7);}
      if(name==='end only')assert(time-ended>=2000&&time-ended<=2500,'waited '+(time-ended)+' ms after end');
      else assert(polls<8,polls+' polls');
      console.log('  ok   launcher',name,JSON.stringify(answer),polls+' polls',time+' ms');
    } catch(e) {
      failed.push(name+' '+JSON.stringify(answer));
      console.log('  FAIL launcher',name,JSON.stringify(answer),polls+' polls',time+' ms:',e.message.split('\n')[0]);
    }
  }
  assert.deepEqual(failed,[]);
  console.log('Launcher jobs finish on the status file or the end line.');
  console.log('Folder progress ignores incomplete JSONL and cancellation bypasses import.');
})().catch(e=>{console.error(e);process.exitCode=1;});
