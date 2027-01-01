const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict');
const path='/tmp/project.prproj',doc='doc',source={sequenceID:'source',name:'source'},other={sequenceID:'other',name:'Other edit'};
const file='/tmp/TimeSync-chronology-1600000000010-wfspl0bd.xml';
const output={sequenceID:'new', name:'TimeSync-机位上下分轨 1600000000010-wfspl0bd'};
function run(switchAway) {
 let imports=0, opens=0;
 const p={path,documentID:doc,activeSequence:source,sequences:{numSequences:1,0:source},rootItem:{children:{numItems:0},createBin(){return {}}},importFiles(){imports++;return false},openSequence(id){opens++;return true}};
 const c={app:{project:p},File:function(p){this.fsName=p;this.exists=true;}};vm.runInNewContext(fs.readFileSync(process.argv[2]||'plugin/host.jsx','utf8'),c);
 c.timeSyncWorkbenchReadV3=()=>({ok:true,stamp:'proof',sequenceId:'source',project:{path,documentId:doc}});
 const r1=JSON.parse(c.timeSyncWorkspaceImportHere('timeline',path,doc,'source','proof',file,0));assert(r1.pending);
 p.sequences[1]=output;p.sequences.numSequences=2;
 const r2=JSON.parse(c.timeSyncWorkspaceFinishImport(path,doc,r1.ticket,false));assert(r2.openPending);assert.equal(r2.opened,false);
 p.activeSequence=switchAway?other:output;
 const r3=JSON.parse(c.timeSyncWorkspaceCheckOpen(path,doc,r1.ticket,true,false));assert.equal(r3.opened,!switchAway);assert.equal(r3.openPending,undefined);assert.equal(imports,1);assert.equal(opens,1);
 assert.equal(p.activeSequence,switchAway?other:output);assert.equal(p.sequences[0],source);
}
run(false);run(true);
console.log('Activation readback accepts actual output and does not steal user-switched timeline; no repeat import/open: PASS');
