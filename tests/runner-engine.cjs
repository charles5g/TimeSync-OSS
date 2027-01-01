const assert=require('node:assert/strict');
const R=require('../plugin/workbench-runner.js');

const engine='/Library/Application Support/TimeSync/engine/timesync';
const python='/usr/bin/python3', repo='/repo', work='/work';
const estimate=repo+'/engine/manual_sync.py';
const sync=repo+'/export/manual_timeline.py';
const folder=repo+'/export/folder_sync.py';
const plan={version:2,source:{scope:'timeline',items:[]},chapters:[],manualOffsetsFrames:{}};
const payload={...plan,execution:{status:'no_matches',method:'waveform',tickRate:'254016000000',matches:[],unknown:[]}};
const options={now:()=>42,delay:queueMicrotask,onProgress(){}};
const progress=path=>['--progress',path+'.progress.jsonl','--cancel',path+'.cancel.json'];
const jobs=[
  {command:'estimate',legacy:[python,estimate],run:(c,cfg)=>R.launch(c,cfg,work,plan,options),
    args:id=>[work+'/analysis-'+id+'-draft.json','--output',work+'/analysis-'+id+'-result.json']},
  {command:'sync',legacy:[python,sync],run:(c,cfg)=>R.exportXML(c,cfg,work,'/exports',plan,'chronology',{...options,outputHere:true}),
    args:id=>{
      const name='/TimeSync-chronology-'+id, report='/exports'+name+'-review.json';
      return [work+name+'-draft.json','/exports'+name+'.xml','--mode','chronology','--report',report,'--output-here',...progress(report)];
    }},
  {command:'scan',legacy:[python,folder,'scan'],run:(c,cfg)=>R.folderScan(c,cfg,work,'/clips',30,{...options,selectedFolders:['-A','机位 B']}),
    args:id=>{
      const output=work+'/folder-scan-'+id+'.json';
      return ['/clips','--gap-minutes','30','--output',output,'--include-dir=-A','--include-dir=机位 B',...progress(output)];
    }},
  {command:'build',legacy:[python,folder,'build'],run:(c,cfg)=>R.folderBuild(c,cfg,work,plan,options),
    args:id=>{
      const report=work+'/folder-report-'+id+'.json';
      return [work+'/folder-plan-'+id+'.json',work+'/TimeSync-chronology-'+id+'.xml','--report',report,...progress(report)];
    }},
];

function adapter(paths) {
  const files=new Map(paths.map(p=>[p,'']));
  const calls=[];
  const cep={
    fs:{
      stat:p=>p===work||files.has(p)?{err:0,data:{isFile:()=>files.has(p),isDirectory:()=>p===work}}:{err:3},
      readFile:p=>files.has(p)?{err:0,data:files.get(p)}:{err:3},
      writeFile(p,data){files.set(p,data);return {err:0};},
    },
    process:{
      createProcess(...args){calls.push(args);return {err:0,data:1};},
      isRunning:()=>({err:0,data:false}),
    },
  };
  return {cep,files,calls};
}

(async()=>{
  for(const job of jobs) {
    for(const config of [{engine},{repo,python}]) {
      const prefix=config.engine?[engine,job.command]:job.legacy;
      const paths=config.engine?[engine]:[python,estimate,sync,folder];
      const {cep,files,calls}=adapter(paths);
      assert(R.executable(cep,config));
      const done=job.run(cep,config);
      assert.equal(calls.length,1);
      const id=calls[0].slice(prefix.length).join('\n').match(/42-[a-z0-9]{1,8}/)[0];
      const args=job.args(id);
      assert.deepEqual(calls[0],[...prefix,...args]);
      const input=args.find(p=>p.endsWith('-draft.json')||p.includes('/folder-plan-'));
      if(input) assert.deepEqual(JSON.parse(files.get(input)),plan);
      const xml=args.find(p=>p.endsWith('.xml'));
      if(xml) files.set(xml,'<xmeml/>');
      const output=args[args.indexOf(xml?'--report':'--output')+1];
      files.set(output,JSON.stringify(job.command==='estimate'?payload:{}));
      await done;
    }
    const {cep,calls}=adapter([python,estimate,sync,folder]);
    assert.throws(()=>job.run(cep,{engine,repo,python}),{message:R.ENGINE_MISSING});
    assert.equal(calls.length,0);
    await assert.rejects(job.run(adapter([engine]).cep,{engine}),error=>{
      assert.doesNotMatch(error.message,/Python|NumPy|SciPy|FFmpeg|FFprobe/);
      return true;
    });
  }
  console.log('Runner launch arguments, file protocol, and missing engine in both modes: PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
