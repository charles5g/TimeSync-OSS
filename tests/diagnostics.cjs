const assert=require('node:assert/strict');
const M=require('../plugin/workbench-model');
const R=require('../plugin/workbench-runner');
const hidden='/synthetic-home/privateuser/hidden project.mov';

async function check(result, suffix, status, startErr=0) {
  const launcher='/fixture/launch_engine.sh';
  const engine='/fixture/timesync';
  const cep={
    fs:{
      stat(file){return file===engine||file===launcher&&status!=null?{err:0,data:{isFile:()=>true}}:file==='/fixture'?{err:0,data:{isDirectory:()=>true}}:{err:3}},
      writeFile(){return {err:0}},
      readFile(file){
        if(file.endsWith('.status'))return {err:0,data:String(status)};
        if(file.includes('diagnostic-'))return {err:0,data:JSON.stringify(result)};
        return {err:3};
      }
    },
    process:{createProcess:()=>({err:startErr,data:1}),isRunning:()=>({err:0,data:false})}
  };
  if(status==null&&!startErr)cep.process.processResult=()=>({err:0,data:result});
  await assert.rejects(async()=>R.folderScan(cep,{engine},'/fixture','/fixture/media',2,{delay:fn=>fn()}),error=>{
    const message=M.panelError(error);
    assert.ok(message.endsWith(suffix),message);
    assert.doesNotMatch(message,/privateuser|hidden project|synthetic-home/);
    return true;
  });
}

(async()=>{
  const exception={exception:'KeyError',module:'folder_sync',line:383,message:hidden};
  await check({...exception,exit:1},'EXIT 1 · KeyError · folder_sync:383');
  await check(exception,'EXIT 1 · KeyError · folder_sync:383',1);
  await check(exception,'SIGNAL 9 · KeyError · folder_sync:383',137);
  await check({signal:15,message:hidden},'SIGNAL 15');
  await check({},'ENGINE_NOT_FOUND',127);
  await check({},'ENGINE_NOT_EXECUTABLE',126);
  await check({},'ENGINE_NOT_FOUND',undefined,3);
  await check({},'ENGINE_NOT_EXECUTABLE',undefined,5);
  await check({exit:2,exception:hidden,module:hidden,line:hidden},'EXIT 2');
  assert.doesNotMatch(M.panelError(M.userError('错误',{code:hidden,number:hidden,line:hidden})),/privateuser/);
  console.log('Safe diagnosis branches passed');
})().catch(error=>{console.error(error);process.exitCode=1});
