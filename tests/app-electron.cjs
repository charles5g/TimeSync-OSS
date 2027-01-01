// Run as the main module of a local Electron smoke-test bundle.
// TIMESYNC_SMOKE_NODE points to Node, TIMESYNC_SMOKE_ROOT to an isolated writable directory.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

if (process.argv[2] === '--mock-export') {
  const [, xml, ...args] = process.argv.slice(2);
  const get = flag => args[args.indexOf(flag) + 1];
  assert.match(xml, /\.xml$/);
  const progress = get('--progress'), cancel = get('--cancel');
  const dir = get('--output-dir');
  assert.deepEqual(fs.readdirSync(dir), []);
  const {spawn} = require('node:child_process');
  const child = spawn(process.execPath, ['-e', 'setInterval(() => {}, 1000)'], {stdio: 'ignore'});
  fs.appendFileSync(path.join(process.env.TIMESYNC_SMOKE_ROOT, 'grandchildren'), child.pid + '\n');
  let done = 0;
  const timer = setInterval(() => {
    const stop = () => { child.kill(); clearInterval(timer); };
    if (fs.existsSync(cancel)) { stop(); return; }
    fs.appendFileSync(progress, JSON.stringify({
      stage: 'export', stage_index: 1, stage_count: 1, elapsed: done / 5, done, total: 12
    }) + '\n');
    fs.appendFileSync(progress + '.live', '{}\n');
    if (++done < 12) return;
    const files = {};
    for (const format of ['premiere', 'resolve', 'fcp']) {
      files[format] = path.join(dir, format + (format === 'fcp' ? '.fcpxml' : '.xml'));
      fs.writeFileSync(files[format], '<synthetic/>');
    }
    const ranges = args.includes('--sections') ? JSON.parse(fs.readFileSync(get('--sections'), 'utf8')) : [];
    const sections = ranges.map(({name}, index) => {
      const folder = path.join(dir,'按时段');
      fs.mkdirSync(folder,{recursive:true});
      const resolve = path.join(folder, 'section-' + index + '.xml');
      fs.writeFileSync(resolve, '<synthetic/>');
      return {name, resolve};
    });
    fs.writeFileSync(get('--report'), JSON.stringify({ok: true, files, sections, clips: 2, warnings: []}));
    stop();
  }, 200);
} else if (process.versions.electron) {
  const electron = require('electron');
  const {app, BrowserWindow} = electron;
  const root = process.env.TIMESYNC_SMOKE_ROOT;
  const node = process.env.TIMESYNC_SMOKE_NODE;
  assert.ok(root && node);
  const movies = path.join(root, 'Movies'), media = path.join(root, '合成素材');
  for (const dir of [movies, path.join(media, 'A'), path.join(media, 'B')]) fs.mkdirSync(dir, {recursive: true});
  app.setPath('videos', movies);
  // Build uncompressed AVI and PCM directly. No source media or encoder is used.
  function block(tag, body, kind = '') {
    const size = body.length + kind.length;
    const header = Buffer.alloc(8);
    header.write(tag); header.writeUInt32LE(size, 4);
    return Buffer.concat([header, Buffer.from(kind), body, Buffer.alloc(size % 2)]);
  }
  function words(...values) {
    const buffer = Buffer.alloc(4 * values.length);
    values.forEach((value, i) => buffer.writeUInt32LE(value, i * 4));
    return buffer;
  }
  const frames = 450, width = 16, height = 16, frameBytes = width * height * 3;
  const pcm = Buffer.alloc(16);
  for (const [value, offset] of [[1, 0], [1, 2], [2, 12], [16, 14]]) pcm.writeUInt16LE(value, offset);
  pcm.writeUInt32LE(16000, 4); pcm.writeUInt32LE(32000, 8);
  const stream = (kind, scale, rate, count, size, format) => block('LIST', Buffer.concat([
    block('strh', Buffer.concat([Buffer.from(kind + '    '), words(0, 0, 0, scale, rate, 0, count, 0, 0, size, 0, 0)])),
    block('strf', format)
  ]), 'strl');
  const headers = block('LIST', Buffer.concat([
    block('avih', words(40000, 0, 0, 0, frames, 0, 2, 0, width, height, 0, 0, 0, 0)),
    stream('vids', 1, 25, frames, 0, words(40, width, height, 1 | (24 << 16), 0, frameBytes, 0, 0, 0, 0)),
    stream('auds', 2, 32000, frames * 640, 2, pcm)
  ]), 'hdrl');
  for (const [section, time, seed] of [[1, '08', 39], [2, '09', 417], [3, '10', 822]]) {
    const chunks = [];
    let random = seed;
    for (let i = 0; i < frames; i++) {
      chunks.push(block('00db', Buffer.alloc(frameBytes, i % 100)));
      const audio = Buffer.alloc(1280);
      for (let sample = 0; sample < 640; sample++) {
        random = (Math.imul(random, 1664525) + 1013904223) >>> 0;
        audio.writeInt16LE((random >>> 17) - 16384, sample * 2);
      }
      chunks.push(block('01wb', audio));
    }
    const fixture = block('RIFF', Buffer.concat([headers, block('LIST', Buffer.concat(chunks), 'movi')]), 'AVI ');
    for (const camera of ['A', 'B']) {
      const base = path.join(media, camera, 'clip' + section);
      fs.writeFileSync(base + '.avi', fixture, {mode: 0o444, flag: 'wx'});
      fs.writeFileSync(base + 'M01.XML', '<Meta><CreationDate value="2026-12-20T' + time + (camera==='B'?':01:30':':00:00') + 'Z"/></Meta>',
        {mode: 0o444, flag: 'wx'});
    }
  }
  const processLog = path.join(root, 'processes');
  const cp = require('node:child_process'), spawn = cp.spawn;
  cp.spawn = (exe, args, options) => {
    const syntheticExport = args[0] === 'export' && !process.env.TIMESYNC_SMOKE_REAL_ENGINE;
    const tested = process.env.TIMESYNC_SMOKE_REAL_ENGINE || exe;
    const child = syntheticExport
      ? spawn(node, [__filename, '--mock-export', ...args.slice(1)], options)
      : spawn(tested, args, options);
    if(args[0]==='build') {
      const plan=JSON.parse(fs.readFileSync(args[1],'utf8'));
      assert.deepEqual(plan.segmentAnchors,[]);
    }
    if(args[0]==='export') {
      const ranges=JSON.parse(fs.readFileSync(args[args.indexOf('--sections')+1],'utf8'));
      fs.appendFileSync(path.join(root,'ranges.jsonl'),JSON.stringify(ranges)+'\n');
    }
    fs.appendFileSync(processLog, JSON.stringify({command: args[0], pid: child.pid}) + '\n');
    return child;
  };
  const Module = require('node:module'), load = Module._load;
  // Keep the real Electron window hidden for the background smoke test.
  Module._load = function(id, parent, ...rest) {
    if (id === 'electron' && parent?.filename === require.resolve('../app/main')) {
      return {...electron, BrowserWindow: class extends BrowserWindow {
        constructor(options) { super({...options, show: false}); }
      }};
    }
    return load.call(this, id, parent, ...rest);
  };
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  async function until(fn, description, timeout = 45000) {
    const end = Date.now() + timeout;
    do { if (await fn()) return; await pause(40); } while (Date.now() < end);
    throw Error('Timed out: ' + description);
  }
  function log() {
    return fs.existsSync(processLog) ? fs.readFileSync(processLog, 'utf8').trim().split('\n').map(JSON.parse) : [];
  }
  app.once('browser-window-created', (_event, window) => {
    const view = window.webContents;
    view.once('did-finish-load', async () => {
      const js = code => view.executeJavaScript(code);
      const click = id => js('document.getElementById(' + JSON.stringify(id) + ').click()');
      const text = id => js('document.getElementById(' + JSON.stringify(id) + ').textContent');
      try {
        assert.equal(await js('window.TimeSyncHost.id'), 'app');
        assert.equal(await js('document.querySelector("#timeline-flow").hidden'), true);
        assert.equal(await js('typeof require'), 'undefined');
        const drop = async () => {
          const x = await js('Math.round(document.querySelector("#drop-zone").getBoundingClientRect().x + 30)');
          const y = await js('Math.round(document.querySelector("#drop-zone").getBoundingClientRect().y + 30)');
          if (!view.debugger.isAttached()) view.debugger.attach('1.3');
          const data = {items: [], files: [media], dragOperationsMask: 1};
          for (const type of ['dragEnter', 'dragOver', 'drop']) {
            await view.debugger.sendCommand('Input.dispatchDragEvent', {type, x, y, data});
          }
          await until(() => js('!document.querySelector("#folder-selection").hidden'), 'folder drop');
          await click('scan-selected');
          await until(() => js('document.querySelectorAll("#segment-list input").length === 3 && !document.getElementById("folder-sync").disabled'), 'three scanned sections');
          await js(`[...document.querySelectorAll('#segment-list input')].forEach((node, i) => {
            node.value = ['开场片段','第二时段','收尾片段'][i];
            node.dispatchEvent(new Event('input'));
          })`);
          await click('folder-sync');
        };
        await drop();
        await until(() => log().some(row => row.command === 'export'), 'first scan/build/export');
        const realExport = Boolean(process.env.TIMESYNC_SMOKE_REAL_ENGINE);
        const progressing = async () => {
          const value = await text('folder-progress-stage');
          return realExport ? /^准备 \d/.test(value) || value.includes('检查素材') : value.includes('导出文件');
        };
        await until(progressing, 'export progress');
        await click('folder-cancel');
        await until(async () => (await text('work-status')).includes('已取消'), 'cancelled export');
        assert.equal(await js('document.querySelector("#folder-exports").hidden'), true);
        const exportsRoot = path.join(movies, 'TimeSync');
        assert.deepEqual(fs.readdirSync(exportsRoot), []);
        await click('folder-sync');
        await until(async () => (await text('folder-title')) === '已导出', 'completed export');
        assert.equal(await js('document.querySelectorAll(".export-cards article").length'), 3);
        const exportedNames = await js('[...document.querySelectorAll(".export-cards article:nth-child(2) li")].map(x=>x.textContent)');
        assert.equal(exportedNames.length, 3);
        ['开场片段','第二时段','收尾片段'].forEach((name,i)=>assert.ok(exportedNames[i].includes(name)));
        assert.match(await text('work-status'), /3 个时段/);
        assert.equal(await js('document.querySelector(".total-review").hidden'), true);
        await js('document.querySelectorAll("#folder-camera-results details").forEach(x=>x.open=true)');
        assert.equal(await js('document.scrollingElement.scrollHeight > innerHeight && (scrollTo(0,document.scrollingElement.scrollHeight), scrollY>0)'), true);
        await js('scrollTo(0,0)');
        assert.equal(await js('document.querySelector("#day-sections").hidden'), true);
        assert.equal(await js('document.querySelector("#next-review").hidden'), true);
        const outputFolders = fs.readdirSync(exportsRoot);
        assert.equal(outputFolders.length, 1);
        const folder = path.join(exportsRoot, outputFolders[0]);
        const contents = fs.readdirSync(folder);
        assert.equal(contents.length, 4);
        assert.equal(contents.filter(file => file.endsWith('.fcpxml')).length, 1);
        assert.equal(contents.filter(file => file.endsWith('.xml')).length, 2);
        assert.equal(fs.readdirSync(path.join(folder,'按时段')).filter(file=>file.endsWith('.xml')).length,3);
        console.log('Main formats: 3; section XML files: 3; camera timestamp offset: 90 seconds.');
        await click('folder-restart');
        await drop();
        await until(() => log().filter(row => row.command === 'export').length === 3, 'second folder run');
        await until(progressing, 'active export before close');
        console.log('Electron UI PASS, subprocess counts: ' + log().map(row => row.command).join(','));
        window.close();
      } catch (error) {
        console.error(error);
        try { console.error('panel status: ' + await text('work-status')); } catch {}
        fs.writeFileSync(path.join(root, 'failed'), 'Electron smoke failed.');
        app.quit();
      }
    });
  });
  require('../app/main');
}

if (!process.versions.electron && process.argv[2] !== '--mock-export') {
  console.log('Use a local Electron main process for the standalone smoke test.');
}
