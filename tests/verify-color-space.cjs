const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

function wrap(list) {
  return Object.assign(list, { numItems: list.length });
}
function tracks(list) {
  return Object.assign(list, { numTracks: list.length });
}
function point(ticks) {
  return { ticks: String(ticks) };
}

function makeHarness() {
  const ctx = {
    Time: function () { this.ticks = '0'; },
    File: function (p) { this.fsName = p; this.exists = true; },
    app: {}
  };
  vm.runInNewContext(fs.readFileSync('plugin/host.jsx', 'utf8'), ctx);
  let root;
  const drop = (b, x) => {
    const i = b.children.indexOf(x);
    if (i >= 0) { b.children.splice(i, 1); b.children.numItems--; return true; }
    return b.children.some(y => y.type === 2 && drop(y, x));
  };
  const bin = (name, ...kids) => {
    const b = { name, type: 2, nodeId: 'b-' + name, children: wrap(kids) };
    b.createBin = n => { const x = bin(n); x.home = b; b.children.push(x); b.children.numItems++; return x; };
    b.deleteBin = () => { const i = b.home.children.indexOf(b); b.home.children.splice(i, 1); b.home.children.numItems--; };
    return b;
  };
  const item = (id, path, cs, opts = {}) => {
    const x = {
      type: 1, nodeId: id, name: path.split('/').pop(),
      cs, origCs: opts.origCs || cs, overrideCs: opts.overrideCs || { empty: true, name: '' },
      inputLut: opts.inputLut || '00000000-0000-0000-0000-000000000000',
      proxy: opts.proxy || '',
      colorManaged: opts.colorManaged !== undefined ? opts.colorManaged : true,
      refreshedTo: opts.refreshedTo || { empty: false, name: 'Sony S-Log3/S-Gamut3.Cine', primaries: 1012, transferCharacteristic: 1001, matrixEquation: 1, isSceneReferred: true },
      isSequence: () => false, isMulticamClip: () => false, isMergedClip: () => false, isOffline: () => !!opts.offline,
      getMediaPath: () => path,
      isColorManagedMedia: () => x.colorManaged,
      getColorSpace: () => x.cs,
      getOriginalColorSpace: () => x.origCs,
      getOverrideColorSpace: () => x.overrideCs,
      getInputLUTID: () => x.inputLut,
      hasProxy: () => Boolean(x.proxy),
      getProxyPath: () => x.proxy,
      changeMediaPath() {
        x.changed = (x.changed || 0) + 1;
        x.cs = x.refreshedTo;
        x.origCs = x.refreshedTo;
        return true;
      },
      moveBin(to) { drop(root, x); to.children.push(x); to.children.numItems++; return true; }
    };
    return x;
  };
  const clip = (x, start, end, mediaType = 'Video') => {
    let cur = x;
    const c = {
      name: x.name, mediaType, start: point(start), end: point(end),
      inPoint: point(0), outPoint: point(end - start), components: wrap([]),
      get projectItem() { return cur; },
      set projectItem(v) { cur = v; c.inPoint = point(0); c.outPoint = point(end - start); }
    };
    return c;
  };
  const seq = (id, settings, vclips, aclips = []) => {
    const q = {
      name: id, sequenceID: id, timebase: '4237833600', settings,
      projectItem: { type: 1, nodeId: 'seq-' + id, name: id, isSequence: () => true, moveBin(to) { drop(root, q.projectItem); to.children.push(q.projectItem); to.children.numItems++; return true; } },
      getSettings() { return { ...this.settings }; },
      setSettings(v) { this.settings = v; },
      videoTracks: tracks([{ clips: wrap(vclips) }]),
      audioTracks: tracks([{ clips: wrap(aclips) }])
    };
    return q;
  };
  return { ctx, bin, item, clip, seq, setRoot(r) { root = r; } };
}

const xmlRec709 = { empty: false, name: 'Rec. 709', primaries: 1, transferCharacteristic: 1, matrixEquation: 0, isSceneReferred: false };
const sonyLog = { empty: false, name: 'Sony S-Log3/S-Gamut3.Cine', primaries: 1012, transferCharacteristic: 1001, matrixEquation: 1, isSceneReferred: true };
const nativeRec709 = { empty: false, name: 'Rec. 709', primaries: 1, transferCharacteristic: 1, matrixEquation: 1, isSceneReferred: false };
const emptyWav = { empty: true, name: '', primaries: 2, transferCharacteristic: 2, matrixEquation: 2, isSceneReferred: false };

