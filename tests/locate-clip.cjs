// Mock Premiere: the review-list click must open the main sequence, park the
// playhead on the clip's first frame and select only that clip's A/V items.
const {readFileSync}=require('node:fs');
const {runInNewContext}=require('node:vm');
const assert=require('node:assert/strict');
const wrap=items=>Object.assign(items,{numItems:items.length});
const tracks=items=>Object.assign(items,{numTracks:items.length});
const calls=[];
const clip=(id,path,start)=>({nodeId:id,start:{ticks:String(start)},selected:false,
  projectItem:{getMediaPath:()=>path},setSelected(on,ui){this.selected=!!on;calls.push(['setSelected',id,!!on,ui]);}});
const target=clip('v-b','/素材/机位B/B0001.MP4','1000');
const targetAudio=clip('a-b','/素材/机位B/B0001.MP4','1000');
const sameStartOther=clip('v-a','/素材/机位A/A0001.MP4','1000');
const sameFileLater=clip('v-b2','/素材/机位B/B0001.MP4','5000');
const recorder=clip('a-rec','/素材/内录/ZOOM0005.WAV','0');
const sequence={sequenceID:'main-1',name:'TimeSync-机位上下分轨 x',end:'9000',
  videoTracks:tracks([{clips:wrap([sameStartOther])},{clips:wrap([target,sameFileLater])}]),
  audioTracks:tracks([{clips:wrap([recorder])},{clips:wrap([targetAudio])}]),
  setPlayerPosition(t){calls.push(['setPlayerPosition',t]);}};
const project={path:'/p/demo.prproj',documentID:'doc-9',activeSequence:null,
  sequences:Object.assign({0:{sequenceID:'main-1',name:sequence.name}},{numSequences:1}),
  openSequence(id){calls.push(['openSequence',id]);this.activeSequence=id==='main-1'?sequence:null;}};
const sandbox={app:{project},File:function(p){this.fsName=p;this.alias=false;}};
runInNewContext(readFileSync('plugin/host.jsx','utf8'),sandbox);
const locate=(...a)=>JSON.parse(sandbox.timeSyncWorkspaceLocateClip(...a));

let r=locate('/p/demo.prproj','doc-9','main-1','1000','/素材/机位B/B0001.MP4');
assert.deepEqual(r,{ok:true,selected:2});
assert.deepEqual(calls.filter(c=>c[0]!=='setSelected'),[['openSequence','main-1'],['setPlayerPosition','1000']]);
assert.deepEqual(calls[0],['openSequence','main-1'],'sequence opens before the playhead moves');
assert.deepEqual(['v-b','a-b'].map(id=>[target,targetAudio].find(c=>c.nodeId===id).selected),[true,true]);
assert.deepEqual([sameStartOther,sameFileLater,recorder].map(c=>c.selected),[false,false,false]);

// Premiere tells what is selected: only that is let go, and only the clip itself is touched.
calls.length=0;for(const c of [sameStartOther,sameFileLater,recorder,target,targetAudio])c.selected=false;sameFileLater.selected=recorder.selected=true;
sequence.getSelection=()=>[sameFileLater,recorder];
assert.deepEqual(locate('/p/demo.prproj','doc-9','main-1','5000','/素材/机位B/B0001.MP4'),{ok:true,selected:1});
assert.deepEqual([sameStartOther,sameFileLater,recorder,target,targetAudio].map(c=>c.selected),[false,true,false,false,false]);
assert.equal(calls.filter(c=>c[0]==='setSelected').length,3);
assert.deepEqual(locate('/p/demo.prproj','doc-9','main-1','1000','/素材/机位B/B0001.MP4'),{ok:true,selected:2});

// Guards: stale project, missing sequence, tick beyond the sequence, no such clip.
calls.length=0;
assert.equal(locate('/p/demo.prproj','other-doc','main-1','1000','/x').code,'STALE');
assert.equal(locate('/p/demo.prproj','doc-9','gone','1000','/x').code,'NO_SEQUENCE');
assert.equal(locate('/p/demo.prproj','doc-9','main-1','9001','/x').code,'BAD_TICK');
assert.equal(locate('/p/demo.prproj','doc-9','main-1','abc','/x').code,'BAD_TICK');
assert.equal(locate('/p/demo.prproj','doc-9','main-1','1000','/没有.MP4').code,'NO_CLIP');
assert.equal(calls.filter(c=>c[0]==='openSequence').length,3,'stale/missing guards open nothing');
console.log('Locate-clip simulations passed');
