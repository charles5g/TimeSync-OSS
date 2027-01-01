const {app, BrowserWindow, dialog, ipcMain, Menu} = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {spawn} = require('node:child_process');
const {createHost} = require('./host-resolve');
const selfcheck = require('./selfcheck');
const integration = require('./WorkflowIntegration.node');

const id='com.timesync.resolve';
const engine='/Library/Application Support/TimeSync/engine/timesync';
const commands=new Set(['scan','build','sync','estimate','selftest','version']);
const ui=path.join(__dirname,'ui','index.html');
const {capture,remember}=require(path.join(path.dirname(ui),'process-diagnostics'));
const processResults=new Map();
const localURL=pathToFileURL(ui).href;
const processes=new Map();
let nextProcess=1, window, initialized, queue=Promise.resolve();

function getResolve() {
  if (!initialized) initialized=(async()=>{
    if (!await integration.InitializePromise(id)) throw Error('无法连接达芬奇。');
    const resolve=await integration.GetResolvePromise();
    if (!resolve) throw Error('无法连接达芬奇。');
    return resolve;
  })().catch(error=>{initialized=null;throw error;});
  return initialized;
}
const host=createHost(getResolve);
const serial=work=>{
  const run=queue.then(work);
  queue=run.catch(()=>{});
  return run;
};
const ok=data=>({err:0,data});
function absolute(file) {
  if (typeof file!=='string'||!path.isAbsolute(file)||file.includes('\0'))
    throw Object.assign(Error('文件路径无效。'),{code:'EINVAL'});
  return file;
}
const cep={
  readFile:file=>ok(fs.readFileSync(absolute(file),'utf8')),
  writeFile:(file,data)=>ok(fs.writeFileSync(absolute(file),data,'utf8')),
  readdir:dir=>ok(fs.readdirSync(absolute(dir))),
  makedir:dir=>ok(fs.mkdirSync(absolute(dir))),
  stat(file) {
    const info=fs.statSync(absolute(file));
    return ok({directory:info.isDirectory(),file:info.isFile()});
  },
  showOpenDialog(multiple,directory,title,defaultPath,types) {
    const properties=[directory?'openDirectory':'openFile'];
    if (multiple) properties.push('multiSelections');
    return ok(dialog.showOpenDialogSync(window,{
      properties,title,defaultPath:defaultPath||undefined,
      filters:!directory&&types?.length?[{name:'TimeSync',extensions:types}]:undefined
    })||[]);
  },
  getSystemPath(kind) {
    const paths={extension:path.dirname(ui),userData:app.getPath('userData')};
    return Object.hasOwn(paths,kind)?pathToFileURL(paths[kind]).href:'';
  },
  createProcess(file, command, ...args) {
    if (file!==engine||!commands.has(command)||args.some(arg=>typeof arg!=='string'||arg.includes('\0'))) return {err:2};
    fs.accessSync(engine,fs.constants.X_OK);
    const diagnostic=capture(app.getPath('temp'));
    const child=spawn(engine,[command,...args],{stdio:'ignore',env:diagnostic.env,shell:false});
    const number=nextProcess++;
    processes.set(number,child);
    const done=(exit,signal,error)=>{
      remember(processResults,number,diagnostic.finish(exit,signal,error));
      processes.delete(number);
    };
    child.once('error',error=>done(null,null,error));
    child.once('exit',(exit,signal)=>done(exit,signal));
    return ok(number);
  },
  processResult:number=>ok(processResults.get(number)||null),
  isRunning:number=>ok(processes.has(number)),
  terminate:number=>processes.get(number)?.kill()?ok():{err:3}
};
const trusted=event=>event.sender===window?.webContents&&event.senderFrame?.url===localURL;
ipcMain.on('timesync:cep',(event,name,args)=>{
  if (!trusted(event)||!Object.hasOwn(cep,name)||!Array.isArray(args)) {
    event.returnValue={err:2};
    return;
  }
  try {event.returnValue=cep[name](...args);}
  catch(error) {event.returnValue={err:error.code==='ENOENT'?3:error.code==='EACCES'||error.code==='EPERM'?5:error.code==='EINVAL'?2:1};}
});
ipcMain.handle('timesync:host',(event,script)=>trusted(event)?serial(()=>host.dispatch(script)):'EvalScript error.');

async function runSelfcheck() {
  const choice=await dialog.showMessageBox(window,{type:'question',buttons:['取消','运行自检'],defaultId:0,cancelId:0,
    message:'将在达芬奇新建独立的合成测试工程并切换过去。请先保存当前工程。'});
  if (choice.response!==1) return;
  try {
    const report=await serial(async()=>selfcheck(await getResolve()));
    await dialog.showMessageBox(window,{type:report.ok?'info':'warning',message:'TimeSync 自检结果',detail:JSON.stringify(report,null,2)});
  } catch(error) {dialog.showErrorBox('TimeSync 自检失败',error.message);}
}
app.whenReady().then(()=>{
  window=new BrowserWindow({width:950,height:780,webPreferences:{
    preload:path.join(__dirname,'preload.js'),sandbox:true,contextIsolation:true,nodeIntegration:false
  }});
  window.webContents.setWindowOpenHandler(()=>({action:'deny'}));
  window.webContents.on('will-navigate',event=>event.preventDefault());
  Menu.setApplicationMenu(Menu.buildFromTemplate([{label:'TimeSync',submenu:[
    {label:'运行插件自检',click:runSelfcheck},{role:'quit',label:'退出 TimeSync'}
  ]},{role:'editMenu',label:'编辑'}]));
  window.loadFile(ui);
});
app.on('window-all-closed',()=>app.quit());
app.on('will-quit',()=>{
  for (const child of processes.values()) child.kill();
  integration.CleanUp();
});