// 1. Poisoned XML item in a renamed bin must NOT be reused over freshly refreshed Sony S-Log3;
//    meanwhile an item with a user override/LUT/proxy IS reused, and audio-only WAV does not trigger MEDIA_COLOR.
{
  const h = makeHarness();
  const poisoned = h.item('old-xml', '/disk/source-4/TEST_04.MP4', xmlRec709);
  const overridden = h.item('old-ov', '/disk/source-3/TEST_03.MP4', xmlRec709, { overrideCs: { empty: false, name: 'Rec. 709' } });
  const freshSony = h.item('new-1', '/disk/source-4/TEST_04.MP4', xmlRec709);
  const freshOv = h.item('new-2', '/disk/source-3/TEST_03.MP4', xmlRec709);
  const freshWav = h.item('new-wav', '/disk/source-1/TEST_01.WAV', emptyWav, { colorManaged: false, refreshedTo: emptyWav });
  const outSeq = h.seq('sync-1', { autoToneMapEnabled: false, autoInputGamutCompressionEnabled: false, videoFrameRate: 60, videoFrameWidth: 1920, videoFrameHeight: 1080 },
    [h.clip(freshSony, 0, 100, 'Video'), h.clip(freshOv, 100, 200, 'Video')],
    [h.clip(freshWav, 0, 200, 'Audio')]
  );
  const box = h.bin('TimeSync 自动同步 1600000000000-abcef', freshSony, freshOv, freshWav, outSeq.projectItem);
  const root = h.bin('root', h.bin('河源原素材', poisoned, overridden), box);
  h.setRoot(root);
  let tempFirst = null;
  h.ctx.app.project = {
    path: '/p/test.prproj', documentID: 'doc1', rootItem: root, activeSequence: outSeq,
    sequences: Object.assign([outSeq], { numSequences: 1 }),
    createNewSequenceFromClips(_n, items) {
      tempFirst = items[0];
      return h.seq('temp', { autoToneMapEnabled: true, autoInputGamutCompressionEnabled: true, videoFrameRate: 60, videoFrameWidth: 3840, videoFrameHeight: 2160 }, []);
    },
    deleteSequence() {}, openSequence() {}
  };

  const res = JSON.parse(h.ctx.timeSyncWorkspaceKeepMedia('/p/test.prproj', 'doc1', '', box.name));
  assert.equal(res.ok, true);
  assert.deepEqual(res.problems, []);
  assert.deepEqual(res.diagnostics, []);
  assert.equal(res.unverifiedColors, undefined, 'audio-only WAV must not raise unverifiedColors');
  assert.equal(res.files, 3);
  assert.equal(tempFirst, freshSony, 'temp sequence must be seeded from a video clip, not audio');
  // TEST_04 was NOT relinked to poisoned XML copy; it was refreshed to Sony S-Log3!
  assert.equal(outSeq.videoTracks[0].clips[0].projectItem, freshSony);
  assert.equal(freshSony.cs.name, 'Sony S-Log3/S-Gamut3.Cine');
  assert.equal(poisoned.changed || 0, 0, 'existing user item must not be mutated during sync');
  // TEST_03 HAD an explicit user override, so it WAS relinked to the owner item!
  assert.equal(outSeq.videoTracks[0].clips[1].projectItem, overridden);
  assert.equal(outSeq.settings.autoToneMapEnabled, true);
  assert.equal(outSeq.settings.videoFrameWidth, 1920);
  // Idempotent re-run after tsWorkspaceOrganizeImported moved sequences into box/序列
  const rerun = JSON.parse(h.ctx.timeSyncWorkspaceKeepMedia('/p/test.prproj', 'doc1', '', box.name));
  assert.equal(rerun.ok, true);
  assert.deepEqual(rerun.problems, []);
}

