const assert=require('node:assert/strict');
const M=require('../plugin/workbench-model.js');
assert.deepEqual(M.folderStep({}),{current:1,completed:0,primary:'pick-folder'});
assert.deepEqual(M.folderStep({path:'/clips'}),{current:2,completed:1,primary:'scan-selected'});
assert.deepEqual(M.folderStep({path:'/clips',scanned:true}),{current:3,completed:2,primary:'folder-sync'});
assert.deepEqual(M.folderStep({path:'/clips',scanned:true,syncing:true}),{current:4,completed:3,primary:'folder-sync'});
assert.deepEqual(M.folderStep({complete:true}),{current:4,completed:4,primary:'open-sync-result'});
const items=[
 {id:'a',kind:'video',path:'/show/A/001.mp4'},
 {id:'a-audio',kind:'audio',path:'/show/A/001.mp4'},
 {id:'b',kind:'video',path:'/show/B/001.mp4'},
 {id:'b2',kind:'video',path:'/show/B/002.mp4'},
 {id:'c',kind:'video',path:'/show/C/003.mp4'},
];
const seg=(path,index,start,end)=>({type:'video',path,index,start,end});
const rows=M.folderCameraResults(items,{not_carried:['c'],candidate_diagnostics:{review_candidates:[{itemId:'b2'}]}},
 {perFrame:10,tickAt:f=>String(f*10),segments:[seg('/show/A/001.mp4',0,0,100),seg('/show/B/001.mp4',1,10,90),seg('/show/B/002.mp4',1,100,200)]});
assert.deepEqual(rows.map(r=>[r.camera,r.aligned,r.review,r.omitted,r.total]),[['C',0,0,1,1],['B',1,1,0,2],['A',1,0,0,1]]);
assert.equal(rows[1].items[0].tick,'1000');
assert.match(rows[1].items[0].reason,/需要你确认/);
assert.equal(rows[2].items[0].tick,'0');
const neutral=M.folderCameraResults(items,{graph_aligned_paths:[],different_sound_paths:[items[0].path],
 unplaced_recorder_reasons:{[items[4].path]:'没有找到和机位相同的声音'}},
 {tickAt:String,segments:[seg(items[0].path,0,0,100)]}).flatMap(camera=>camera.items);
assert.equal(neutral.find(item=>item.path===items[0].path).status,'different');
assert.match(neutral.find(item=>item.path===items[0].path).reason,/同时在拍，但声音不同/);
assert.equal(neutral.find(item=>item.path===items[4].path).reason,'没有找到和机位相同的声音');
console.log('Folder step transitions, video source deduplication, ordering, review and omissions passed.');
