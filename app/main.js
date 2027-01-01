'use strict';

const {app, BrowserWindow, dialog, ipcMain, Menu, screen, shell} = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const {URL, fileURLToPath, pathToFileURL} = require('node:url');
const {execFile, execFileSync, spawn} = require('node:child_process');
const {promisify} = require('node:util');
const {createHost, inDirectory} = require('./host-app');

const windows = process.platform === 'win32';
const engine = windows ? path.join(process.resourcesPath, 'engine', 'timesync.exe')
  : '/Library/Application Support/TimeSync/engine/timesync';
const smoke = process.env.TIMESYNC_APP_SMOKE === '1';
const installedUI = path.join(__dirname, 'plugin', 'index.html');
const ui = fs.existsSync(installedUI) ? installedUI : path.join(__dirname, '..', 'plugin', 'index.html');
const {capture,remember}=require(path.join(path.dirname(ui),'process-diagnostics'));
const processResults=new Map();
const diagnosticDirectories=new Set();
const localURL = pathToFileURL(ui).href;
const commands = new Set(['scan', 'build']);
const processes = new Map();
let window, host, sessionDir, workDir, nextId = 1, exiting = false;

app.commandLine.appendSwitch('disable-background-networking');

function absolute(file) {
  if (typeof file !== 'string' || !path.isAbsolute(file) || file.includes('\0')) {
    throw Object.assign(Error('文件路径无效。'), {code: 'EINVAL'});
  }
  return file;
}
function signalGroup(child, signal) {
  if (!child.pid) return;
  if (windows) {
    try { execFileSync(path.join(process.env.SystemRoot || 'C:/Windows', 'System32', 'taskkill.exe'),
      ['/pid', String(child.pid), '/t', '/f'], {windowsHide: true, stdio: 'ignore'}); }
    catch { child.kill(); }
    return;
  }
  try { process.kill(-child.pid, signal); }
  catch (error) { if (error.code !== 'ESRCH') throw error; }
}
function writable(file) {
  return inDirectory(workDir, file) && path.dirname(path.resolve(file)) === workDir && file.endsWith('.json');
}
function start(command, ...args) {
  if (exiting) throw Error('TimeSync 正在退出。');
  if (args.some(arg => typeof arg !== 'string' || arg.includes('\0'))) throw Error('引擎参数无效。');
  fs.accessSync(engine, fs.constants.X_OK);
  const diagnostic=capture(app.getPath('temp'));
  const child = spawn(engine, [command, ...args], {stdio: 'ignore', env:diagnostic.env, detached: !windows, windowsHide: true, shell: false});
  const id = nextId++;
  const cancel = args.includes('--cancel') ? args[args.lastIndexOf('--cancel') + 1] : null;
  processes.set(id, {child, cancel});
  const done = (exit, signal, error) => {
    if (!windows) signalGroup(child, 'SIGKILL');
    remember(processResults,id,diagnostic.finish(exit,signal,error));
    processes.delete(id);
  };
  child.once('error', error=>done(null,null,error));
  child.once('exit', (exit,signal)=>done(exit,signal));
  return id;
}
const ok = data => ({err: 0, data});
const cep = {
  readFile: file => ok(fs.readFileSync(absolute(file), 'utf8')),
  writeFile(file, data, encoding) {
    const target=absolute(file);
    const diagnostic=encoding==='Base64' && diagnosticDirectories.has(path.dirname(path.resolve(target))) && /^TimeSync-diagnostic\.zip$/.test(path.basename(target)) && typeof data==='string' && data.length<=1048576;
    if (!writable(target) && !diagnostic) return {err: 2};
    if (encoding && encoding !== 'Base64') return {err: 2};
    return ok(fs.writeFileSync(file, encoding === 'Base64' ? Buffer.from(data, 'base64') : data, {flag: 'wx'}));
  },
  readdir: dir => ok(fs.readdirSync(absolute(dir))),
  makedir: () => ({err: 2}),
  stat(file) {
    const info = fs.statSync(absolute(file));
    return ok({directory: info.isDirectory(), file: info.isFile()});
  },
  showOpenDialog(_multiple, directory, title) {
    if (!directory) return {err: 2};
    const selected = dialog.showOpenDialogSync(window, {title, properties: ['openDirectory']}) || [];
    if (title === '选择诊断包保存位置') for (const file of selected) diagnosticDirectories.add(path.resolve(file));
    return ok(selected.map(file => windows ? file.replaceAll('\\', '/') : file));
  },
  getSystemPath(kind) {
    if (kind === 'engine') return engine.replaceAll(path.sep, '/');
    if (kind === 'extension') return pathToFileURL(path.dirname(ui)).href;
    // The shared renderer decodes this CEP path with decodeURI, which preserves URL-reserved escapes.
    if (kind === 'userData') return encodeURI('file://' + sessionDir.replaceAll(path.sep, '/'));
    return '';
  },
  createProcess(file, command, ...args) {
    if (typeof file !== 'string' || path.resolve(file) !== engine || !commands.has(command)) return {err: 2};
    return ok(start(command, ...args));
  },
  processResult: id => ok(processResults.get(id)||null),
  isRunning: id => ok(processes.has(id)),
  terminate(id) {
    const child = processes.get(id)?.child;
    if (!child) return {err: 3};
    signalGroup(child, 'SIGKILL');
    return ok();
  }
};
function trusted(event) {
  const contents = window?.webContents;
  const frame = event.senderFrame;
  if (!contents || event.sender !== contents || !frame || frame !== contents.mainFrame) return false;
  try {
    const url = new URL(frame.url);
    if (url.protocol !== 'file:' || url.search || url.hash) return false;
    // Chromium may keep '~' in a Windows short-name URL where Node encodes it as '%7E'.
    const file = fileURLToPath(url, {windows});
    if (file === ui) return true;
    return windows && !url.host && fs.realpathSync.native(file) === fs.realpathSync.native(ui);
  } catch {
    return false;
  }
}
ipcMain.on('timesync:cep', (event, name, args) => {
  if (!trusted(event) || !Object.hasOwn(cep, name) || !Array.isArray(args)) {
    event.returnValue = {err: 2};
    return;
  }
  try { event.returnValue = cep[name](...args); }
  catch (error) {
    event.returnValue = {err: ({ENOENT: 3, EACCES: 5, EPERM: 5, EINVAL: 2})[error.code] || 1};
  }
});
ipcMain.handle('timesync:host', (event, script) => trusted(event) ? host.dispatch(script) : 'EvalScript error.');

