const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');
const assert = require('node:assert/strict');
const wrap = items => Object.assign(items, { numItems: items.length });
const tracks = items => Object.assign(items, { numTracks: items.length });
const point = ticks => ({ ticks: String(ticks) });
const media = (nodeId, name, path, offline = false) => ({
  name, nodeId, type: 1, getMediaPath:()=>path, isOffline:()=>offline,
});
const a = media('cam-a', 'A.mov', '/素材/A.mov');
const ext = media('audio-a', 'Sound.wav', '/素材/Sound.wav');
const missing = media('camera-b', 'B.mov', '/素材/B.mov', true);
const a2 = media('camera-c', 'A.mov', '/素材/第二天/A.mov');
const sequenceItem = {...media('seq','Assembly','/wrong.mov'),isSequence:()=>true};
const clip = (nodeId, p, st, en, from='10', to='710') => ({
  nodeId, name:p.name, projectItem:p, start:point(st), end:point(en), inPoint:point(from),outPoint:point(to)
});
const jumps = [];
const s = {
  name:'办公室', sequenceID:'master-A', frameSizeHorizontal:1920, frameSizeVertical:1080, timebase:'100', end:'1200',
  getInPointAsTime:()=>point('10'),getOutPointAsTime:()=>point('760'),getPlayerPosition:()=>point('200'),
  videoTracks: tracks([{clips:wrap([clip('track-1',a,'100','800'),clip('track-2',a2,'900','1200','0','300')])}]),
  audioTracks: tracks([{clips:wrap([clip('track-3',ext,'100','800')])}]),
  setPlayerPosition(ticks){ jumps.push(ticks); }
};
const pp = { name:'Fixture', path:'/test/Fixture.prproj', documentID:'doc-1', activeSequence:s,
  rootItem:{ children:wrap([{type:2,children:wrap([a,missing,sequenceItem])},ext,a2]) },
  save(){ throw Error('must not write'); }, importFiles() { throw Error('must not write'); } };
