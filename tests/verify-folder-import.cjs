// Folder import: no source sequence, one import into the open saved project, chapters verified.
const {readFileSync}=require('node:fs'),{runInNewContext}=require('node:vm'),assert=require('node:assert/strict');
const path='/p/婚礼.prproj', id='d', suffix='1600000000010-abcde', xml='/tmp/TimeSync-chronology-'+suffix+'.xml';
const other={name:'剪辑',sequenceID:'old'};
const main={name:'TimeSync-锚点同步 '+suffix,sequenceID:'main'};
let imports=0;
const p={path,documentID:id,activeSequence:other,sequences:{0:other,numSequences:1},
  rootItem:{children:{numItems:0},createBin(name){return {name};}},
  importFiles(){imports++;return true;},openSequence(n){assert.equal(n,'main');this.activeSequence=main;}};
const c={app:{project:p},File:function(f){this.fsName=f;this.exists=true;}};
runInNewContext(readFileSync(process.argv[2]||'plugin/host.jsx','utf8'),c);
const target=JSON.parse(c.timeSyncFolderTarget());
assert.deepEqual([target.ok,target.path,target.documentId],[true,path,id]);
assert.equal(JSON.parse(c.timeSyncFolderImport('/p/别的.prproj',id,xml,2)).code,'STALE');
assert.equal(JSON.parse(c.timeSyncFolderImport(path,id,'/tmp/other.xml',2)).code,'BAD_XML');
assert.equal(imports,0);
let r=JSON.parse(c.timeSyncFolderImport(path,id,xml,2));
assert.equal(r.pending,true,JSON.stringify(r));
p.sequences={0:other,1:main,2:{name:'01-接亲 · '+suffix,sequenceID:'c1'},numSequences:3};
r=JSON.parse(c.timeSyncWorkspaceFinishImport(path,id,suffix,false));
assert.equal(r.pending,true,'waits for every chapter sequence');
p.sequences[3]={name:'02-仪式 · '+suffix,sequenceID:'c2'};p.sequences.numSequences=4;
r=JSON.parse(c.timeSyncWorkspaceFinishImport(path,id,suffix,false));
assert.equal(r.ok,true);assert.equal(r.main,main.name);
assert.equal(r.opened,true,'opens the result while the previously active sequence is still in front');
assert.equal(imports,1);
const repeated=JSON.parse(c.timeSyncFolderImportStatus(path,id,xml,2));
assert.equal(repeated.sequenceId,'main');
assert.equal(imports,1,'retry must reuse the native sequence');
p.path='/p/新.prproj';
assert.equal(JSON.parse(c.timeSyncFolderTarget()).path,'/p/新.prproj');
p.path='';
assert.equal(JSON.parse(c.timeSyncFolderTarget()).code,'NO_PROJECT');
console.log('Folder import: project guard, XML name guard, waits for all chapter sequences, one import: PASS');
