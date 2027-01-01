const assert=require('node:assert/strict'),fs=require('node:fs'),cp=require('node:child_process'),d=require('../plugin/diagnostic-export');
const secret='/fixtures/alice/example.mov token=ABCD';
const sample={version:'2.0.7',host:secret,macos:'15.2',engine:false,reasons:['offline',secret],errors:['HOST_ERROR',secret],extra:secret};
const json=JSON.stringify(d.build(sample));assert(!json.includes('alice'));assert(!json.includes('ABCD'));assert.equal(d.build(sample).counts.offline,1);assert.equal(d.build(sample).errors.length,1);
const rows=[{referenceId:'a',itemId:'b',reason:'insufficient_independent_evidence'}, {referenceId:'b',itemId:'a',reason:'insufficient_independent_evidence'}, {referenceId:secret,itemId:'c',reason:secret}];
const graph=d.graphCounts({candidate_diagnostics:{graphSections:[{dropped:rows}]}});
assert.equal(graph.insufficient_independent_evidence,1);assert.equal(graph.other,1);
const safe=JSON.stringify(d.build({graph_rejections:{...graph,[secret]:5}}));assert(!safe.includes('alice'));assert(!safe.includes('ABCD'));
assert.equal(d.graphCounts({}).insufficient_independent_evidence || 0, 0);
const pair = {referenceId:'c', itemId:'d', reason:'insufficient_independent_evidence'};
const report = {candidate_diagnostics:{graphSections:[{dropped:[...rows,pair]}]}};
assert.equal(d.graphCounts(report).insufficient_independent_evidence,2);
const os=require('node:os'),path=require('node:path');
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'timesync-test-'));
const p=path.join(dir,'diagnostic.zip');
try {
  fs.writeFileSync(p,Buffer.from(d.zip(sample),'base64'));
  const output=cp.execFileSync('/usr/bin/unzip',['-p',p,'diagnostic.json'],{encoding:'utf8'});
  assert.deepEqual(JSON.parse(output),d.build(sample));
  assert(!output.includes(secret));
} finally {
  fs.rmSync(dir,{recursive:true,force:true});
}
console.log('Diagnostic ZIP whitelist and sensitive input: PASS');