const app = { project:pp, version:'26.0.0' };
const onDisk = new Set();
const vm = {app,JSON:undefined,ProjectItemType:{BIN:2},File:function(p){this.fsName=p;this.exists=onDisk.has(p);}};
runInNewContext(readFileSync('plugin/host.jsx','utf8'),vm);
const get = scope => JSON.parse(vm.timeSyncWorkspaceRead(scope));
assert.equal(get('timeline').loop, undefined);
const seq = get('timeline');
assert.equal(seq.scope,'timeline');
assert.equal(seq.project.documentId,'doc-1');
assert.deepEqual(seq.items.map(x=>x.path),['/素材/A.mov','/素材/第二天/A.mov','/素材/Sound.wav']);
assert.deepEqual(seq.items.map(x=>[x.kind,x.track,x.start,x.end,x.inPoint,x.outPoint]),[
  ['video',0,'100','800','10','710'],['video',0,'900','1200','0','300'],['audio',0,'100','800','10','710']
]);
assert.deepEqual(seq.range,{inPoint:'10',outPoint:'760',playhead:'200',timebase:'100',end:'1200',width:1920,height:1080});
const bin=get('project');
assert.equal(bin.scope,'project');
assert.deepEqual(bin.items.map(x=>[x.path,x.status]),[
  ['/素材/A.mov','pending'],['/素材/B.mov','offline'],['/素材/Sound.wav','pending'],['/素材/第二天/A.mov','pending']
]);
assert.equal(bin.skipped,1);
assert.equal(get('invalid').ok,false);
pp.activeSequence=null;
assert.equal(get('timeline').code,'NO_SEQUENCE');
pp.activeSequence=s; pp.path='';
assert.equal(get('project').code,'UNSAVED_PROJECT');
pp.path='/test/Fixture.prproj';
assert.equal(JSON.parse(vm.timeSyncWorkspaceJump(pp.path,'doc-1','wrong-sequence','400')).ok,false);
assert.equal(JSON.parse(vm.timeSyncWorkspaceJump(pp.path,'doc-1','master-A','-1')).ok,false);
assert.equal(JSON.parse(vm.timeSyncWorkspaceJump(pp.path,'wrong-doc','master-A','400')).ok,false);
assert.equal(JSON.parse(vm.timeSyncWorkspaceJump(pp.path,'doc-1','master-A','1201')).ok,false);
assert.deepEqual(jumps,[]);
assert.equal(JSON.parse(vm.timeSyncWorkspaceJump(pp.path,'doc-1','master-A','400')).ok,true);
assert.deepEqual(jumps,['400']);
const model=require('../plugin/workbench-model.js');
const draft=model.newDraft(seq);
assert.deepEqual(draft.offsets,{});
assert.throws(()=>model.nudge(draft,'missing',1),/已不在/);
const plus=model.nudge(draft,seq.items[0].id,1);
assert.equal(plus.offsets[seq.items[0].id],1);
const neutral=model.nudge(plus,seq.items[0].id,-1);
assert.deepEqual(neutral.offsets,{});
assert.deepEqual(draft.offsets,{});
const named=model.addChapter(draft,seq,'办公室采访','interview','100','500');
assert.equal(named.chapters[0].recording,'unverified');
assert.throws(()=>model.addChapter(named,seq,'工厂走访','walkthrough','480','550'),/重叠/);
const second=model.addChapter(named,seq,'工厂走访','walkthrough','600','1000');
assert.deepEqual(model.moveChapter(second,second.chapters[1].id,-1).chapters.map(x=>x.category),['walkthrough','interview']);
assert.throws(()=>model.addChapter(named,{...seq, sequenceId:'new'},'另一个','interview','100','500'),/序列已切换/);
assert.throws(()=>model.addChapter(named,seq,'空','interview','500','500'),/晚于/);
assert.throws(()=>model.addChapter(named,seq,'太长','interview','1100','1300'),/超出/);
assert.throws(()=>model.addChapter(named,{...seq,items:seq.items.slice(2)},'素材变了','review','820','850'),/没有生成新序列/);
const file=model.plan(named,seq);
assert.equal(file.version,2);
assert.equal(file.execution.status,'not_run');
assert.equal(file.chapters[0].recording,'unverified');
assert.equal(file.source.project.documentId,'doc-1');
assert.equal(file.outputs.policy,'new-sequences-only');
assert.throws(()=>model.plan(named,{...seq,items:seq.items.slice(1)}),/没有生成新序列/);
console.log('Scope capture, source identity, chapters, preview nudges and write guards passed');
const chosen=model.toggleAnalysis(draft,seq.items[1].id);
assert.deepEqual(chosen.analysisItemIds,[seq.items[1].id]);
const reference=model.pickReference(chosen,seq.items[0].id);
assert.deepEqual(reference.analysisItemIds,[seq.items[0].id,seq.items[1].id]);
assert.equal(model.plan(reference,seq).referenceId,seq.items[0].id);
assert.equal(model.toggleAnalysis(reference,seq.items[0].id).referenceId,'');
assert.equal(model.plan(model.toggleAnalysis(chosen,seq.items[1].id),seq).analysisItemIds,undefined);

vm.File=function(path){this.fsName=path;this.exists=true;};
const source=pp.path, sourceID=pp.documentID;
const xml='/tmp/TimeSync-chapters-1797475440444-abcdefghi.xml';
let hits=[];
const review={
  name:'review',path:'/tmp/review.prproj',documentID:'new',
  rootItem:{children:wrap([]),createBin(name){hits.push('bin');return {name};}},
  sequences:{numSequences:0},
  importFiles(paths, mute, bin){
    assert.deepEqual(Array.from(paths),[xml]);assert.equal(mute,true);
    assert.match(bin.name,/^TimeSync /);hits.push('import');
    this.sequences={numSequences:2,0:{name:'00-TimeSync 分段总序列',sequenceID:'new-total'},1:{name:'01-访谈',sequenceID:'new-chapter'}};
    return true;
  },
  openSequence(id){hits.push('open:'+id);},
  save(){throw Error('must not save or touch source project');},
};
const reviewTarget=()=>JSON.parse(vm.timeSyncWorkspaceReviewTarget(source,sourceID));
const imp=(target=review.path,dest='new',file=xml)=>JSON.parse(vm.timeSyncWorkspaceImport(source,sourceID,target,dest,file));
app.project=pp;
assert.equal(reviewTarget().code,'SOURCE_PROJECT');
assert.equal(imp().code,'SOURCE_PROJECT');
app.project=review;
assert.equal(reviewTarget().ok,true);
assert.equal(imp('/wrong.prproj').code,'REVIEW_SWITCHED');
assert.equal(imp(review.path,'other-doc').code,'REVIEW_SWITCHED');
assert.equal(imp(review.path,'new','/tmp/arbitrary.xml').code,'BAD_XML');
review.rootItem.children=wrap([a]);
assert.equal(imp().code,'REVIEW_NOT_EMPTY');
assert.deepEqual(hits,[]);
review.rootItem.children=wrap([]);
assert.equal(imp().ok,true);
assert.deepEqual(hits,['bin','import','open:new-total']);
assert.equal(imp().code,'REVIEW_NOT_EMPTY');
console.log('Isolated review import guards passed');

