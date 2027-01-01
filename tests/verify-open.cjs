const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const path='/tmp/p.prproj',doc='project',suffix='1600000000010-wfspl0bd',name='TimeSync-机位上下分轨 '+suffix;
const source={sequenceID:'source'}, out={sequenceID:'result',name}, other={sequenceID:'other'};
function test(kind){
 let opens=0,imports=0;
 const p={path,documentID:doc,activeSequence:source,sequences:{0:source,numSequences:1},rootItem:{children:{numItems:0},createBin(){return {}}},
 importFiles(){imports++;this.sequences[1]=out;this.sequences.numSequences=2;return false;},
 openSequence(id){assert.equal(id,'result');opens++;if(kind==='retry'&&opens===2)this.activeSequence=out;},save(){throw Error('unexpected save');}};
 const c={app:{project:p},File:function(f){this.exists=true;this.fsName=f}};vm.runInNewContext(fs.readFileSync(process.argv[2]||'plugin/host.jsx','utf8'),c);
 c.timeSyncWorkbenchReadV3=()=>({ok:true,stamp:'stamp',sequenceId:'source',project:{path,documentId:doc}});
 const parse=JSON.parse,r=parse(c.timeSyncWorkspaceImportHere('timeline',path,doc,'source','stamp','/tmp/TimeSync-chronology-'+suffix+'.xml',0));
 assert.ok(r.openPending,JSON.stringify(r));assert.equal(r.opened,false);
 const call=(retry,last)=>parse(c.timeSyncWorkspaceCheckOpen(path,doc,suffix,retry,last));
 if(kind==='after') p.activeSequence=out;
 if(kind==='switched') p.activeSequence=other;
 const q=call(kind!=='after',true);
 assert.equal(q.opened,kind==='after'||kind==='retry');
 assert.equal(opens,kind==='retry'?2:1);assert.equal(imports,1);assert.equal(p.sequences[0],source);
}
for(const k of ['after','retry','switched']) test(k);
console.log('Auto-open readback handles delayed activation, one open-only retry, and a manual switch without reimport.');
