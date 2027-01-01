(function(root,factory) {
  const api=factory(root);
  if(typeof module==='object'&&module.exports) module.exports=api;
  else root.TimeSyncRunner=api;
})(typeof window==='undefined'?globalThis:window,function(root) {
  'use strict';
  const userError=(message,diagnostic)=>Object.assign(Error(message),{publicMessage:message,diagnostic});
  const standalone=root.TimeSyncHost?.id==='app';
  const resultStatuses=['planned','partial','no_matches'];
  const ENGINE_MISSING='未找到 TimeSync 引擎，请重新运行安装包。';
  const safePath=p=>typeof p==='string' && (p.startsWith('/')||(standalone&&/^[a-z]:\//i.test(p))) && !p.split('/').includes('..') && !/[\x00-\x1f]/.test(p);
  function fileHere(fs,path) {
    if(!safePath(path)) return false;
    const s=fs.stat(path);
    return !!(s && s.err===0 && s.data && s.data.isFile());
  }
  function executable(cep,config) {
    if(!cep||!cep.fs||!cep.process||!config) return false;
    if(config.engine) return fileHere(cep.fs,config.engine);
    if(!safePath(config.repo)||!safePath(config.python)) return false;
    if(!/\/python3(?:\.\d+)?$/.test(config.python)) return false;
    return fileHere(cep.fs,config.repo+'/engine/manual_sync.py') && fileHere(cep.fs,config.python);
  }
  function command(cep,config,subcommand,script,missing,...scriptArgs) {
    if(!executable(cep,config)) throw userError(config&&config.engine?ENGINE_MISSING:missing,{code:"ENGINE_NOT_FOUND"});
    if(config.engine) return [config.engine,subcommand];
    const path=config.repo+'/'+script;
    if(!fileHere(cep.fs,path)) throw userError(missing);
    return [config.python,path,...scriptArgs];
  }
  function validate(payload,oldPlan) {
    if(!payload||payload.version!==2||JSON.stringify(payload.source)!==JSON.stringify(oldPlan.source)||
       JSON.stringify(payload.manualOffsetsFrames)!==JSON.stringify(oldPlan.manualOffsetsFrames)||
       JSON.stringify(payload.chapters)!==JSON.stringify(oldPlan.chapters)||
       JSON.stringify(payload.analysisItemIds||[])!==JSON.stringify(oldPlan.analysisItemIds||[])||
       (payload.referenceId||'')!==(oldPlan.referenceId||''))
      throw userError('结果不属于此素材版本或当前草稿，未载入');
    const ex=payload.execution;
    if(!ex||!resultStatuses.includes(ex.status)||ex.method!=='waveform'||ex.tickRate!=='254016000000'||
       !Array.isArray(ex.matches)||!Array.isArray(ex.unknown))
      throw userError('分析结果格式无法识别，未载入');
    const known=new Set(oldPlan.source.items.map(x=>x.id)), seen=new Set();
    const validTicks=t=>typeof t==='string'&&/^-?[0-9]{1,20}$/.test(t);
    if(ex.anchorId&&!known.has(ex.anchorId)) throw userError('结果参照不在当前素材范围');
    if(ex.anchorId) seen.add(ex.anchorId);
    for(const r of ex.matches) {
      if(!known.has(r.itemId)||seen.has(r.itemId)||r.referenceId!==ex.anchorId||
         !validTicks(r.relativeStartTicks)||!validTicks(r.sourceDeltaTicks)||!Number.isFinite(r.score)||
         !Number.isFinite(r.overlapSeconds)||r.overlapSeconds<=0) throw userError('同步建议的来源或数值无效');
      seen.add(r.itemId);
    }
    const direct=new Set(ex.matches.filter(r=>!r.bridgeId).map(r=>r.itemId));
    for(const r of ex.matches) {
      if(r.bridgeId!=null&&(!direct.has(r.bridgeId)||r.bridgeId===r.itemId))
        throw userError('外录桥接缺少独立匹配证据，未载入');
    }
    for(const r of ex.unknown) {
      if(!known.has(r.itemId)||seen.has(r.itemId)||typeof r.reason!=='string')
        throw userError('待核记录不属于当前素材');
      seen.add(r.itemId);
    }
    return ex;
  }
  function freshFile(fs,path,value) {
    if(!safePath(path)||!path.endsWith('.json')||fs.stat(path).err!==3)
      throw userError('不能覆盖已有文件，也无法确认这个 JSON 路径可用于新文件');
    if(fs.writeFile(path,JSON.stringify(value,null,2)).err!==0) throw userError('未能写入新的本机 JSON 文件');
  }
  function directory(fs,dir) {
    const got=fs.stat(dir);
    if(got.err===0 && got.data.isDirectory()) return;
    if(got.err!==3||fs.makedir(dir).err!==0) throw userError('无法新建 TimeSync 本机分析目录');
  }
  const lingering=new Map();
  function probeProcess(cep,id) {
    try {
      const s=cep.process.isRunning(id);
      return s&&s.err===0&&typeof s.data==='boolean'?s.data:null;
    } catch(e) {return null;}
  }
  function startProcess(cep,config,dir,args) {
    const id=lingering.get(dir);
    if(id!=null) {
      if(probeProcess(cep,id)!==false) throw userError('上一次任务仍在运行或未确认停止，未启动第二次。');
      lingering.delete(dir);
    }
    const launcher=config.engine?.replace(/[^/]+$/, 'launch_engine.sh');
    const native=typeof cep.process.processResult==='function';
    const wrapped=!native&&launcher&&fileHere(cep.fs,launcher);
    const detail=wrapped?dir+'/diagnostic-'+uniqueId()+'.json':null;
    const status=wrapped?detail+'.status':null;
    const p=wrapped?
      cep.process.createProcess('/bin/bash',launcher,status,args[0],'--diagnostic',detail,...args.slice(1)):
      cep.process.createProcess(...args);
    if(!p||p.err!==0||!p.data) {
      const host=root.TimeSyncHost?.name||'Premiere';
      const code=p?.err===3?'ENGINE_NOT_FOUND':p?.err===5?'ENGINE_NOT_EXECUTABLE':'ENGINE_START';
      throw userError(host+(config.engine?' 未能启动 TimeSync 引擎':' 未能启动本机 Python 进程'),{code});
    }
    return {...p,detail,status};
  }
  function jsonFile(cep,path) {
    try {
      const file=cep.fs.readFile(path);
      if(file.err===0&&typeof file.data==='string')return JSON.parse(file.data);
    } catch(e) {}
    return null;
  }
  function processFailure(cep,p,error) {
    let result;
    try {result=cep.process.processResult?.(p.data)?.data;} catch(e) {}
    const exit=p.status?jsonFile(cep,p.status):result?.exit;
    const probe=p.detail?jsonFile(cep,p.detail):null;
    const details=probe||(result?.exception?result:null)||error?.diagnostic||{};
    const code=result?.code||(p.status&&exit===127?'ENGINE_NOT_FOUND':p.status&&exit===126?'ENGINE_NOT_EXECUTABLE':null);
    if(code)return userError(code==='ENGINE_NOT_FOUND'?ENGINE_MISSING:code==='ENGINE_NOT_EXECUTABLE'?
      '无法执行 TimeSync 引擎，请检查执行权限。':'无法启动 TimeSync 引擎。',{code});
    const signal=result?.signal||(p.status&&Number.isInteger(exit)&&exit>128&&exit<193?exit-128:null);
    if(signal)return userError('TimeSync 引擎已被系统终止。',{...details,signal});
    if(Number.isInteger(exit)&&exit!==0)
      return userError('TimeSync 引擎执行失败，请确认素材可读并重试。',{...details,exit});
    return userError(error?.publicMessage||'无法读取 TimeSync 引擎输出。',{
      ...details,exit:Number.isInteger(exit)?exit:undefined,code:details.exception?undefined:'ENGINE_STATUS'
    });
  }
  function readProgress(cep,path,previous) {
    const file=cep.fs.readFile(path);
    if(!file||file.err!==0||typeof file.data!=='string') return previous;
    const end=file.data.lastIndexOf('\n');
    if(end<0) return previous;
    const start=file.data.lastIndexOf('\n',end-1);
    try {
      const row=JSON.parse(file.data.slice(start+1,end));
      if(typeof row.stage==='string'&&Number.isFinite(row.elapsed)&&Number.isFinite(row.done)&&
         Number.isFinite(row.total)&&row.total>=row.done) return row;
    } catch(e) {}
    return previous;
  }
  // Complete new lines of the engine's live stream (see engine/live.py) since the last read.
  function readLive(cep,path,state) {
    const file=cep.fs.readFile(path);
    if(!file||file.err!==0||typeof file.data!=='string')return [];
    const end=file.data.lastIndexOf('\n')+1, rows=[];
    for(const line of file.data.slice(state.at,end).split('\n')) {
      if(line)try {rows.push(JSON.parse(line));} catch(e) {}
    }
    state.at=Math.max(state.at,end);
    return rows;
  }
  function progressArgs(options,output) {
    return options&&options.onProgress ? ['--progress',output+'.progress.jsonl','--cancel',output+'.cancel.json'] : [];
  }
  function waitFor(cep,p,options,check,dir) {
    const now=options&&options.now||Date.now;
    const delay=options&&options.delay||((f,ms)=>setTimeout(f,ms));
    const limit=options&&options.deadlineMs||720000;
    return new Promise((resolve,reject)=>{
      const start=now();
      const live={at:0};
      function pump() {
        if(!options||!options.onLive||!options.progressPath||cancelled)return;
        try {const rows=readLive(cep,options.progressPath+'.live',live);if(rows.length)options.onLive(rows);} catch(e) {}
      }
      let silent=0;                  // polls in a row without a usable answer about the process
      let stopAt=null, cancelled=false, progress=null, lastChange=start, lastRecord=start, endAt=null;
      function poll() {
        let state=probeProcess(cep,p.data);
        silent=state===null?silent+1:0;
        // The launcher writes the exit status, newline last: the engine has exited.
        const status=p.status?cep.fs.readFile(p.status):null;
        if(status&&status.err===0&&/^\d+\n$/.test(status.data))state=false;
        pump();
        const next=options&&options.onProgress&&options.progressPath?readProgress(cep,options.progressPath,progress):null;
        // The job's own last line outranks Premiere's opinion of the process.
        if(next&&next.stage==='end'&&!standalone&&!cep.process.processResult) {
          if(endAt===null)endAt=now();
          if(!p.status||now()-endAt>=2000)state=false;     // the launcher gets 2 s to write its status
        }
        else if(next&&next.stage!=='end'&&!cancelled) {
          if(next!==progress&&(!progress||next.elapsed!==progress.elapsed)) {
            if(!next.heartbeat||!progress)lastChange=now();
            lastRecord=now(); progress=next;
          }
          options.onProgress(progress,now()-lastChange>=5000||now()-lastRecord>=3000);
        }
        if(state===null&&silent>=20&&now()-lastRecord>=5000)state=false;   // gone, and nothing new for a while
        if(stopAt===null&&options&&options.cancel&&options.cancel.requested) {
          cancelled=true;stopAt=now();
          try {freshFile(cep.fs,options.cancelPath,{cancel:true});} catch(e) {
            try {cep.process.terminate(p.data);} catch(ignore) {}
          }
        }
        if(stopAt!==null) {
          if(state===false) {
            const failure=userError(cancelled?(standalone?'已取消。':'已取消，未导入任何结果。'):
              '本机处理超过 '+Math.round(limit/60000)+' 分钟，已停止，未应用任何结果',{code:cancelled?'ENGINE_CANCELLED':'ENGINE_TIMEOUT'});
            if(options?.finishPublishedExport) {
              // Publication may win the race with cancellation. The finished receipt is authoritative.
              resolve(Promise.resolve().then(check).catch(()=>{throw failure;}));
            } else reject(failure);
          } else if(standalone&&now()-stopAt>=3000&&now()-stopAt<6000) {
            try {cep.process.terminate(p.data);} catch(e) {}
            delay(poll,500);
          } else if(now()-stopAt>=(standalone?6000:3000)) {
            lingering.set(dir,p.data);
            if(standalone) { reject(userError('尚未确认任务已停止，确认结束前不会重跑。')); return; }
            reject(userError(cancelled?'已请求取消，尚未确认停止；未导入，确认结束前不会重跑。':'任务超时，尚未确认停止；未导入，确认结束前不会重跑。'));
          } else delay(poll,500);
          return;
        }
        if(state===false) {
          try {resolve(check());} catch(e) {reject(processFailure(cep,p,e));}
          return;
        }
        if(now()-start>limit) {
          stopAt=now();
          try {
            if(options&&options.cancelPath)freshFile(cep.fs,options.cancelPath,{cancel:true});
            else cep.process.terminate(p.data);
          } catch(e) {}
        }
        delay(poll,options&&options.onLive?250:500);
      }
      delay(poll,250);
    });
  }
  function launch(cep,config,dir,plan,options) {
    const args=command(cep,config,'estimate','engine/manual_sync.py','未配置可用的 TimeSync 目录或 Python 3');
    if(!safePath(dir)) throw userError('本机应用数据目录无法识别');
    directory(cep.fs,dir);
    const now=options&&options.now||Date.now;
    const id='analysis-'+now()+'-'+Math.random().toString(36).slice(2,10);
    const input=dir+'/'+id+'-draft.json',output=dir+'/'+id+'-result.json';
    freshFile(cep.fs,input,plan);
    if(cep.fs.stat(output).err!==3) throw userError('本机分析结果命名冲突，请重试');
    const p=startProcess(cep,config,dir,[...args,input,'--output',output]);
    return waitFor(cep,p,options,()=>{
      const file=cep.fs.readFile(output);
      if(file.err!==0) throw userError(config.engine?'TimeSync 引擎未输出分析结果。':'本机分析未输出结果，请检查 Python 的 NumPy、SciPy 和 FFmpeg 环境');
      const payload=JSON.parse(file.data);
      return {payload,execution:validate(payload,plan)};
    },dir);
  }
  function exportXML(cep,config,dir,outputDir,plan,mode,options) {
    const args=command(cep,config,'sync','export/manual_timeline.py','未找到可用的本机序列生成器');
    if(!safePath(dir)||!safePath(outputDir)) throw userError('输出目录无法识别');
    if(!['chapters','sync','chronology'].includes(mode)) throw userError('不支持该输出模式');
    if(mode==='chapters'&&!plan.chapters.length) throw userError('至少先添加一个分段');
    if(mode==='sync'&&!(plan.source&&plan.source.scope==='timeline')&&!(plan.execution&&plan.execution.matches&&plan.execution.matches.length)) throw userError('至少需要一组波形候选');
    directory(cep.fs,dir);
    const now=options&&options.now||Date.now;
    const id='TimeSync-'+mode+'-'+now()+'-'+Math.random().toString(36).slice(2,10);
    const input=dir+'/'+id+'-draft.json', xml=outputDir+'/'+id+'.xml', report=outputDir+'/'+id+'-review.json';
    if(cep.fs.stat(xml).err!==3||cep.fs.stat(report).err!==3) throw userError('XML 和报告必须使用新文件名');
    freshFile(cep.fs,input,plan);
    args.push(input,xml,'--mode',mode,'--report',report);
    if(options&&options.outputHere) {
      args.push('--output-here');
    }
    const extra=progressArgs(options,report);
    args.push(...extra);
    const p=startProcess(cep,config,dir,args);
    return waitFor(cep,p,{...options,progressPath:extra[1],cancelPath:extra[3]},()=>{
      const hint=config.engine?'，请检查所选范围':'，请检查所选范围与 FFprobe';
      const summary=readReport(cep,config,report,'没有收到复核报告'+hint);
      if(!fileHere(cep.fs,xml)) throw userError('没有收到完整的 XML'+hint);
      return {xml,report,summary};
    },dir);
  }
  function folderCommand(cep,config,dir,subcommand) {
    const args=command(cep,config,subcommand,'export/folder_sync.py',
      'TimeSync 目录里没有文件夹同步脚本，请更新本机 TimeSync 目录',subcommand);
    if(!safePath(dir)) throw userError('本机应用数据目录无法识别');
    directory(cep.fs,dir);
    return args;
  }
  function readReport(cep,config,path,missing) {
    const file=cep.fs.readFile(path);
    if(file.err!==0) throw userError(missing);
    const report=JSON.parse(file.data);
    if(report && typeof report.error==='string') {
      if(config.engine&&report.error.startsWith('缺少 FFprobe 或素材文件：'))
        throw userError('无法读取素材或解码组件，请确认素材文件可用。',report.diagnostic);
      throw userError('TimeSync 引擎执行失败，请确认素材可读并重试。',report.diagnostic);
    }
    return report;
  }
  function uniqueId(options) {
    const now=options&&options.now||Date.now;
    return now()+'-'+Math.random().toString(36).slice(2,10);
  }
  function folderScan(cep,config,dir,folder,gapMinutes,options) {
    const args=folderCommand(cep,config,dir,'scan');
    if(!safePath(folder)) throw userError('文件夹路径无法识别');
    if(!Number.isInteger(gapMinutes)||gapMinutes<1||gapMinutes>720) throw userError('停拍间隔须为 1 到 720 分钟');
    const output=dir+'/folder-scan-'+uniqueId(options)+'.json';
    if(cep.fs.stat(output).err!==3) throw userError('扫描结果命名冲突，请重试');
    const selected=options&&options.selectedFolders;
    if(selected&&(!Array.isArray(selected)||!selected.length||selected.some(x=>typeof x!=='string'||!x||x==='..'||x.includes('/')||/[\x00-\x1f]/.test(x)))) throw userError('请选择有效的机位文件夹');
    args.push(folder,'--gap-minutes',String(gapMinutes),'--output',output);
    if(selected) for(const name of selected) args.push('--include-dir='+name);
    const extra=progressArgs(options,output);
    const p=startProcess(cep,config,dir,[...args,...extra]);
    return waitFor(cep,p,{deadlineMs:6*60*60*1000,...options,progressPath:extra[1],cancelPath:extra[3]},()=>
      readReport(cep,config,output,config.engine?'TimeSync 引擎未输出扫描结果。':'没有读到扫描结果，请检查 Python 与 FFprobe'),dir);
  }
  function folderBuild(cep,config,dir,plan,options) {
    const args=folderCommand(cep,config,dir,'build');
    const id=uniqueId(options);
    const input=dir+'/folder-plan-'+id+'.json', xml=dir+'/TimeSync-chronology-'+id+'.xml', report=dir+'/folder-report-'+id+'.json';
    if(cep.fs.stat(xml).err!==3||cep.fs.stat(report).err!==3) throw userError('XML 和报告必须使用新文件名');
    freshFile(cep.fs,input,plan);
    const extra=progressArgs(options,report);
    const p=startProcess(cep,config,dir,[...args,input,xml,'--report',report,...extra]);
    return waitFor(cep,p,{...options,progressPath:extra[1],cancelPath:extra[3]},()=>{
      const summary=readReport(cep,config,report,config.engine?'TimeSync 引擎未输出同步报告。':'没有收到同步报告，请检查 Python 的 NumPy、SciPy 和 FFmpeg 环境');
      if(!fileHere(cep.fs,xml)) throw userError('没有收到完整的 XML');
      return {xml,summary};
    },dir);
  }
  function waitFolderExport(cep,dir,job,options,readStatus) {
    if(!job.pending) return Promise.resolve(job);
    return waitFor(cep,{data:job.processId},{...options,progressPath:job.progress,cancelPath:job.cancel,finishPublishedExport:true},readStatus,dir);
  }
  // True frame sizes of video files, read by the engine's ffprobe through probe_sizes.sh: Premiere's
  // own record can still describe the file that used to be at a path. Returns {path:[width,height]} for
  // the files that could be read, or null when there is no way to probe (no engine, Windows).
  const probeSeconds={file:20,all:240};
  function probeSizes(cep,config,dir,script,paths,onProgress) {
    const ffprobe=config?.engine?config.engine.replace(/[^/]+$/,'_internal/ffmpeg/ffprobe'):'';
    const files=paths.filter(safePath);   // one path per line: control characters are not sent
    if(!files.length||!cep?.process||!ffprobe||!fileHere(cep.fs,ffprobe)||!fileHere(cep.fs,script)) return Promise.resolve(null);
    directory(cep.fs,dir);
    const list=dir+'/probe-'+uniqueId()+'.txt', out=list+'.sizes';
    const remove=path=>{try {cep.fs.deleteFile?.(path);} catch(e) {}};
    if(cep.fs.writeFile(list,files.join('\n')+'\n').err!==0) return Promise.resolve(null);
    const p=cep.process.createProcess('/bin/bash',script,ffprobe,list,out,String(probeSeconds.file),String(probeSeconds.all));
    if(!p||p.err!==0) {remove(list);return Promise.resolve(null);}
    return new Promise((resolve,reject)=>{
      const start=Date.now();
      // Only the result file decides: it is moved into place when complete. isRunning is not asked.
      function poll() {
        const got=cep.fs.readFile(out);
        if(got.err===0&&/(^|\n)end\n$/.test(got.data)) {
          const sizes={};
          for(const line of got.data.split('\n')) {
            const row=/^(\d+) (\d+) (\d+)$/.exec(line);
            if(row&&files[row[1]-1]) sizes[files[row[1]-1]]=[Number(row[2]),Number(row[3])];
          }
          remove(list);remove(out);
          return resolve(sizes);
        }
        if(Date.now()-start>(probeSeconds.all+probeSeconds.file+10)*1000) {
          remove(list);      // tells the script to stop and publish nothing
          try {cep.process.terminate(p.data);} catch(e) {}
          return reject(userError('读取原片尺寸超时，没有改动任何序列。请确认素材所在磁盘能正常读取，再检查一次。',{code:'RESTORE_PROBE'}));
        }
        let done=0;
        for(let i=0;i<4;i++) {
          const part=cep.fs.readFile(out+'.'+i+'.part');
          if(part.err===0) done+=part.data.split('\n').length-1;
        }
        onProgress?.(done,files.length);
        setTimeout(poll,500);
      }
      setTimeout(poll,100);
    });
  }
  return {probeSizes,waitFolderExport,ENGINE_MISSING,safePath,executable,validate,freshFile,launch,exportXML,folderScan,folderBuild,readProgress,readLive};
});