const sameName = {...seq,sequenceId:'same-display-name-other-id'};
assert.equal(sameName.sequenceName,seq.sequenceName);
assert.throws(()=>model.check(draft,sameName),/序列已切换/);
const trimmed={...seq,items:seq.items.map((row,i)=>i===0?{...row,inPoint:'11'}:row)};
assert.throws(()=>model.check(draft,trimmed),/没有生成新序列/);
const outcomes={anchorId:'reference',matches:[{itemId:'match'}],unknown:[
  {itemId:'capped',reason:'batch_decode_limit'},
  {itemId:'not-selected',reason:'not_selected'},
  {itemId:'weak',reason:'insufficient_unique_waveform_agreement'},
  {itemId:'silent',reason:'silence_or_very_quiet'},
  {itemId:'offline',reason:'offline'}
]};
assert.deepEqual(model.summarizeExecution(outcomes),{reference:1,matched:1,pending:3,notAnalyzed:2});
assert.equal(model.isNotAnalyzed('batch_decode_limit'),true);
assert.equal(model.isNotAnalyzed('not_selected'),true);
assert.equal(model.isNotAnalyzed('insufficient_unique_waveform_agreement'),false);
// Premiere matches a clip by its exact tick; hours into a 59.94 sequence a float was one off and the jump missed.
{
  const node=(localName,text,...children)=>({localName,textContent:text,children,getAttribute:()=>'f'});
  const seq=(base,ntsc,start)=>{const clip=node('clipitem','',node('file',''),node('start',String(start)),node('end',String(start+10)));
    const sequence=node('sequence','',node('rate','',node('timebase',String(base)),node('ntsc',ntsc)),node('media','',node('video','',node('track','',clip))));
    return {documentElement:node('xmeml','',node('project','',node('children','',sequence))),getElementsByTagName:()=>[node('file','',node('pathurl','file://localhost/a.mp4'))]};};
  for(const [base,ntsc,frame] of [[60,'TRUE',4237833600n],[24,'TRUE',10594584000n],[30,'TRUE',8475667200n],[25,'FALSE',10160640000n]])
    for(const start of [0,1,1292163,1636585,9999999]) {
      const t=model.folderTimeline(seq(base,ntsc,start));
      assert.equal(t.tickAt(t.segments[0].start),String(BigInt(start)*frame));
    }
}
// Just after opening, Premiere calls media offline although the file is there, then changes its mind:
// both reads must agree, or the finished sync is thrown away.
{
  vm.File=function(p){this.fsName=p;this.exists=onDisk.has(p);};
  missing.isOffline=()=>true;const seen=()=>vm.tsWorkspaceMedia(missing).status;
  assert.equal(seen(),'offline');
  onDisk.add('/素材/B.mov');assert.equal(seen(),'pending');
  missing.isOffline=()=>false;assert.equal(seen(),'pending');
}
// After an XML import every clip goes back to the owner's own item; new footage is re-read; settings and copies are put right.
{
  const log='S-Log3',plain='Rec. 709',bin=(name,...kids)=>{const b={name,type:2,nodeId:name,children:wrap(kids)};
    b.createBin=n=>{const x=bin(n);x.home=b;b.children.push(x);b.children.numItems++;return x;};
    b.deleteBin=()=>{const i=b.home.children.indexOf(b);b.home.children.splice(i,1);b.home.children.numItems--;};return b;};
  const drop=(b,x)=>{const i=b.children.indexOf(x);if(i>=0){b.children.splice(i,1);b.children.numItems--;return true;}return b.children.some(y=>y.type===2&&drop(y,x));};
  let root;const item=(id,path,space)=>{const x={type:1,nodeId:id,name:path.slice(1),space,isSequence:()=>false,isMulticamClip:()=>false,isMergedClip:()=>false,getMediaPath:()=>path,getColorSpace:()=>({name:x.space}),
    changeMediaPath(){x.space=log;return true;},moveBin(to){drop(root,x);to.children.push(x);to.children.numItems++;}};return x;};
  const motion=(scale,keyed)=>{let v=scale;return {matchName:'AE.ADBE Motion',properties:wrap([{displayName:'缩放',isTimeVarying:()=>!!keyed,getValue:()=>v,setValue(x){v=x;}}])};};
  // Like Premiere: a new item rewinds the trim. A stubborn clip also shrinks and stays so while it holds the new item.
  const cut=(x,at,stubborn,from=0)=>{let cur=x,end=point(at+9);const c={name:x.name,start:point(at),inPoint:point(from),outPoint:point(from+9),
    get end(){return stubborn&&cur!==x?point(at+8):end;},set end(v){end=v;},
    get projectItem(){return cur;},set projectItem(v){cur=v;c.inPoint=point(0);c.outPoint=point(9);}};c.mediaType='Video';c.components=wrap([motion(100)]);return c;};
  vm.Time=function(){};
  const seqOf=(id,settings,...clips)=>{const q={name:id,sequenceID:id,timebase:'100',projectItem:{type:1,nodeId:'q'+id,name:id,isSequence:()=>true,moveBin(to){drop(root,q.projectItem);to.children.push(q.projectItem);to.children.numItems++;}},settings,getSettings(){return {...this.settings};},setSettings(v){this.settings=v;},
    videoTracks:tracks([{clips:wrap(clips)}]),audioTracks:tracks([])};return q;};
  const A=item('A','/a',log),A2=item('A2','/a',log),B=item('B','/b',log),xa=item('xa','/a',plain),xb=item('xb','/b',plain),xc=item('xc','/c',plain);
  const src=seqOf('S',{tone:1,videoFrameRate:25,hidden:'log on'},cut(A2,0),cut(B,50)),out=seqOf('R',{tone:0,videoFrameRate:25},cut(xa,0,false,40),cut(xb,100),cut(xc,200));
  src.videoTracks[0].clips[0]=cut(A2,0,false,40);src.videoTracks[0].clips[0].components=wrap([motion(50)]);src.videoTracks[0].clips[1].components=wrap([motion(30,true)]);
  const box=bin('TimeSync 自动同步 1600000000010-abcde',xa,xb,xc,out.projectItem);root=bin('root',bin('素材',A,A2,B,src.projectItem),box);
  app.project={path:'/p',documentID:'d',rootItem:root,sequences:Object.assign([src,out],{numSequences:2}),openSequence(id){this.shown=id;},
    createNewSequenceFromClips:()=>seqOf('T',{tone:1,videoFrameRate:60,videoFrameWidth:9,hidden:'log on'}),deleteSequence(){this.gone=true;}};
  const keep=(...x)=>JSON.parse(vm.timeSyncWorkspaceKeepMedia(...x));
  assert.equal(keep('/other','d','S',box.name).code,'STALE');assert.equal(keep('/p','d','S','nothing').code,'NO_BIN');
  const r=keep('/p','d','S',box.name);
  assert.deepEqual([r.relinked,r.refreshed,r.removed,r.settings,r.problems,r.files],[2,1,2,1,[],3]);
  assert.deepEqual(Array.from(out.videoTracks[0].clips).map(c=>c.projectItem.nodeId),['A2','B','xc']);      // the copy the sequence used, not just any
  assert.deepEqual([out.videoTracks[0].clips[0].inPoint.ticks,out.videoTracks[0].clips[0].outPoint.ticks],['40','49']);
  assert.equal(r.adjusted,1);assert.deepEqual(Array.from(out.videoTracks[0].clips).map(c=>c.components[0].properties[0].getValue()),[50,100,100]);
  assert.equal(xc.space,log);assert.deepEqual(out.settings,src.settings);
  // A section that shows only a stretch of a clip still gets that clip's scale.
  const part=out.videoTracks[0].clips[0];part.inPoint=point(42);part.outPoint=point(45);part.components=wrap([motion(100)]);src.timebase='1';
  assert.equal(keep('/p','d','S',box.name).adjusted,1);assert.equal(part.components[0].properties[0].getValue(),50);
  part.inPoint=point(10);part.components=wrap([motion(100)]);assert.equal(keep('/p','d','S',box.name).adjusted,0);src.timebase='100';
  assert.deepEqual(Array.from(box.children).map(x=>x.name),['素材','序列']);
  assert.deepEqual(Array.from(box.children[0].children).map(x=>x.nodeId),['xc']);
  assert.deepEqual(Array.from(box.children[1].children).map(x=>x.nodeId),['qR']);
  // A clip that would move keeps its imported item and is reported; folder mode takes Premiere's own settings.
  const xd=item('xd','/a',plain),odd=seqOf('R2',{tone:0,videoFrameRate:25,videoFrameWidth:1920},cut(xd,0,true)),box2=bin('TimeSync 自动同步 1600000000011-abcde',xd,odd.projectItem);
  root.children.push(box2);root.children.numItems++;app.project.sequences=Object.assign([src,out,odd],{numSequences:3});app.project.activeSequence=out;
  const z=keep('/p','d','',box2.name);
  // The short sequence stays up until Premiere has caught up; then the one that was open comes back, whichever comes first.
  assert(!app.project.gone);assert.deepEqual([z.temp,z.front],['T','R']);
  app.project.sequences=Object.assign([src,out,odd,{sequenceID:'T'}],{numSequences:4});
  assert.equal(JSON.parse(vm.timeSyncWorkspaceMediaDone('/other','d',z.temp,z.front)).code,'STALE');assert(!app.project.gone);
  assert(JSON.parse(vm.timeSyncWorkspaceMediaDone('/p','d',z.temp,z.front)).ok);
  assert(app.project.gone);assert.equal(app.project.shown,'R');
  assert.deepEqual([z.relinked,z.refreshed,z.problems],[0,1,['a']]);assert.equal(odd.videoTracks[0].clips[0].projectItem,xd);assert.equal(odd.videoTracks[0].clips[0].end.ticks,'9');
  assert.deepEqual([odd.settings.hidden,odd.settings.videoFrameRate,odd.settings.videoFrameWidth,app.project.gone],['log on',25,1920,true]);
  delete xd.getColorSpace;
  delete app.project.createNewSequenceFromClips;
  const fallback=keep('/p','d','',box2.name);
  assert.equal(fallback.ok,true);
  assert.equal(fallback.unverifiedColors,1);
  assert(fallback.diagnostics.some(d=>d.code==='MEDIA_COLOR'));
  assert(fallback.diagnostics.some(d=>d.code==='MEDIA_TEMP'));
  assert.equal(fallback.temp,undefined);
  assert.equal(odd.videoTracks[0].clips[0].projectItem,xd);
  app.project=pp;
}
// The synced sequence takes the original's name and bin; the original stays as a backup.
{
  const bin=(name,...kids)=>({name,type:2,nodeId:name,children:wrap(kids)});
  const make=(name,id)=>{const q={name,sequenceID:id,projectItem:{type:1,nodeId:'n-'+id}};q.projectItem.moveBin=to=>{
    for(const b of bins){const i=b.children.indexOf(q.projectItem);if(i>=0){b.children.splice(i,1);b.children.numItems--;}}
    to.children.push(q.projectItem);to.children.numItems++;};return q;};
  const src=make('我的序列','S'),out=make('TimeSync-同步 1-a','R'),old=make('我的序列（同步前）','O');
  const home=bin('序列',src.projectItem),ours=bin('TimeSync 自动同步 1-a',out.projectItem),root=bin('root',home,ours),bins=[root,home,ours];
  const list=[src,out,old];app.project={path:'/p',documentID:'d',rootItem:root,sequences:Object.assign(list,{numSequences:3})};
  const swap=(...x)=>JSON.parse(vm.timeSyncWorkspaceTakePlace(...x));
  assert.equal(swap('/other','d','S','R','TimeSync 自动同步 1-a').code,'STALE');
  assert.equal(swap('/p','d','S','S','TimeSync 自动同步 1-a').code,'NO_SEQUENCE');
  assert.deepEqual([src.name,out.name],['我的序列','TimeSync-同步 1-a']);
  assert.deepEqual(swap('/p','d','S','R','TimeSync 自动同步 1-a'),{ok:true,name:'我的序列',backup:'我的序列（同步前 2）',moved:true});
  assert.deepEqual([src.name,out.name],['我的序列（同步前 2）','我的序列']);
  assert(home.children.includes(out.projectItem)&&ours.children.includes(src.projectItem));
  // Premiere refuses the second rename: both keep their names.
  const x=make('甲','S2'),y={sequenceID:'R2',projectItem:{},get name(){return '乙';},set name(v){}};
  app.project.sequences=Object.assign([x,y],{numSequences:2});
  assert.equal(swap('/p','d','S2','R2','').code,'RENAME_ERROR');assert.equal(x.name,'甲');
  app.project=pp;
}
// Stretches of the day: joined by the pause the owner chose, named by time; Premiere cuts them, nothing is deleted.
{
  const t=(h,m)=>new Date(2026,10,28,h,m).getTime()/1000,piece=(startFrame,clips,a,b,rest,unclocked=0)=>({startFrame,endFrame:0,clips,unclocked,first:a,last:b,rest});
  const pieces=[piece(5,3,t(9,12),t(9,50),null),piece(100,2,t(9,55),t(10,40),300,1),piece(200,4,t(13,0),t(13,30),8400)];
  const two=model.daySections(pieces,30,300);
  assert.deepEqual(two.map(s=>[s.start,s.end,s.clips,s.unclocked]),[[0,200,5,1],[200,300,4,0]]);
  assert.deepEqual(two.map((_,i)=>model.sectionName(two,i)),['01 上午 09:12–10:40','02 下午 13:00–13:30']);
  assert.equal(model.daySections(pieces,5,300).length,3);assert.equal(model.daySections(pieces,200,300).length,1);
  two[0].title='接亲';two[1].first+=86400;two[1].last+=86400;
  assert.deepEqual(two.map((_,i)=>model.sectionName(two,i)),['01 接亲 11-28 上午 09:12–10:40','02 11-29 下午 13:00–13:30']);
  const bin=(name,...kids)=>{const b={name,type:2,nodeId:'b-'+name,children:wrap(kids),createBin(n){const x=bin(n);b.children.push(x);b.children.numItems++;return x;}};return b;};
  const root=bin('root'),list=[];let ranges=[],made=0;
  const seq=(name,id)=>{const q={name,sequenceID:id,projectItem:{type:1,nodeId:'n'+id,moveBin(to){q.home=to.name;}}};return q;};
  const main=seq('我的序列','M');Object.assign(main,{a:-400000,z:-400000,getInPoint(){return this.a;},getOutPoint(){return this.z;},setInPoint(v){this.a=v;},setOutPoint(v){this.z=v;},
    createSubsequence(all){assert.equal(all,true);if(this.fail)return null;ranges.push([this.a,this.z]);const q=seq('x','N'+(++made));list.push(q);list.numSequences++;return q;}});
  list.push(main);list.numSequences=1;
  vm.Time=function(){let v;Object.defineProperty(this,'ticks',{get:()=>v,set(x){v=x;this.seconds=Number(x)/254016000000;}});};
  app.project={path:'/p',documentID:'d',rootItem:root,sequences:list,activeSequence:main,openSequence(){}};
  const go=(...x)=>JSON.parse(vm.timeSyncWorkspaceSections('/p','d','M',...x)),sec=n=>String(n*254016000000);
  assert.equal(JSON.parse(vm.timeSyncWorkspaceSections('/other','d','M',[],[],'')).code,'STALE');
  const r=go([{id:'',name:'01 上午',start:'0',end:sec(8)},{id:'',name:'02 下午',start:sec(8),end:sec(12)}],[],'');
  assert.deepEqual([r.ids,r.problems,r.bin],[['N1','N2'],[],'按时段 · 我的序列']);assert.deepEqual(ranges,[[0,8],[8,12]]);
  assert.deepEqual([main.a,main.z],[-400000,-400000]);                             // the owner's own in and out points
  assert.deepEqual(list.map(q=>q.name),['我的序列','01 上午','02 下午']);assert.equal(list[1].home,r.bin);
  // Merge: one new cut, both old ones put aside, same bin although the main sequence was renamed meanwhile.
  main.name='改名';const m=go([{id:'',name:'01 全部',start:'0',end:sec(12)}],['N1','N2'],r.binId);
  assert.deepEqual([m.ids,m.bin,list[1].home,list[2].home,list.length],[['N3'],r.bin,'合并或拆开前','合并或拆开前',4]);
  assert.deepEqual(go([{id:'N3',name:'01 接亲',start:'0',end:sec(12)}],[],r.binId).ids,['N3']);assert.equal(list[3].name,'01 接亲');assert.equal(ranges.length,3);
  go([{id:'N1',back:true,name:'01 上午',start:'0',end:sec(8)}],['N3'],r.binId);assert.deepEqual([list[1].home,list[3].home,ranges.length],[r.bin,'合并或拆开前',3]);
  assert.equal(model.sectionTime({first:t(20,0),last:t(20,0)+6*3600},true),'11-28 晚上 20:00–11-29 02:00');
  assert.equal(go([{id:'gone',name:'x'}],[],'').code,'NO_SEQUENCE');
  main.fail=true;assert.deepEqual(go([{id:'',name:'坏',start:'0',end:'9'}],[],r.binId).problems,['坏']);assert.equal(main.a,-400000);
  app.project=pp;
}
console.log('Same-name sequence and changed-trim guards, distinct analysis statuses passed');