// 2. timeSyncRestoreColorSpace repairs an existing broken XML sequence in place without shifting clips
//    and skips already-healthy or user-overridden items.
{
  const h = makeHarness();
  const brokenSony = h.item('s1', '/disk/source-4/TEST_04.MP4', xmlRec709);
  const brokenDji = h.item('d1', '/disk/source-5/TEST_05.MOV', xmlRec709, { refreshedTo: nativeRec709 });
  const healthy = h.item('h1', '/disk/source-2/TEST_02.MP4', sonyLog);
  const userOverride = h.item('u1', '/disk/source-3/TEST_03.MP4', xmlRec709, { overrideCs: { empty: false, name: 'Rec. 709' } });
  const wav = h.item('w1', '/disk/source-1/TEST_01.WAV', emptyWav, { colorManaged: false, refreshedTo: emptyWav });
  const seq = h.seq('TimeSync-锚点同步', { autoToneMapEnabled: false, autoInputGamutCompressionEnabled: false, videoFrameRate: 60, videoFrameWidth: 1920, videoFrameHeight: 1080 },
    [h.clip(brokenSony, 0, 100), h.clip(brokenDji, 100, 200), h.clip(healthy, 200, 300), h.clip(userOverride, 300, 400)],
    [h.clip(wav, 0, 400, 'Audio')]
  );
  const root = h.bin('root', brokenSony, brokenDji, healthy, userOverride, wav, seq.projectItem);
  h.setRoot(root);
  h.ctx.app.project = {
    path: '/p/existing.prproj', documentID: 'doc2', rootItem: root, activeSequence: seq,
    sequences: Object.assign([seq], { numSequences: 1 }),
    createNewSequenceFromClips() {
      return h.seq('temp-c', { autoToneMapEnabled: true, autoInputGamutCompressionEnabled: true, videoFrameRate: 60, videoFrameWidth: 3840, videoFrameHeight: 2160 }, []);
    },
    deleteSequence() {}, openSequence() {}
  };

  const res = JSON.parse(h.ctx.timeSyncRestoreColorSpace('', ''));
  assert.equal(res.ok, true);
  assert.equal(res.refreshed, 2);
  assert.equal(res.alreadyOk, 1);
  assert.equal(res.skipped, 1);
  assert.equal(res.shifted, 0);
  assert.equal(res.settingsUpdated, true);
  assert.deepEqual(res.problems, []);
  assert.equal(brokenSony.cs.name, 'Sony S-Log3/S-Gamut3.Cine');
  assert.equal(brokenDji.cs.matrixEquation, 1);
  assert.equal(userOverride.changed || 0, 0);
  assert.equal(seq.settings.autoToneMapEnabled, true);
  assert.equal(seq.settings.videoFrameWidth, 1920);
}

// 3. When Premiere's FCP7 XML importer deduplicates and reuses an existing broken XML item outside `box`,
//    timeSyncWorkspaceKeepMedia still refreshes it if it looks like an un-refreshed XML placeholder.
{
  const h = makeHarness();
  const existingBroken = h.item('ext-xml', '/disk/source-4/TEST_04.MP4', xmlRec709);
  const outSeq = h.seq('sync-dedup', { autoToneMapEnabled: false, autoInputGamutCompressionEnabled: false, videoFrameRate: 60, videoFrameWidth: 1920, videoFrameHeight: 1080 },
    [h.clip(existingBroken, 0, 100, 'Video')],
    []
  );
  const box = h.bin('TimeSync 自动同步 1600000000000-dedup', outSeq.projectItem);
  const root = h.bin('root', h.bin('河源原素材', existingBroken), box);
  h.setRoot(root);
  h.ctx.app.project = {
    path: '/p/dedup.prproj', documentID: 'doc3', rootItem: root, activeSequence: outSeq,
    sequences: Object.assign([outSeq], { numSequences: 1 }),
    createNewSequenceFromClips() {
      return h.seq('temp-d', { autoToneMapEnabled: true, autoInputGamutCompressionEnabled: true, videoFrameRate: 60, videoFrameWidth: 3840, videoFrameHeight: 2160 }, []);
    },
    deleteSequence() {}, openSequence() {}
  };
  const res = JSON.parse(h.ctx.timeSyncWorkspaceKeepMedia('/p/dedup.prproj', 'doc3', '', box.name));
  assert.equal(res.ok, true);
  assert.equal(res.refreshed, 1);
  assert.deepEqual(res.problems, []);
  assert.equal(existingBroken.cs.name, 'Sony S-Log3/S-Gamut3.Cine');
}

console.log('Color space preservation, poisoned-own guard, audio-only guard, and in-place repair: PASS');
