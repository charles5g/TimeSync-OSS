// Restore picture size against a mocked Premiere: the real host script driven by the real panel.
const disk=require('node:fs'), {readFileSync}=disk;
const {spawn,spawnSync}=require('node:child_process');
const {join,resolve}=require('node:path');
const {tmpdir}=require('node:os');
const {runInNewContext,createContext,runInContext}=require('node:vm');
const assert=require('node:assert/strict');
const {test}=require('node:test');
const read=name=>readFileSync('plugin/'+name,'utf8');
const plain=x=>JSON.parse(JSON.stringify(x));

// mock-begin
// A clip's Motion: Position, Scale, Scale Width, Uniform Scale. A number, or keyframes {seconds:value}.
function premiere() {
  let ids=0;
  const list=rows=>Object.assign(rows,{numItems:rows.length});
  const param=(value,o={})=>{
    const keys=value!==null&&typeof value==='object'?Object.entries(value).map(([t,v])=>({ticks:t,value:v})):null;
    return {displayName:'本地化名称',value,keys,
      isTimeVarying:()=>!!keys,getValue:()=>value,
      setValue(v){if(!o.stuck)value=v;},
      getKeys:()=>keys&&keys.map(k=>({ticks:k.ticks})),
      getValueAtKey:t=>keys.find(k=>k.ticks===t.ticks).value,
      setValueAtKey(t,v){if(!o.stuck)keys.find(k=>k.ticks===t.ticks).value=v;},
      read:()=>keys?Object.fromEntries(keys.map(k=>[k.ticks,k.value])):value};
  };
  const item=(path,size,o={})=>{
    const x={type:1,name:path.replace(/^.*\//,''),nodeId:o.id||'item'+(++ids),path,size,offline:false,reads:0,
      getMediaPath:()=>x.path,isOffline:()=>x.offline,isSequence:()=>!!o.nested,isMulticamClip:()=>!!o.multicam,
      getProjectMetadata(){x.reads++;return JSON.stringify({'Column.Intrinsic.VideoInfo':x.size?x.size[0]+' x '+x.size[1]+' (1.0)':''});}};
    return x;
  };
  const clip=(source,o={})=>{
    const scale=o.scale===undefined?100:o.scale, width=o.width===undefined?100:o.width;
    const props=list([param([.5,.5]),param(scale,o),param(width,o),param(o.width===undefined),param(0),param([.5,.5])]);
    let held=source;
    const c={name:o.name||(source&&source.path?source.path.replace(/^.*\//,''):source?source.name:'字幕'),
      start:{ticks:String(o.at||0)},end:{ticks:String((o.at||0)+10)},inPoint:{ticks:String(o.from||0)},outPoint:{ticks:String((o.from||0)+10)},
      // Like Premiere: a new item rewinds the trim. `swap` makes it refuse the item, or move or resize the clip.
      get projectItem(){return held;},set projectItem(v){
        if(o.swap==='refuse')return;
        held=v;c.inPoint={ticks:'0'};c.outPoint={ticks:'10'};
        if(o.swap==='move')Object.defineProperty(c,'end',{get:()=>({ticks:'999'}),set(){}});
        if(o.swap==='scale')props[1].setValue(1);
        if(o.swap==='sound')o.sound[0].start={ticks:'7'};
      },
      components:list([{matchName:'AE.ADBE Opacity',properties:list([])},{matchName:'AE.ADBE Motion',properties:props}]),
      options:o,motion:()=>[props[1].read(),props[2].read()]};
    return c;
  };
  // Bins and the items in them; a sequence is an item too.
  const bin=(name,kids=[])=>{
    const b={type:2,name,nodeId:'bin-'+name,children:list(kids),createBin(n){const x=bin(n);add(b,x);return x;}};
    return b;
  };
  const add=(to,x)=>{to.children.push(x);to.children.numItems++;};
  const root=bin('root');
  const drop=(x,b)=>{const i=b.children.indexOf(x);if(i>=0){b.children.splice(i,1);b.children.numItems--;}else for(const k of b.children)if(k.type===2)drop(x,k);};
  const place=(x,to)=>{drop(x,root);add(to,x);};
  const project={path:'/p/a.prproj',documentID:'doc-1',rootItem:root,sequences:Object.assign([],{numSequences:0})};
  const trackList=tracks=>Object.assign(tracks.map(clips=>({clips:list(clips)})),{numTracks:tracks.length});
  const sequence=(name,id,tracks,size,home,sound=[])=>{
    const s={name,sequenceID:id,frameSizeHorizontal:size[0],frameSizeVertical:size[1],
      videoTracks:trackList(tracks),audioTracks:trackList(sound),
      projectItem:{type:1,get name(){return s.name;},nodeId:'seq-'+id,isSequence:()=>true,isMulticamClip:()=>false,getMediaPath:()=>'',isOffline:()=>false},
      clone(){
        const again=c=>{
          const o=c.options,motion=c.motion(),next={...o,...o.copy,scale:motion[0],width:o.width===undefined?undefined:motion[1]};
          return clip(c.projectItem,next);
        };
        const heard=sound.map(clips=>clips.map(again)), seen=tracks.map(clips=>clips.map(again));
        for(const c of seen.flat())c.options.sound=heard.flat();
        const copy=sequence(s.name+' Copy','copy'+(++ids),seen,size,home,heard);
        project.sequences.push(copy);project.sequences.numSequences++;project.activeSequence=copy;return true;
      }};
    s.projectItem.moveBin=to=>place(s.projectItem,to);
    add(home,s.projectItem);
    return s;
  };
  const api={list,param,item,clip,project,root,
    // A sequence that others can show: `use` it like any project item.
    nest(name,tracks,{size=[1920,1080],sound=[]}={}){
      const s=sequence(name,'nest'+(++ids),tracks,size,root,sound);
      project.sequences.push(s);project.sequences.numSequences++;
      return s;
    },
    open(tracks,size=[1920,1080],name='婚礼',sound=[]){
      const home=root.createBin('序列');
      const main=sequence(name,'main',tracks,size,home,sound);
      const nests=[...project.sequences];
      project.sequences=Object.assign([main,...nests],{numSequences:1+nests.length});project.activeSequence=main;
      return Object.assign(main,{home});
    }};
  project.openSequence=id=>{project.activeSequence=project.sequences.find(s=>s.sequenceID===id);return true;};
  project.deleteSequence=gone=>{
    const i=project.sequences.indexOf(gone);project.sequences.splice(i,1);project.sequences.numSequences--;
    drop(gone.projectItem,root);
    return true;
  };
  api.globals={app:{project},Time:function(){},ProjectItemType:{BIN:2},File:function(p){this.fsName=p;this.exists=true;},ExternalObject:function(){},
    XMPMeta:function(text){const data=JSON.parse(text);this.getProperty=(_,name)=>data[name]?{value:data[name]}:undefined;}};
  return api;
}
// mock-end

// The panel's own scripts over a stand-in DOM, talking to the real host script.
// `probe` answers for probe_sizes.sh with {path:[w,h]}; without `engine` there is nothing to probe with.
async function panel(pr,{hostId,engine=false,probe,fastClock=false}={}) {
  const html=read('index.html'), elements=new Map(), host={...pr.globals};
  runInNewContext(read('host.jsx'),host);
  const node=id=>{
    const tag=id&&new RegExp('<[a-z]+[^>]*\\bid="'+id+'"[^>]*>').exec(html)?.[0]||'';
    const e={id,hidden:/\shidden[\s>]/.test(tag),checked:false,disabled:false,value:'',textContent:'',children:[],dataset:{},
      style:{setProperty(){}},classList:{add(){},remove(){},toggle(){},contains:()=>false},setAttribute(){},addEventListener(){},
      appendChild(c){e.children.push(c);return c;},replaceChildren(...c){e.children=c;},querySelector:()=>node(''),querySelectorAll:()=>[],
      getContext:()=>null,getBoundingClientRect:()=>({width:0,height:0})};
    return e;
  };
  const $=id=>elements.get(id)||elements.set(id,node(id)).get(id);
  const disk=new Map(), runs=[], stopped=[];
  const fs={readFile:p=>disk.has(p)?{err:0,data:disk.get(p)}:{err:3},writeFile:(p,d)=>{disk.set(p,d);return {err:0};},deleteFile:p=>{disk.delete(p);return {err:0};},
    stat:p=>engine&&/\/(timesync|ffprobe|probe_sizes\.sh)$/.test(p)?{err:0,data:{isFile:()=>true,isDirectory:()=>false}}:{err:3},
    makedir:()=>({err:0}),readdir:()=>({err:3})};
  const processes={isRunning:()=>({err:0,data:true}),terminate:id=>{stopped.push(id);},createProcess(...args){
    const [,,,list,out]=args, files=disk.get(list).split('\n').filter(Boolean);
    runs.push({args,files});
    if(probe)setImmediate(()=>disk.set(out,files.map((f,i)=>probe[f]?(i+1)+' '+probe[f].join(' ')+'\n':'').join('')+'end\n'));
    return {err:0,data:7};
  }};
  let clock=0;
  const window={cep:{fs,process:processes},localStorage:{getItem:()=>null,setItem(){},removeItem(){}},
    addEventListener(){},matchMedia:()=>({matches:false,addEventListener(){}}),
    __adobe_cep__:{getSystemPath:kind=>'/data/'+kind,getHostEnvironment:()=>'{}',
      evalScript:(script,done)=>setImmediate(()=>done(runInContext(script,host)))}};
  if(hostId)window.TimeSyncHost={id:hostId,name:hostId};
  const later=(f,ms)=>{
    if(fastClock&&ms<=1000){clock+=ms;return setImmediate(f);}
    const timer=setTimeout(f,ms);return ms<10000?timer:timer.unref();
  };
  const context=createContext({window,console,...(fastClock?{Date:class extends Date{static now(){return clock;}}}:{}),setTimeout:later,clearTimeout,setInterval,clearInterval,
    requestAnimationFrame(){},cancelAnimationFrame(){},decodeURI,
    document:{getElementById:$,querySelector:()=>node(''),querySelectorAll:()=>[],createElement:()=>node(''),addEventListener(){},body:node(''),documentElement:node('')}});
  window.window=window;
  for(const name of ['workbench-model.js','workbench-runner.js','stage.js','workbench-panel.js']) {
    runInContext(read(name),context);
    Object.assign(context,window);
  }
  const click=async id=>{await $(id).onclick();for(let i=0;i<20;i++)await new Promise(r=>setImmediate(r));};
  const lines=()=>$('restore-files').children.map(row=>({box:row.children[0],text:row.children[1].textContent,detail:row.children[1].children[0].textContent}));
  return {$,host,click,lines,disk,runs,stopped,
    look:()=>$('restore-look-list').children.map(x=>x.textContent),
    rest:()=>$('restore-untouched-list').children.map(x=>x.textContent),
    status:()=>$('restore-status').textContent};
}
const clips=s=>Array.from(s.videoTracks).flatMap(t=>Array.from(t.clips));
const motions=s=>clips(s).map(c=>c.motion());
const names=pr=>Array.from(pr.project.sequences).map(s=>s.name);
const summary=ui=>ui.lines().map(l=>[l.text,l.detail,l.box.checked]);
// Nothing was made: one sequence, under its own name, open, with its own values.
const untouched=(pr,main,before)=>{
  assert.deepEqual(names(pr),['婚礼']);assert.equal(pr.project.activeSequence,main);
  assert.deepEqual(plain(motions(main)),before);
};

test('larger videos at 100% or more shrink to the sequence, in a new sequence beside the original',async()=>{
  const pr=premiere(), {item,clip}=pr;
  const a=item('/m/a.mp4',[3840,2160]), six=item('/m/six.MOV',[6144,3456]);
  const main=pr.open([[clip(a),clip(a,{at:10}),clip(a,{scale:130,at:20})],
    [clip(six),clip(a,{scale:{0:100,254016000000:140}}),clip(a,{width:120})]]);
  const before=plain(motions(main)), ui=await panel(pr);
  await ui.click('restore-check');
  assert.deepEqual(summary(ui),[
    ['a.mp4　3840×2160','缩放 ×50%（含关键帧） · 5 个片段',true],
    ['six.MOV　6144×3456','100% → 31.25% · 1 个片段',true]]);
  assert.match(ui.status(),/「婚礼」1920×1080：默认改 6 个片段/);
  assert.equal(pr.project.sequences.numSequences,1);        // checking writes nothing
  await ui.click('restore-apply');
  const made=pr.project.activeSequence;
  assert.deepEqual(names(pr),['婚礼','婚礼（复原画面大小）']);
  assert.equal(main.name,'婚礼');assert.equal(made.name,'婚礼（复原画面大小）');
  assert(main.home.children.includes(main.projectItem)&&main.home.children.includes(made.projectItem));
  assert.equal(pr.root.children.length,1);                  // no extra bins
  assert.deepEqual(motions(made),[[50,100],[50,100],[65,100],[31.25,100],[{0:50,254016000000:70},100],[50,60]]);
  assert.deepEqual(plain(motions(main)),before);
  assert.match(ui.status(),/改好 6 个片段.*现在打开的就是它.*原来的「婚礼」没有改动/s);
  // Running it again changes nothing: 50% is right; 65% and other in-between values are left to the owner.
  await ui.click('restore-check');
  assert.deepEqual(summary(ui),[['a.mp4　3840×2160','缩放 ×50%（含关键帧） · 3 个片段 · 缩放低于 100%，请看一下',false]]);
  await ui.click('restore-apply');
  assert.match(ui.status(),/还没有勾选/);assert.equal(pr.project.sequences.numSequences,2);
  // From the original again: another copy with its own number, nothing overwritten.
  pr.project.openSequence('main');
  await ui.click('restore-check');await ui.click('restore-apply');
  assert.deepEqual(names(pr),['婚礼','婚礼（复原画面大小）','婚礼（复原画面大小 2）']);
  assert.deepEqual(plain(motions(main)),before);
});

test('a sequence restored before ticks nothing by itself: 250% must not shrink twice',async()=>{
  const pr=premiere(), a=pr.item('/m/a.mp4',[3840,2160]), ui=(pr.open([[pr.clip(a,{scale:250})]]),await panel(pr));
  await ui.click('restore-check');
  assert(ui.lines()[0].box.checked);
  await ui.click('restore-apply');
  assert.deepEqual(motions(pr.project.activeSequence),[[125,100]]);
  await ui.click('restore-check');
  assert.deepEqual(summary(ui),[['a.mp4　3840×2160','125% → 62.5% · 1 个片段',false]]);
  assert.match(ui.status(),/复原过的序列/);
});

test('what is already right or not a larger video stays; counts say why',async()=>{
  const pr=premiere(), {item,clip}=pr;
  const big=item('/m/big.mp4',[3840,2160]), hd=item('/m/hd.mp4',[1920,1080]), photo=item('/m/photo.jpg',[6000,4000]),
    still=item('/m/still.png',[3840,2160]), nest=item('',[1,1],{nested:true}), multi=item('/m/multi.mp4',[3840,2160],{multicam:true}),
    off=item('/m/off.mp4',[3840,2160]), bad=item('/m/bad.mp4',null), old=item('/m/old.mp4',[1440,1080]);
  off.offline=true;
  const adjustment=clip(null);adjustment.isAdjustmentLayer=()=>true;
  pr.open([[clip(big,{scale:50}),clip(big,{scale:{0:50,5:50.0001}}),clip(big,{scale:50,width:50}),clip(hd),clip(photo),clip(still),
    clip(null),adjustment,clip(nest),clip(multi),clip(off),clip(bad),clip(old)]]);
  const ui=await panel(pr);
  await ui.click('restore-check');
  assert.deepEqual(ui.lines(),[]);assert(ui.$('restore-apply').hidden);
  assert.deepEqual(ui.rest(),['缩放已经正确 · 3 个片段','不比序列大 · 2 个片段','图片等非视频 · 2 个片段','字幕、图形、调整图层 · 2 个片段',
    '处理不了的嵌套序列或合并剪辑 · 1 个片段','多机位 · 1 个片段','离线 · 1 个片段','读不到尺寸 · 1 个片段']);
  assert.equal(ui.$('restore-untouched-title').textContent,'不改的 13 个片段');
  assert.match(ui.status(),/不会生成新序列/);assert.equal(pr.project.sequences.numSequences,1);
  assert.equal(big.reads,1);assert.equal(off.reads,0);assert.equal(photo.reads,0);
});

test('picture-in-picture and dipping animation are listed unticked; only ticked lines change',async()=>{
  const pr=premiere(), {item,clip}=pr, a=item('/m/a.mp4',[3840,2160]), b=item('/m/b.mp4',[3840,2160]);
  const main=pr.open([[clip(a),clip(a,{scale:30}),clip(b,{scale:{0:120,5:90}}),clip(b,{width:80})]]);
  const ui=await panel(pr);
  await ui.click('restore-check');
  assert.deepEqual(ui.lines().map(l=>[l.text.split('　')[0],l.box.checked,/请看一下/.test(l.detail)]),
    [['a.mp4',true,false],['a.mp4',false,true],['b.mp4',false,true]]);
  ui.lines()[0].box.checked=false;ui.lines()[2].box.checked=true;
  await ui.click('restore-apply');
  assert.deepEqual(motions(pr.project.activeSequence),[[100,100],[30,100],[{0:60,5:45},100],[50,40]]);
  assert.deepEqual(motions(main),[[100,100],[30,100],[{0:120,5:90},100],[100,80]]);
});

test('portrait follows a portrait sequence; rotated or other shapes are only reported',async()=>{
  const pr=premiere(), {item,clip}=pr, tall=item('/m/tall.mp4',[2160,3840]), wide=item('/m/wide.mp4',[4096,2160]);
  pr.open([[clip(tall),clip(wide)]],[1080,1920]);
  const ui=await panel(pr);
  await ui.click('restore-check');
  assert.deepEqual(summary(ui),[['tall.mp4　2160×3840','100% → 50% · 1 个片段',true]]);
  assert.deepEqual(ui.look(),['wide.mp4　4096×2160 · 1 个片段']);assert(!ui.$('restore-look').hidden);
});

test('any failure keeps the original sequence, its name and its place on screen',async()=>{
  const setup=(options={})=>{
    const pr=premiere(), a=pr.item('/m/a.mp4',[3840,2160]);
    const main=pr.open([[pr.clip(a,{name:'好'}),pr.clip(a,{name:'卡住',...options})]]);
    return {pr,a,main,before:plain(motions(main))};
  };
  const run=async s=>{const ui=await panel(s.pr);await ui.click('restore-check');await ui.click('restore-apply');return ui;};
  // A value that does not read back, static or keyframed: the half-done copy is removed.
  for(const options of [{copy:{stuck:true}},{copy:{stuck:true},scale:{0:100}}]) {
    const s=setup(options), ui=await run(s);
    assert.match(ui.status(),/没有生成新序列：原序列保持原样。\n1 个片段的缩放没写进去：卡住$/);
    untouched(s.pr,s.main,s.before);
  }
  {
    const s=setup({copy:{stuck:true}});s.pr.project.deleteSequence=()=>false;
    const ui=await run(s);
    assert.match(ui.status(),/请在项目面板删掉「婚礼 Copy（复原未完成，可删除）」/);
    assert.equal(s.main.name,'婚礼');assert.equal(s.pr.project.activeSequence,s.main);
  }
  { // Premiere refuses the new name.
    const s=setup(), clone=s.main.clone;
    s.main.clone=()=>{clone();Object.defineProperty(s.pr.project.sequences[1],'name',{get:()=>'婚礼 Copy',set(){}});return true;};
    const ui=await run(s);
    assert.match(ui.status(),/RESTORE_ERROR/);untouched(s.pr,s.main,s.before);
  }
  {
    const s=setup();s.main.clone=()=>false;
    const ui=await run(s);
    assert.match(ui.status(),/无法确认复制出的序列/);untouched(s.pr,s.main,s.before);
  }
});

test('changes after the check, and missing APIs, stop before anything is written',async()=>{
  const setup=()=>{
    const pr=premiere(), a=pr.item('/m/a.mp4',[3840,2160]), main=pr.open([[pr.clip(a)]]);
    return {pr,a,main};
  };
  {
    const {pr,main}=setup(), ui=await panel(pr);
    await ui.click('restore-check');
    main.videoTracks[0].clips[0].start={ticks:'5'};
    await ui.click('restore-apply');
    assert.match(ui.status(),/请重新检查/);assert.equal(pr.project.sequences.numSequences,1);
  }
  for(const breakIt of [s=>delete s.main.clone,s=>delete s.a.getProjectMetadata,(s,ui)=>delete ui.host.XMPMeta,
      s=>delete s.main.videoTracks[0].clips[0].components[1].properties[1].setValue,s=>delete s.pr.project.openSequence,
      s=>delete s.pr.project.deleteSequence,s=>delete s.main.frameSizeHorizontal]) {
    const s=setup(), ui=await panel(s.pr);breakIt(s,ui);
    await ui.click('restore-check');
    assert.match(ui.status(),/没有改动任何序列/);assert.match(ui.status(),/RESTORE_API/);
    assert.equal(s.pr.project.sequences.numSequences,1);
  }
});

// Every sequence's name, clips, items, places and scales: what "unchanged" means at all levels.
const everything=pr=>Array.from(pr.project.sequences).map(s=>[s.name,s.sequenceID,
  [s.videoTracks,s.audioTracks].map(g=>Array.from(g).map(t=>Array.from(t.clips).map(c=>[c.projectItem&&c.projectItem.nodeId,
    c.start.ticks,c.end.ticks,c.inPoint.ticks,c.outPoint.ticks,c.motion()])))]);
const named=(pr,name)=>Array.from(pr.project.sequences).find(s=>s.name===name);
const shown=s=>clips(s).map(c=>c.projectItem.name);
const run=async pr=>{const ui=await panel(pr);await ui.click('restore-check');await ui.click('restore-apply');return ui;};

test('one level: a nested sequence used twice is copied once and both clips show the copy',async()=>{
  const pr=premiere(), {item,clip,nest}=pr, a=item('/m/a.mp4',[3840,2160]), hd=item('/m/hd.mp4',[1920,1080]);
  const inner=nest('仪式',[[clip(a),clip(a,{scale:130,at:10})]]), idle=nest('片头',[[clip(hd)]]);
  const sound=()=>clip(inner.projectItem,{from:3});
  pr.open([[clip(inner.projectItem,{from:3,scale:80}),clip(idle.projectItem,{at:10}),clip(inner.projectItem,{at:20,from:5}),clip(a,{at:30})]],
    [1920,1080],'婚礼',[[sound()]]);
  const before=plain(everything(pr)), ui=await panel(pr);
  await ui.click('restore-check');
  assert.deepEqual(summary(ui),[['a.mp4　3840×2160','多种缩放值 ×50% · 3 个片段，其中 2 个在嵌套里',true]]);
  assert.match(ui.status(),/默认改 3 个片段。\n嵌套序列也会另外复制，原来的不改动。/);
  await ui.click('restore-apply');
  const made=pr.project.activeSequence, copy=named(pr,'仪式（复原画面大小）');
  assert.deepEqual(names(pr),['婚礼','仪式','片头','仪式（复原画面大小）','婚礼（复原画面大小）']);
  assert.equal(made.name,'婚礼（复原画面大小）');
  assert.deepEqual(motions(copy),[[50,100],[65,100]]);
  assert.deepEqual(shown(made),['仪式（复原画面大小）','片头','仪式（复原画面大小）','a.mp4']);
  assert.deepEqual(clips(made).map(c=>[c.start.ticks,c.inPoint.ticks,c.outPoint.ticks]),[['0','3','13'],['10','0','10'],['20','5','15'],['30','0','10']]);
  assert.deepEqual(motions(made),[[80,100],[100,100],[100,100],[50,100]]);
  assert.equal(made.audioTracks[0].clips[0].projectItem,inner.projectItem);   // sound stays on the original
  assert.deepEqual(plain(everything(pr)).slice(0,3),before);
  assert.match(ui.status(),/改好 3 个片段，新序列是「婚礼（复原画面大小）」（另外复制了 1 个嵌套序列）/);
});

test('two levels, each at its own frame size; unticked clips and sequences without work stay shared',async()=>{
  const pr=premiere(), {item,clip,nest}=pr, a=item('/m/a.mp4',[3840,2160]), b=item('/m/b.mp4',[3840,2160]);
  const deep=nest('细节',[[clip(a)]],{size:[1280,720]});
  const other=nest('别的',[[clip(b,{scale:30})]]);
  const middle=nest('仪式',[[clip(deep.projectItem),clip(other.projectItem,{at:10}),clip(a,{at:20,scale:30})]]);
  pr.open([[clip(middle.projectItem),clip(a,{at:10})]]);
  const before=plain(everything(pr)), ui=await run(pr);
  const made=pr.project.activeSequence, mid=named(pr,'仪式（复原画面大小）'), low=named(pr,'细节（复原画面大小）');
  assert.equal(named(pr,'别的（复原画面大小）'),undefined);
  assert.deepEqual(motions(low),[[33.33333333333333,100]]);
  assert.deepEqual(shown(mid),['细节（复原画面大小）','别的','a.mp4']);
  assert.equal(mid.videoTracks[0].clips[1].projectItem,other.projectItem);
  assert.deepEqual(motions(mid)[2],[30,100]);                             // unticked at this level
  assert.deepEqual(shown(made),['仪式（复原画面大小）','a.mp4']);assert.deepEqual(motions(made)[1],[50,100]);
  assert.deepEqual(plain(everything(pr)).slice(0,4),before);
  assert.match(ui.status(),/另外复制了 2 个嵌套序列/);
  // A second run from the original gets its own numbers.
  pr.project.openSequence('main');
  await ui.click('restore-check');await ui.click('restore-apply');
  assert.equal(pr.project.activeSequence.name,'婚礼（复原画面大小 2）');assert(named(pr,'细节（复原画面大小 2）'));
});

test('a restored nested sequence ticks nothing by itself; factors of different sizes are not mixed up',async()=>{
  const pr=premiere(), {item,clip,nest}=pr, a=item('/m/a.mp4',[3840,2160]);
  const done=nest('仪式（复原画面大小）',[[clip(a,{scale:125})]]), small=nest('小',[[clip(a)]],{size:[1280,720]});
  pr.open([[clip(done.projectItem),clip(small.projectItem,{at:10}),clip(a,{at:20})]]);
  const ui=await panel(pr);
  await ui.click('restore-check');
  assert.deepEqual(ui.lines().map(l=>[l.detail,l.box.checked]),[
    ['按所在序列的大小缩小 · 2 个片段，其中 1 个在嵌套里',true],['125% → 62.5% · 1 个片段，其中 1 个在嵌套里',false]]);
  assert.match(ui.status(),/复原过的序列/);
  await ui.click('restore-apply');
  assert.equal(pr.project.activeSequence.videoTracks[0].clips[0].projectItem,done.projectItem);
  assert.deepEqual(motions(named(pr,'小（复原画面大小）')),[[33.33333333333333,100]]);
});

test('a sequence that contains itself, or cannot be found, is counted and not followed',async()=>{
  const pr=premiere(), {item,clip,nest}=pr, a=item('/m/a.mp4',[3840,2160]), lost=item('',[1,1],{nested:true});
  const inner=nest('内',[[clip(a)]]);
  const main=pr.open([[clip(inner.projectItem),clip(lost,{at:10})]]);
  inner.videoTracks[0].clips.push(clip(main.projectItem,{at:10}));inner.videoTracks[0].clips.numItems++;
  const ui=await panel(pr);
  await ui.click('restore-check');
  assert.equal(ui.lines().length,1);assert.deepEqual(ui.rest(),['处理不了的嵌套序列或合并剪辑 · 2 个片段']);
  await ui.click('restore-apply');
  assert.match(ui.status(),/改好 1 个片段/);assert.equal(pr.project.sequences.numSequences,4);
});

test('a swap that is refused or changes anything removes every copy',async()=>{
  for(const swap of ['refuse','move','scale','sound']) {
    const pr=premiere(), {item,clip,nest}=pr, a=item('/m/a.mp4',[3840,2160]);
    const deep=nest('细节',[[clip(a)]]), middle=nest('仪式',[[clip(deep.projectItem)]]);
    const main=pr.open([[clip(middle.projectItem,{copy:{swap}})]],[1920,1080],'婚礼',[[clip(middle.projectItem)]]);
    const before=plain(everything(pr)), ui=await run(pr);
    assert.match(ui.status(),/没有生成新序列：原序列保持原样。\n出问题的序列：「婚礼」。/,swap);
    assert.deepEqual(plain(everything(pr)),before,swap);assert.equal(pr.project.activeSequence,main);
    assert.doesNotMatch(ui.status(),/请在项目面板删掉/);
  }
  // A value that does not read back two levels down: the sequence is named.
  const pr=premiere(), {item,clip,nest}=pr, a=item('/m/a.mp4',[3840,2160]);
  const deep=nest('细节',[[clip(a,{name:'卡住',copy:{stuck:true}})]]);
  pr.open([[clip(deep.projectItem),clip(a,{at:10})]]);
  const before=plain(everything(pr)), ui=await run(pr);
  assert.match(ui.status(),/出问题的序列：「细节」。\n1 个片段的缩放没写进去：卡住/);
  assert.deepEqual(plain(everything(pr)),before);
});

// Premiere's VideoInfo still says 1920x1080 for both, but the files on disk were replaced.
function stale() {
  const pr=premiere(), {item,clip,nest}=pr, six=item('/m/six.mp4',[1920,1080]), inner=item('/m/inner.mp4',[1920,1080]), off=item('/m/off.mp4',[1920,1080]);
  off.offline=true;
  for(const x of [six,inner]){x.refreshed=0;x.refreshMedia=()=>{x.refreshed++;return false;};}
  const nested=nest('仪式',[[clip(inner)]]);
  const main=pr.open([[clip(six),clip(six,{at:10}),clip(nested.projectItem,{at:20}),clip(off,{at:30}),clip(item('/m/p.jpg',[10,10]),{at:40})]]);
  return {pr,six,inner,main,truth:{'/m/six.mp4':[6144,3456],'/m/inner.mp4':[1920,1080]}};
}

test('the size read from the file outranks an out-of-date VideoInfo, and Premiere is refreshed once',async()=>{
  const {pr,six,inner,truth}=stale(), ui=await panel(pr,{engine:true,probe:truth});
  await ui.click('restore-check');
  assert.deepEqual(ui.runs[0].files,['/m/six.mp4','/m/inner.mp4']);   // online video files, nested ones too
  assert.equal(ui.runs[0].args[0],'/bin/bash');
  assert.match(ui.runs[0].args[1],/\/probe_sizes\.sh$/);
  assert.equal(ui.runs[0].args[2],'/Library/Application Support/TimeSync/engine/_internal/ffmpeg/ffprobe');
  assert.deepEqual(summary(ui),[['six.mp4　6144×3456','100% → 31.25% · 2 个片段',true]]);
  assert.doesNotMatch(ui.status(),/没读到/);
  assert.deepEqual([six.refreshed,inner.refreshed],[1,0]);
  assert.equal(ui.disk.size,0);                                        // temporary files removed
  await ui.click('restore-apply');
  assert.deepEqual(motions(pr.project.activeSequence).slice(0,2),[[31.25,100],[31.25,100]]);
  assert.equal(six.refreshed,1);assert.equal(ui.runs.length,1);
});

test('without the engine, or when a file cannot be probed, VideoInfo is used and the panel says so',async()=>{
  for(const options of [{},{engine:true,probe:{}}]) {
    const {pr,six}=stale(), ui=await panel(pr,options);
    await ui.click('restore-check');
    assert.equal(ui.runs.length,options.engine?1:0);
    assert.deepEqual(ui.lines(),[]);assert.equal(six.refreshed,0);
    assert.match(ui.status(),/有 2 个文件没读到实际尺寸，按 Premiere 记录的尺寸判断/);
  }
});

test('a probe that never finishes gives a clear message and changes nothing',async()=>{
  const {pr,six,main}=stale(), before=plain(motions(main));
  const ui=await panel(pr,{engine:true,fastClock:true});
  await ui.click('restore-check');
  assert.match(ui.status(),/读取原片尺寸超时，没有改动任何序列/);assert.match(ui.status(),/RESTORE_PROBE/);
  assert(ui.$('restore-preview').hidden);assert.deepEqual(ui.stopped,[7]);assert.equal(ui.disk.size,0);
  assert.equal(six.refreshed,0);assert.equal(pr.project.sequences.numSequences,2);
  assert.deepEqual(plain(motions(main)),before);
});

// The real script, run by /bin/bash with this machine's ffmpeg tools.
const realFs={
  readFile:p=>{try{return {err:0,data:disk.readFileSync(p,'utf8')};}catch(e){return {err:3};}},
  writeFile:(p,d)=>{disk.writeFileSync(p,d);return {err:0};},deleteFile:p=>{disk.rmSync(p,{force:true});return {err:0};},
  stat:p=>{try{const s=disk.statSync(p);return {err:0,data:{isFile:()=>s.isFile(),isDirectory:()=>s.isDirectory()}};}catch(e){return {err:3};}},
  makedir:p=>{disk.mkdirSync(p);return {err:0};}};
const script=resolve('plugin/probe_sizes.sh');
const tool=(name,...args)=>{
  const done=spawnSync(name,args,{encoding:'utf8'});
  assert.equal(done.status,0,name+' is needed for this test: '+(done.error?.message||done.stderr));
  return done.stdout;
};
const temporary=t=>{const dir=disk.mkdtempSync(join(tmpdir(),'ts probe '));t.after(()=>disk.rmSync(dir,{recursive:true,force:true}));return dir;};

test('real script: awkward names, rotation, cover art; completion does not depend on isRunning',async t=>{
  const dir=temporary(t), media=join(dir,'素材 dir'), engine=join(dir,'engine'), work=join(dir,'work dir');
  disk.mkdirSync(media);disk.mkdirSync(join(engine,'_internal','ffmpeg'),{recursive:true});
  disk.symlinkSync(tool('/bin/sh','-c','command -v ffprobe').trim(),join(engine,'_internal','ffmpeg','ffprobe'));
  disk.writeFileSync(join(engine,'timesync'),'');
  const make=(...args)=>tool('ffmpeg','-hide_banner','-loglevel','error','-y',...args);
  const base=join(dir,'base.mp4'), turned=join(media,'竖 拍.mp4'), upside=join(media,'upside.mp4'), cover=join(media,'cover only.m4a'), junk=join(media,'junk.mp4');
  make('-f','lavfi','-i','testsrc2=size=384x216:rate=25','-t','0.2','-pix_fmt','yuv420p',base);
  make('-display_rotation','90','-i',base,'-c','copy',turned);
  make('-display_rotation','180','-i',base,'-c','copy',upside);
  make('-f','lavfi','-i','color=size=60x60','-frames:v','1',join(dir,'c.png'));
  make('-f','lavfi','-i','sine','-i',join(dir,'c.png'),'-t','0.2','-map','0','-map','1','-c:a','aac','-c:v','png','-disposition:v:0','attached_pic',cover);
  disk.writeFileSync(junk,'not a video');
  const odd=['-leading dash.mp4','two  spaces.mp4',"it's \"quoted\".mp4",'中文 素材（一）.mp4','$(touch pwned) `x`;&.mp4','back\\slash\\n.mp4',' lead and trail .mp4','*?[a].mp4']
    .map(name=>{const to=join(media,name);disk.copyFileSync(base,to);return to;});
  const cep={fs:realFs,process:{isRunning:()=>({err:0,data:true}),terminate(){},
    createProcess:(file,...args)=>({err:0,data:spawn(file,args,{stdio:'ignore'}).pid})}};
  const R=require('../plugin/workbench-runner.js');
  const sizes=await R.probeSizes(cep,{engine:join(engine,'timesync')},work,script,[...odd,turned,upside,cover,junk,join(media,'gone.mp4')]);
  assert.deepEqual(sizes,Object.fromEntries([...odd.map(f=>[f,[384,216]]),[turned,[216,384]],[upside,[384,216]]]));
  assert.deepEqual(disk.readdirSync(work),[]);
  assert(!disk.existsSync('pwned')&&!disk.existsSync(join(media,'pwned')));
});

test('real script: four at once at most, a hanging file is given up on, the list removed means stop',async t=>{
  const dir=temporary(t), fake=join(dir,'ffprobe'), list=join(dir,'list'), out=join(dir,'out');
  // Stands in for ffprobe: notes how many run at once, hangs on "hang", removes the list on "quit".
  disk.writeFileSync(fake,`#!/bin/bash
file=\${!#}; dir='${dir}'
: > "$dir/run.$$"; ls "$dir"/run.* | wc -l >> "$dir/peak"
case "$file" in *hang*) rm "$dir/run.$$"; exec sleep 30;; *quit*) rm "$dir/list";; esac
sleep 0.2; rm "$dir/run.$$"
printf 'width=10\\nheight=20\\n'
`,{mode:0o755});
  const run=(names,...limits)=>{disk.writeFileSync(list,names.join('\n'));tool('/bin/bash',script,fake,list,out,...limits);};
  const start=Date.now();
  run(['/a','/hang','/c','/d','/e','/f','/g','/h','/i'],'1','60');        // no newline after the last line
  assert(Date.now()-start<10000);
  assert.deepEqual(disk.readFileSync(out,'utf8').trim().split('\n').sort(),
    ['1 10 20','3 10 20','4 10 20','5 10 20','6 10 20','7 10 20','8 10 20','9 10 20','end']);
  assert(Math.max(...disk.readFileSync(join(dir,'peak'),'utf8').trim().split('\n').map(Number))<=4);
  disk.rmSync(out);disk.rmSync(join(dir,'peak'),{force:true});
  run(['/a'],'1','0');assert.equal(disk.readFileSync(out,'utf8'),'end\n');   // the time for the whole step is used up
  disk.rmSync(out);disk.rmSync(join(dir,'peak'),{force:true});
  run(['/quit','/b','/c','/d','/e'],'5','60');
  assert.deepEqual(disk.readdirSync(dir).sort(),['ffprobe','peak']);
});

// ExtendScript reads `a ? b : c ? d : e` from the left, unlike every browser and Node.
function chained(source) {
  const bare=source.replace(/\/\/.*|\/\*[\s\S]*?\*\/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|(?<=(?:[(,=:\[!&|?{};]|\breturn)\s*)\/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^\/\\\n*[])+\/[gim]*/g,'""');
  const found=[], seen=[0];
  for(const [at,c] of [...bare].entries()) {
    if('([{'.includes(c))seen.push(0);
    else if(')]}'.includes(c))seen.pop();
    else if(c===','||c===';')seen[seen.length-1]=0;
    else if(c==='?'&&++seen[seen.length-1]===2)found.push(bare.slice(at-40,at+20));
  }
  return found;
}

test('no unparenthesised chained conditional in the restore code of host.jsx',()=>{
  assert.equal(chained('var kind = !full ? "check" : restored ? "again" : "auto", x = 1;').length,1);
  assert.equal(chained('var a = x ? "?" : (y ? /\\?(?:a)/.test(z) : 2), b = q ? 1 : 2; // ? ?').length,0);
  const host=read('host.jsx'), from=host.indexOf('// Restore picture size after proxies');
  const shared=host.slice(host.indexOf('function tsWorkspaceWhere'),host.indexOf('// Importing XML registers footage anew'));
  assert(from>0&&shared.includes('tsWorkspacePut'));
  assert.deepEqual(chained(host.slice(from)),[]);assert.deepEqual(chained(shared),[]);
});

test('the section exists only inside Premiere',async()=>{
  assert.match(read('index.html'),/<details id="restore-scale" class="card" hidden>/);
  for(const [hostId,hidden] of [[undefined,false],['app',true],['resolve',true]]) {
    const pr=premiere();pr.open([[]]);
    const ui=await panel(pr,{hostId});
    assert.equal(ui.$('restore-scale').hidden,hidden,hostId);
    assert.equal(!!ui.$('restore-check').onclick,!hidden);
  }
});
