const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const ref='/tmp/acceptance.prproj',doc='qa-doc',suffix='1600000000010-fresh01';
const title='TimeSync-机位上下分轨 '+suffix, older='TimeSync-机位上下分轨 1600000000010-wfspl0bd';
const seq=(name,sequenceID)=>({name,sequenceID});
const source=seq('02','origin'),old=seq(older,'historical'),unrelated=seq('other edit','other');
const output=seq(title,'exact-result'),duplicate=seq(title,'ambiguous-result');
const xml='/tmp/TimeSync-chronology-'+suffix+'.xml';
function harness(){
 const h={importCount:0,openCalls:[],bins:[]};
 const p={path:ref,documentID:doc,activeSequence:source,
 sequences:{0:source,1:old,numSequences:2},rootItem:{children:{numItems:0},createBin(name){h.bins.push(name);return {name};}},
 importFiles(){h.importCount++;return false;},openSequence(id){h.openCalls.push(id);}};
 const ctx={app:{project:p},File:function(file){this.exists=true;this.fsName=file;}};
 vm.runInNewContext(fs.readFileSync(process.argv[2]||'plugin/host.jsx','utf8'),ctx);
 ctx.timeSyncWorkbenchReadV3=()=>({ok:true,stamp:'origin-only',sequenceId:source.sequenceID,project:{path:ref,documentId:doc}});
 return Object.assign(h,{p,
  add(x){p.sequences[p.sequences.numSequences++]=x;},
  begin(){return JSON.parse(ctx.timeSyncWorkspaceImportHere('timeline',ref,doc,source.sequenceID,'origin-only',xml,0));},
  read(last=false){return JSON.parse(ctx.timeSyncWorkspaceFinishImport(ref,doc,suffix,last));},
  checkOpen(){return JSON.parse(ctx.timeSyncWorkspaceCheckOpen(ref,doc,suffix,false,false));},
 });
}
{
 const h=harness(); assert.equal(h.begin().pending,true);
 h.add(unrelated);
 assert.equal(h.read().pending,true);assert.deepEqual(h.openCalls,[]);
 h.add(output);
 const receipt=h.read();assert.equal(receipt.sequenceId,output.sequenceID);assert.equal(receipt.opened,false);assert.equal(receipt.openPending,true);
 h.p.activeSequence=output;
 const end=h.checkOpen();assert.equal(end.opened,true);assert.equal(end.sequenceId,output.sequenceID);
 assert.deepEqual(h.openCalls,[output.sequenceID]);assert.equal(h.importCount,1);
}
{
 const h=harness();h.add(output);
 assert.equal(h.begin().code,'DUPLICATE');assert.equal(h.importCount,0);
}
{
 const h=harness();h.begin();h.add(output);h.add(duplicate);
 assert.equal(h.read(true).code,'IMPORT_UNVERIFIED');assert.equal(h.importCount,1);assert.deepEqual(h.openCalls,[]);
}
{
 const h=harness();h.begin();h.add(output);h.p.documentID='other-doc';
 assert.equal(h.read().code,'STALE');assert.deepEqual(h.openCalls,[]);
}
console.log('Exact per-run native-sequence identity harness: ignores historical and unrelated items, waits for matching active ID, rejects an existing token or two matching results, and never opens into a switched project.');