function finalCut() {
  if (process.platform !== 'darwin') return undefined;
  const name = 'Final Cut Pro.app';
  return [path.join('/Applications', name), path.join(app.getPath('home'), 'Applications', name)]
    .find(bundle => fs.existsSync(path.join(bundle, 'Contents', 'MacOS', 'Final Cut Pro')));
}
function videosDirectory() {
  try { return app.getPath('videos'); }
  catch (error) {
    if (!windows) throw error;
    // Windows profiles without a registered Videos known folder can still export locally.
    return path.join(app.getPath('home'), 'Videos');
  }
}

let startupStage = 'ready';
app.whenReady().then(async () => {
  startupStage = 'session-directory';
  sessionDir = fs.mkdtempSync(path.join(fs.realpathSync(app.getPath('temp')), 'timesync-app-'));
  workDir = path.join(sessionDir, 'TimeSync-Workbench');
  fs.mkdirSync(workDir);
  startupStage = 'videos-directory';
  host = createHost({
    workDir, windows, movies: videosDirectory(), start, isRunning: id => processes.has(id), processResult:id=>processResults.get(id),
    reveal: file => shell.showItemInFolder(file), finalCut,
    openFinalCut: (application, file) => promisify(execFile)('/usr/bin/open', ['-a', application, file])
  });
  startupStage = 'browser-window';
  const {width,height}=screen.getPrimaryDisplay().workAreaSize;
  window = new BrowserWindow({width: Math.min(950,width), height: Math.min(640,height), show: !smoke, webPreferences: {
    preload: path.join(__dirname, 'preload.js'), sandbox: true, contextIsolation: true, nodeIntegration: false
  }});
  startupStage = 'browser-controls';
  window.webContents.setWindowOpenHandler(() => ({action: 'deny'}));
  window.webContents.on('will-navigate', event => event.preventDefault());
  window.webContents.on('will-attach-webview', event => event.preventDefault());
  window.webContents.session.webRequest.onBeforeRequest({urls: ['http://*/*', 'https://*/*', 'ws://*/*', 'wss://*/*']},
    (_details, callback) => callback({cancel: true}));
  startupStage = 'menu';
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    {label: 'TimeSync', submenu: [{role: 'quit', label: '退出 TimeSync'}]},
    {role: 'editMenu', label: '编辑'}
  ]));
  startupStage = 'load-panel';
  await window.loadURL(localURL);
  if (!smoke) return;

  startupStage = 'smoke-renderer';
  const checks = await window.webContents.executeJavaScript(`({
    preload: window.TimeSyncHost?.id === 'app' && typeof window.cep?.process?.isRunning === 'function',
    panel: document.body.classList.contains('timesync-app') && document.getElementById('timeline-flow')?.hidden === true,
    ipc: window.cep?.process?.isRunning(-1)?.data === false,
    engine: window.__adobe_cep__?.getSystemPath('engine')
  })`);
  for (const check of ['preload', 'panel', 'ipc']) {
    startupStage = 'smoke-' + check;
    if (!checks[check]) throw Error('Smoke check failed.');
  }
  startupStage = 'smoke-engine-path';
  if (checks.engine !== engine.replaceAll(path.sep, '/')) throw Error('Engine path did not round-trip.');
  startupStage = 'smoke-host';
  const target = await window.webContents.executeJavaScript(`new Promise(resolve => {
    window.__adobe_cep__.evalScript('timeSyncFolderTarget()', text => {
      try { resolve(JSON.parse(text)); }
      catch { resolve(null); }
    });
  })`);
  if (target?.ok !== true || target.documentId !== 'timesync-app') throw Error('Host IPC check failed.');
  console.log('TIMESYNC_APP_SMOKE_OK');
  app.quit();
}).catch(error => {
  // Electron errors can embed URLs or user paths. Publish only the phase and a safe error code.
  const code = typeof error.code === 'string' && /^[A-Z][A-Z0-9_]{0,47}$/.test(error.code) ? error.code : 'ERROR';
  console.error('TimeSync 启动失败 [' + startupStage + '] ' + code);
  if (smoke) {
    try { cleanSession(); }
    finally { app.exit(1); }
  } else app.quit();
});
app.on('window-all-closed', () => app.quit());
app.on('before-quit', event => {
  if (exiting) return;
  if (processes.size) {
    event.preventDefault();
    exiting = true;
    const stopped = [...processes.values()].map(({child, cancel}) => new Promise(resolve => {
      // Give the engine a chance to discard its staging files before stopping the process group.
      const force = setTimeout(() => signalGroup(child, 'SIGKILL'), 3000);
      child.once('close', () => { clearTimeout(force); resolve(); });
      try {
        if (writable(cancel)) fs.writeFileSync(cancel, '{"cancel":true}', {flag: 'wx'});
        else signalGroup(child, 'SIGKILL');
      } catch (error) {
        if (error.code !== 'EEXIST') signalGroup(child, 'SIGKILL');
      }
    }));
    Promise.all(stopped).then(() => app.quit());
  }
});
function cleanSession() {
  host?.cleanup();
  if (sessionDir) fs.rmSync(sessionDir, {recursive: true, force: true});
}
app.on('will-quit', cleanSession);
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => app.quit());
