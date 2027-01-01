const {readFileSync,statSync,writeFileSync,mkdirSync,mkdtempSync,existsSync,lstatSync} = require('node:fs');
const {spawn,spawnSync}=require('node:child_process');
const {join,resolve}=require('node:path');
const {tmpdir}=require('node:os');
const assert=require('node:assert/strict');
const R=require('../plugin/workbench-runner.js');
const fixture=process.argv[2];
if(!fixture){console.log('Pass the generated acceptance fixture directory to run integration');process.exit(0);}
const cfg={repo:resolve('.'), python:spawnSync('which',['python3'],{encoding:'utf8'}).stdout.trim()};
const plan=JSON.parse(readFileSync(join(fixture,'input.json'),'utf8'));
const work=mkdtempSync(join(tmpdir(),'TimeSync-runner-'));
const returnError=e=>({err:e.code==='ENOENT'?3:6});
let count=0;
const children=new Map();
const cep={
  fs:{
    stat(path){try{return {err:0,data:statSync(path)}}catch(e){return returnError(e)}},
    makedir(path){try{mkdirSync(path);return {err:0}}catch(e){return returnError(e)}},
    readFile(path){try{return {err:0,data:readFileSync(path,'utf8')}}catch(e){return returnError(e)}},
    writeFile(path,data){try{writeFileSync(path,data,{flag:'wx'});return {err:0}}catch(e){return returnError(e)}},
  },
  process:{
    createProcess(executable,...args){
      assert.equal(executable,cfg.python);
      assert.match(args[0],/\/TimeSync\/(engine\/manual_sync\.py|export\/manual_timeline\.py)$/);
      const id=++count;
      const p=spawn(executable,args,{cwd:tmpdir(),env:{PATH:'/usr/bin:/bin',HOME:process.env.HOME},stdio:['ignore','ignore','pipe']});
      const state={running:true,stderr:''};children.set(id,state);
      p.stderr.on('data',b=>state.stderr+=b);
      p.on('error',err=>{state.running=false;state.stderr+=String(err)});
      p.on('exit',()=>{state.running=false;if(state.stderr)console.error(state.stderr)});
      return {err:0,data:id};
    },
    isRunning(id){return {err:0,data:children.get(id).running};},
  }
};
(async()=>{
 assert(R.executable(cep,cfg));
 assert(!R.executable(cep,{...cfg,python:'/bin/sh'}));
 const analysis=await R.launch(cep,cfg,join(work,'jobs'),plan);
 assert.equal(analysis.execution.status,'partial');
 assert.equal(analysis.execution.matches.length,2);
 assert.equal(analysis.execution.matches.find(r=>r.itemId==='rec').relativeStartTicks,'317520000000');
 assert(analysis.execution.unknown.length>0);
 assert.throws(()=>R.validate(analysis.payload,{...plan,chapters:[]}),/不属于/);
 const cut=await R.exportXML(cep,cfg,join(work,'jobs'),work,analysis.payload,'sync');
 assert(existsSync(cut.xml));
 assert.equal(cut.summary.matched_input_count,3);
 assert.match(readFileSync(cut.xml,'utf8'),/<start>31<\/start>/);
 const chapters=await R.exportXML(cep,cfg,join(work,'jobs'),work,plan,'chapters');
 assert.equal(chapters.summary.chapters.length,2);
 assert.match(readFileSync(chapters.xml,'utf8'),/00-TimeSync 分段总序列/);
 assert.throws(()=>R.freshFile(cep.fs,chapters.report,{}),/不能覆盖/);
 console.log('CEP-adapter simulation ran real Python CLIs: +1.25 s, three placed track items, unrelated audio deferred; two chapters and live nested references');
})().catch(e=>{console.error(e);process.exitCode=1;});
