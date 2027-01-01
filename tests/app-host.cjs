const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {createHost} = require('../app/host-app');

function fixture(t) {
  const root = fs.mkdtempSync(path.join(fs.realpathSync(os.tmpdir()), 'timesync-app-host-'));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  const source = path.join(root, '合成素材');
  const movies = path.join(root, 'movies');
  const workDir = path.join(root, 'work');
  fs.mkdirSync(source);
  fs.mkdirSync(workDir);
  const xml = path.join(workDir, 'TimeSync-chronology-123-job.xml');
  fs.writeFileSync(xml, '<xmeml/>');
  const invocations = [], actions = [];
  let running = false, installed = false;
  const host = createHost({
    workDir, movies, now: () => new Date(2026, 11, 21, 15, 30),
    start(...args) { invocations.push(args); running = true; return invocations.length; },
    isRunning: () => running, reveal: file => actions.push(file),
    finalCut: () => installed && 'Final Cut Pro',
    openFinalCut: async (bundle, file) => actions.push([bundle, file])
  });
  const call = async (name, ...args) => JSON.parse(await host.dispatch(name + '(' + args.map(JSON.stringify).join(',') + ')'));
  const args = ['timesync-app', 'timesync-app', xml, 1, source];
  function complete(reportTransform = report => report) {
    running = false;
    const dir = invocations.at(-1)[3];
    const files = Object.fromEntries(['premiere', 'resolve', 'fcp'].map(format => {
      const file = path.join(dir, format + '.xml');
      fs.writeFileSync(file, '<xml/>');
      return [format, file];
    }));
    const invocation = invocations.at(-1);
    const sections = invocation.includes('--sections')
      ? JSON.parse(fs.readFileSync(invocation.at(-1), 'utf8')).map(({name}, index) => {
        const folder = path.join(dir, '按时段');
        fs.mkdirSync(folder, {recursive: true});
        const resolve = path.join(folder, index + '.xml');
        fs.writeFileSync(resolve, '<xml/>');
        return {name, resolve};
      }) : [];
    fs.writeFileSync(xml + '.export.json', JSON.stringify(reportTransform({
      ok: true, files, sections, clips: 2, warnings: []
    })));
    return files;
  }
  return {call, args, invocations, actions, complete, movies, source, workDir, enableFinalCut: () => { installed = true; }};
}

test('export uses an empty timestamped directory, returns one receipt and enables local actions', async t => {
  const x = fixture(t);
  assert.equal((await x.call('timeSyncFolderTarget')).documentId, 'timesync-app');
  const pending = await x.call('timeSyncFolderImport', ...x.args);
  const [, xml] = x.args.slice(1);
  const dir = path.join(x.movies, 'TimeSync', '合成素材 2026-12-21 1530');
  assert.deepEqual(fs.readdirSync(dir), []);
  assert.deepEqual(x.invocations[0], ['export', xml, '--output-dir', dir, '--name', '合成素材',
    '--report', xml + '.export.json', '--progress', pending.progress, '--cancel', pending.cancel]);
  assert.deepEqual(await x.call('timeSyncFolderImport', ...x.args), pending);
  assert.deepEqual(await x.call('timeSyncFolderImportStatus', ...x.args), pending);
  assert.equal(x.invocations.length, 1);
  const files = x.complete();
  const report = await x.call('timeSyncFolderImportStatus', ...x.args);
  assert.equal(report.clips, 2);
  assert.deepEqual(report.sections, []);
  assert.deepEqual(report.files, files);
  assert.equal(report.finalCutInstalled, false);
  assert.equal((await x.call('timeSyncAppOpenFinalCut')).ok, false);
  x.enableFinalCut();
  assert.equal((await x.call('timeSyncFolderImportStatus', ...x.args)).finalCutInstalled, true);
  assert.equal((await x.call('timeSyncAppReveal', 'premiere')).ok, true);
  assert.equal((await x.call('timeSyncAppOpenFinalCut')).ok, true);
  assert.deepEqual(x.actions, [files.premiere, ['Final Cut Pro', files.fcp]]);
});

test('missing and escaped receipts cannot display exports, and retry keeps the previous folder', async t => {
  const x = fixture(t);
  assert.equal((await x.call('timeSyncWorkspaceJump')).code, 'UNSUPPORTED');
  assert.equal((await x.call('timeSyncFolderImportStatus', ...x.args)).ok, false);
  await x.call('timeSyncFolderImport', ...x.args);
  x.complete(report => ({...report, files: {...report.files, fcp: x.args[2]}}));
  assert.equal((await x.call('timeSyncFolderImportStatus', ...x.args)).ok, false);
  assert.equal((await x.call('timeSyncAppReveal', 'fcp')).ok, false);
  const next = [...x.args];
  next[2] = path.join(x.workDir, 'TimeSync-chronology-124-job.xml');
  fs.writeFileSync(next[2], '<xmeml/>');
  assert.equal((await x.call('timeSyncFolderImport', ...next)).pending, true);
  assert.match(x.invocations[1][3], /1530 \(2\)$/);
});

test('named frame ranges stay ordered and their sidecar is removed after the export', async t => {
  const x = fixture(t);
  const titles = [{name:'开场',start:0,end:49},{name:'仪式',start:49,end:98}];
  assert.equal((await x.call('timeSyncFolderImport', ...x.args, titles)).pending, true);
  const invocation = x.invocations[0];
  assert.equal(invocation.at(-2), '--sections');
  const sidecar = invocation.at(-1);
  assert.deepEqual(JSON.parse(fs.readFileSync(sidecar, 'utf8')), titles);
  x.complete();
  const report = await x.call('timeSyncFolderImportStatus', ...x.args);
  assert.equal(report.ok, true);
  assert.deepEqual(report.sections.map(section=>section.name),['开场','仪式']);
  assert.ok(report.sections.every(section=>path.basename(path.dirname(section.resolve))==='按时段'));
  assert.equal(fs.existsSync(sidecar), false);
});

test('a lone range exports only the main files; overlapping ranges never start', async t => {
  const x = fixture(t);
  const first = {name:'总时段',start:0,end:100};
  assert.equal((await x.call('timeSyncFolderImport', ...x.args, [first,{name:'重叠',start:99,end:120}])).ok, false);
  assert.equal(x.invocations.length, 0);
  assert.equal((await x.call('timeSyncFolderImport', ...x.args, [first])).pending, true);
  assert.ok(!x.invocations[0].includes('--sections'));
  x.complete();
  assert.deepEqual((await x.call('timeSyncFolderImportStatus', ...x.args)).sections, []);
});

test('a section receipt cannot point to a main export', async t => {
  const x = fixture(t);
  const ranges = [{name:'开场',start:0,end:49},{name:'仪式',start:49,end:98}];
  await x.call('timeSyncFolderImport', ...x.args, ranges);
  x.complete(report => {
    report.sections[0].resolve = report.files.resolve;
    return report;
  });
  assert.equal((await x.call('timeSyncFolderImportStatus', ...x.args)).ok, false);
});
