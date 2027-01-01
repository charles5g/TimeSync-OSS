const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {pathToFileURL} = require('node:url');
const {test} = require('node:test');

const source = fs.readFileSync(require.resolve('../app/main'), 'utf8');
const preload = fs.readFileSync(require.resolve('../app/preload'), 'utf8');
const portable = 'C:\\Test Profile\\RUNNER~1\\Portable App\\resources';
const ui = portable + '\\app\\plugin\\index.html';
const encodedURL = pathToFileURL(ui,{windows:true}).href;
const chromiumURL = encodedURL.replace('%7E','~');

async function startup({videosMissing = false, ipc = true, hostIPC = true} = {}) {
  const options = [], logs = [], exit = [], cleaned = [];
  let host, contents, onSync, onHost, loadedURL, quits = 0;
  const workingDir = 'C:\\Test Profile\\Temp\\timesync-app-test';
  const engine = path.win32.join(portable,'engine','timesync.exe');
  const noop = () => {};
  const app = {
    commandLine: {appendSwitch: noop},
    getPath(kind) {
      if (kind === 'videos' && videosMissing) throw Error('Unregistered known folder');
      return {temp:'C:\\Test Profile\\Temp', home:'C:\\Test Profile', videos:'D:\\Redirected Videos'}[kind];
    },
    whenReady: () => Promise.resolve(), on: noop,
    quit() { quits++; }, exit: code => exit.push(code)
  };
  const electron = {
    app, ipcMain: {on: (_channel, handler)=>{onSync=handler;}, handle: (_channel, handler)=>{onHost=handler;}}, shell: {}, dialog: {},
    screen: {getPrimaryDisplay: () => ({workAreaSize: {width: 1024, height: 768}})},
    Menu: {setApplicationMenu: noop, buildFromTemplate: noop},
    BrowserWindow: class {
      constructor(config) {
        options.push(config);
        this.webContents = contents = {
          mainFrame:{url:chromiumURL},
          setWindowOpenHandler: noop, on: noop,
          session: {webRequest: {onBeforeRequest: noop}},
          executeJavaScript: async expression => {
            const window = {};
            vm.runInNewContext(preload, {require:()=>({
              contextBridge:{exposeInMainWorld:(name,value)=>{window[name]=value;}},
              ipcRenderer:{
                sendSync:(_channel,name,args)=>syncFrom(event(ipc?contents.mainFrame:null),name,args),
                invoke:async (_channel,script)=>onHost(event(hostIPC?contents.mainFrame:null),script)
              }
            })});
            const document = {body:{classList:{contains:()=>true}},getElementById:()=>({hidden:true})};
            return vm.runInNewContext(expression,{window,document});
          }
        };
      }
      async loadURL(url) { loadedURL = url; }
    }
  };
  const event = (frame, sender = contents) => ({sender, senderFrame:frame});
  const syncFrom = (message,name,args) => {
    onSync(message,name,args);
    return message.returnValue;
  };
  const realpathSync = Object.assign(file=>file,{native:file=>{
    if (file===ui || file===ui.replace('RUNNER~1','Runner Long Profile')) return ui;
    return file;
  }});
  vm.runInNewContext(source, {
    require(name) {
      if (name === 'electron') return electron;
      if (name === 'node:path') return path.win32;
      if (name === 'node:url') return {...require(name),pathToFileURL:file=>pathToFileURL(file,{windows:true})};
      if (name === 'node:fs') return {existsSync: () => true, realpathSync,
        mkdtempSync: () => workingDir, mkdirSync: noop, rmSync: file => cleaned.push(file)};
      if (name.endsWith('process-diagnostics')) return require('../plugin/process-diagnostics');
      if (name === './host-app') return {createHost: config => { host = config; return {cleanup:noop,dispatch:async script=>script==='timeSyncFolderTarget()'?JSON.stringify({ok:true,documentId:'timesync-app'}):''}; }};
      return require(name);
    },
    process:{platform:'win32', resourcesPath:portable,
      env:{TIMESYNC_APP_SMOKE:'1'}, on:noop},
    __dirname:portable+'\\app',
    console:{log: line => logs.push(line), error: line => logs.push(line)}
  }, {filename:'main.js'});
  await new Promise(resolve => setImmediate(resolve));
  return {options, logs, exit, cleaned, host, quits, workingDir, contents, onHost, event, syncFrom, loadedURL, engine};
}

test('Windows can launch without a registered Videos folder', async () => {
  const result = await startup({videosMissing:true});
  assert.equal(result.host.movies, 'C:\\Test Profile\\Videos');
  assert.equal(result.options[0].show, false);
  assert.deepEqual(result.logs, ['TIMESYNC_APP_SMOKE_OK']);
  assert.equal(result.quits, 1);
});

test('Windows preserves a redirected Videos folder and smoke reports failed IPC privately', async () => {
  const result = await startup({ipc:false});
  assert.equal(result.host.movies, 'D:\\Redirected Videos');
  assert.deepEqual(result.logs, ['TimeSync 启动失败 [smoke-ipc] ERROR']);
  assert.deepEqual(result.exit, [1]);
  assert.deepEqual(result.cleaned, [result.workingDir]);
});

test('same Windows short-name file accepts both encodings and an OS-resolved long alias', async () => {
  const x = await startup();
  assert.notEqual(encodedURL, chromiumURL);
  assert.match(encodedURL, /RUNNER%7E1/);
  assert.equal(x.loadedURL, encodedURL);
  for (const url of [chromiumURL, encodedURL, chromiumURL.replace('RUNNER~1', 'Runner%20Long%20Profile')]) {
    x.contents.mainFrame.url = url;
    const event = x.event(x.contents.mainFrame);
    assert.equal(x.syncFrom(event,'getSystemPath',['engine']),x.engine.replaceAll('\\','/'));
    assert.equal(JSON.parse(await x.onHost(event,'timeSyncFolderTarget()')).ok,true);
  }
});

test('both IPC channels reject a different sender, child frame, or document', async () => {
  const x = await startup();
  for (const event of [x.event(x.contents.mainFrame,{}),x.event({url:chromiumURL}),x.event(null)]) {
    assert.equal(x.syncFrom(event,'isRunning',[-1]).err,2);
    assert.equal(await x.onHost(event,'timeSyncFolderTarget()'),'EvalScript error.');
  }
  for (const url of [chromiumURL.replace('index.html','other.html'),chromiumURL+'?other',chromiumURL+'#other','https://example.invalid/']) {
    x.contents.mainFrame.url = url;
    const event = x.event(x.contents.mainFrame);
    assert.equal(x.syncFrom(event,'isRunning',[-1]).err,2);
    assert.equal(await x.onHost(event,'timeSyncFolderTarget()'),'EvalScript error.');
  }
  const failed = await startup({hostIPC:false});
  assert.deepEqual(failed.logs,['TimeSync 启动失败 [smoke-host] ERROR']);
  assert.deepEqual(failed.exit,[1]);
});
