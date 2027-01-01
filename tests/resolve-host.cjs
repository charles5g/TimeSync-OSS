const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {createHost,frameTimecode,timecodeFrames}=require('../resolve/host-resolve');
const selfcheck=require('../resolve/selfcheck');
const XML=require('../resolve/timeline-xml');

function fixture(t,{fps='29.97',mediaFPS=fps,badImport,badReuse,badSection=false,missing=false,ignoreMediaImport=false,
  marks={video:{},audio:{}},ignoreColor=false,ignoreJump=false,ignoreDelete=false,wavBins=[]}={}) {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'resolve-host-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const mediaFile=path.join(dir,'A & B.mov');
  fs.writeFileSync(mediaFile,'synthetic');
  const wavFiles=wavBins.flatMap((count,bin)=>Array.from({length:count},(_,i)=>path.join(dir,'Recorder-'+bin+'-'+i+'.wav')));
  for (const file of wavFiles) fs.writeFileSync(file,'synthetic');
  const imports=[], writes=[];
  let serial=0,active,selected=[],drop=fps==='29.97';
  const base=Math.round(Number(fps));
  const sourceBase=Math.round(Number(mediaFPS)), sourceNtsc=sourceBase!==Number(mediaFPS);
  const sourceFPS=sourceNtsc?sourceBase*1000/1001:sourceBase;
  const startTC=mediaFPS==='29.97'?'01:02:03;04':'01:02:03:04';
  const sourceOrigin=timecodeFrames(startTC,sourceBase);
  const origin=drop?107892:base*3600;
  const step=(base!==Number(fps)?254270016000n:254016000000n)/BigInt(base);
  const tick=n=>String(BigInt(n)*step);
  function sequence(name,data,end,marks={}) {
    let playhead=0;
    const id='sequence-'+ ++serial;
    const tracks={video:[],audio:[]}, byXmlId=new Map();
    for (const kind of ['video','audio']) for (const [i,items] of (data[kind]||[]).entries()) {
      tracks[kind][i]=items.map(({start,end,source,enabled=true,media=originalMedia,node})=>{
        // Resolve imports the clip with no colour even when its XML has Mango.
        let color='';
        const clipId='clip-'+ ++serial;
        const item={
          GetUniqueId:async()=>clipId,GetName:async()=>'Clip',GetStart:async()=>origin+start,GetEnd:async()=>origin+end,
          GetSourceStartFrame:async()=>source-1,GetSourceEndFrame:async()=>source+end-start-2,
          GetSourceStartTime:async()=>(sourceOrigin+source-0.000001)/sourceFPS,
          GetSourceEndTime:async()=>(sourceOrigin+source+Math.round((end-start)*(sourceFPS/(Number(254016000000n)/Number(step))))-1.000001)/sourceFPS,
          GetMediaPoolItem:async()=>media,
          GetLinkedItems:async()=>node?.children.filter(n=>n.tag==='link')
            .map(link=>byXmlId.get(XML.value(link,'linkclipref'))).filter(Boolean)||[],
          GetSourceAudioChannelMapping:async()=>JSON.stringify({track_mapping:{1:{
            channel_idx:[Number(XML.value(XML.child(node,'sourcetrack'),'trackindex'))]
          }}}),
          GetClipEnabled:async()=>enabled,GetClipColor:async()=>color,
          SetClipColor:async value=>{if (!ignoreColor) color=value;return null;}
        };
        if (node) byXmlId.set(node.attrs.id,item);
        return item;
      });
    }
    const poolItem={GetUniqueId:async()=>id+'-pool',GetClipProperty:async()=>''};
    return {GetUniqueId:async()=>id,GetName:async()=>name,GetMediaPoolItem:async()=>poolItem,
      SetName:async value=>{if (!/[:/]/.test(value)) name=value;return null;},
      GetStartFrame:async()=>origin,GetEndFrame:async()=>origin+end,
      GetSetting:async key=>({timelineFrameRate:fps,timelineResolutionWidth:'1920',timelineResolutionHeight:'1080'})[key],
      GetStartTimecode:async()=>frameTimecode(origin,base,drop),GetCurrentTimecode:async()=>frameTimecode(playhead,base,drop),
      SetCurrentTimecode:async code=>{if (!ignoreJump) playhead=timecodeFrames(code,base);return null;},
      GetMarkInOut:async()=>marks,GetSelectedClips:async()=>selected,
      GetTrackCount:async kind=>tracks[kind].length,GetItemListInTrack:async(kind,index)=>tracks[kind][index-1],
      GetTrackSubType:async()=>'mono',
      GetIsTrackEnabled:async kind=>kind==='video'};
  }
  const medium=(id,file,status='Online')=>{
    const wav=file.endsWith('.wav');
    return {GetUniqueId:async()=>id,
      GetClipProperty:async key=>({'File Path':file,'Online Status':status,FPS:mediaFPS,'Start TC':startTC,
        Type:wav?'音频':'视频 + 音频','Video Codec':wav?'':'H.264 Baseline L1.2','Audio Codec':wav?'Linear PCM':'AAC'})[key]};
  };
  const originalMedia=medium('media-1',mediaFile);
  const wavItems=wavFiles.map((file,i)=>medium('wav-'+i,file));
  const original=sequence('原时间线',{video:[[{start:2,end:1000002,source:3}]],
    audio:[[{start:2,end:1000002,source:3,enabled:false}],...wavItems.map(media=>[{start:2,end:1000002,source:3,media}])]},
    1500000,marks);
  active=original;
  const all=[original];
  function folder(name) {
    const id='folder-'+ ++serial, subs=[], clips=[];
    return {id,subs,clips,GetUniqueId:async()=>id,GetName:async()=>name,GetClipList:async()=>clips,GetSubFolderList:async()=>subs};
  }
  const root=folder('Root');
  const sourceFolder=folder('素材箱');
  if (!missing) sourceFolder.clips.push(originalMedia);
  root.subs.push(sourceFolder);
  let first=0;
  const wavFolders=wavBins.map((count,i)=>{
    const bin=folder('录音 '+i);
    if (!missing) bin.clips.push(...wavItems.slice(first,first+count));
    first+=count;
    root.subs.push(bin);
    return bin;
  });
  function remove(items,folder=root) {
    for (let i=folder.clips.length-1;i>=0;i--) if (items.includes(folder.clips[i])) folder.clips.splice(i,1);
    for (const child of folder.subs) remove(items,child);
  }
  let home=root;
  const pool={GetRootFolder:async()=>root,GetCurrentFolder:async()=>home,
    AddSubFolder:async(parent,name)=>{const child=folder(name);parent.subs.push(child);return child;},
    SetCurrentFolder:async folder=>{home=folder;return null;},
    async ImportMedia(files) {
      writes.push(['media',...files]);
      if (!ignoreMediaImport) for (const file of files) home.clips.push(medium('new-'+ ++serial,file));
      return null;
    },
    async DeleteClips(items) {
      writes.push(['delete media',...await Promise.all(items.map(item=>item.GetUniqueId()))]);
      remove(items);
      return null;
    },
    async MoveClips(items,folder) {
      remove(items);
      folder.clips.push(...items);
      return null;
    },
    async DeleteTimelines(sequences) {
      writes.push(['delete',...await Promise.all(sequences.map(sequence=>sequence.GetUniqueId()))]);
      if (!ignoreDelete) for (const sequence of sequences) {
        all.splice(all.indexOf(sequence),1);
        remove([await sequence.GetMediaPoolItem()]);
        if (active===sequence) active=original;
      }
      return null;
    },
    async ImportTimelineFromFile(file,options) {
      const text=fs.readFileSync(file,'utf8');
      const document=XML.parse(text), xml=document.sequences[0];
      const sourceFile=document.files.values().next().value, tc=XML.child(sourceFile,'timecode'), tcRate=XML.child(tc,'rate');
      imports.push({file,options,tc,home,text});
      writes.push(['import',options.importSourceClips]);
      if (badImport==='null') return null;
      if (/[:/]/.test(options.timelineName)||
          sourceFile.children.indexOf(tc)>sourceFile.children.indexOf(XML.child(sourceFile,'media'))||
          XML.value(tc,'string')!==startTC||XML.value(tcRate,'timebase')!==String(sourceBase)||
          XML.value(tcRate,'ntsc')!==(sourceNtsc?'TRUE':'FALSE')||XML.value(tc,'displayformat')!==(startTC.includes(';')?'DF':'NDF')) return null;
      const selected=new Map(),sourceBins=options.sourceClipsFolders||[];
      let reuse=false;
      async function choose(file) {
        if (selected.has(file)) return selected.get(file);
        let candidate,owner;
        for (const bin of sourceBins) {
          for (const item of bin.clips) if (await item.GetClipProperty('File Path')===file) {candidate=item;owner=bin;break;}
          if (candidate) break;
        }
        const originalCamera=candidate===originalMedia;
        reuse||=originalCamera;
        if ((file.endsWith('.wav')&&!options.importSourceClips)||(originalCamera&&badReuse==='offline'))
          candidate=medium(await candidate?.GetUniqueId()||'offline',file,'Offline');
        else if (!candidate||file.endsWith('.wav')&&owner!==home||(originalCamera&&badReuse==='duplicate')||
                 (badSection&&options.timelineName==='分段')) {
          candidate=medium('copy-'+ ++serial,file);
          home.clips.push(candidate);
        }
        selected.set(file,candidate);
        return candidate;
      }
      const data={};
      for (const kind of ['video','audio']) {
        data[kind]=XML.tracks(xml,kind).map(()=>[]);
        for (const clip of XML.clips(document,xml,kind))
          data[kind][clip.track-1].push({...clip,source:Math.round(clip.source*sourceFPS*Number(step)/254016000000),media:await choose(clip.path)});
      }
      if (badImport==='wrong-start') data.video[0][0].start++;
      if (badImport==='wrong-source') data.video[0][0].source++;
      if (badImport==='wrong-track') data.video.unshift([]);
      if (badImport==='wrong-count') data.video[0].pop();
      const made=sequence(options.timelineName,data,Number(XML.value(xml,'duration')));
      home.clips.push(await made.GetMediaPoolItem());
      all.push(made);
      active=made;
      return reuse&&badReuse==='null-after-create'?null:made;
    }};
  const project={GetUniqueId:async()=>'test-project',GetName:async()=>'Test project',GetCurrentTimeline:async()=>active,
    SetCurrentTimeline:async sequence=>{active=sequence;home=root;return null;},GetTimelineCount:async()=>all.length,
    GetTimelineByIndex:async i=>all[i-1],GetMediaPool:async()=>pool};
  const resolve={GetProjectManager:async()=>({
    GetCurrentProject:async()=>project,
    CreateProject:async()=>{all.length=0;active=null;return project;}
  }),GetVersionString:async()=>'21.1'};
  const host=createHost(async()=>resolve);
  const call=async(name,...args)=>JSON.parse(await host.dispatch(name+'('+args.map(arg=>JSON.stringify(arg)).join(',')+')'));
  const xmlRate='<rate><timebase>'+base+'</timebase><ntsc>'+(base!==Number(fps)?'TRUE':'FALSE')+'</ntsc></rate>';
  const ticket='1700000000000-abcdef', file=path.join(dir,'TimeSync-sync-'+ticket+'.xml');
  const media=XML.escape(pathToFileURL(mediaFile).href.replace('file:///','file://localhost/'));
  fs.writeFileSync(file,'<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE xmeml><xmeml><project><children>'+
    '<sequence id="s"><name>TimeSync-同步 '+ticket+'</name><duration>45</duration>'+xmlRate+
    '<media><video><track><clipitem id="c"><name>Clip</name><start>5</start><end>45</end><in>4</in><out>44</out>'+
    '<file id="f"><pathurl>'+media+'</pathurl><timecode><string>00:00:00:00</string></timecode><media><audio/></media></file>'+
    '<labels><label2>Mango</label2></labels></clipitem></track></video>'+
    '<audio><track><clipitem id="a"><start>5</start><end>45</end><in>4</in><out>44</out><file id="f"/></clipitem></track>'+
    wavFiles.map((file,i)=>'<track><clipitem id="w'+i+'"><start>5</start><end>45</end><in>4</in><out>44</out>'+
      '<file id="wf'+i+'"><pathurl>'+XML.escape(pathToFileURL(file).href)+'</pathurl><media><audio/></media></file></clipitem></track>').join('')+
    '</audio>'+
    '</media></sequence></children></project></xmeml>');
  const doc='test-project', projectPath='resolve-project://'+doc;
  return {call,host,file,original,project,resolve,imports,writes,root,pool,sourceFolder,originalMedia,wavFiles,wavItems,wavFolders,
    doc,projectPath,tick,mediaFile,select:value=>{selected=value;}};
}

test('selfcheck reports missing native XML colour and only requires explicit colouring',async t=>{
  for (const ignoreColor of [false,true]) {
    const {resolve}=fixture(t,{fps:'24',ignoreColor});
    const report=await selfcheck(resolve);
    assert.equal(report.XML颜色保留,false);
    assert.deepEqual(report.轨道.flatMap(track=>track.片段.map(clip=>clip.原始颜色)),['','','']);
    assert.equal(report.位置和轨道保留,true);
    assert.equal(report.声道保留,true);
    assert.equal(report.音画连结保留,true);
    assert.equal(report.标色成功,!ignoreColor);
    assert.equal(report.ok,!ignoreColor);
  }
});

for (const fps of ['23.976','25','29.97','59.94']) test('reads exact frame ticks at '+fps,async t=>{
  const f=fixture(t,{fps});
  const snapshot=await f.call('timeSyncWorkbenchReadV3','timeline');
  assert.equal(snapshot.ok,true,JSON.stringify(snapshot));
  const step={'23.976':10594584000n,'25':10160640000n,'29.97':8475667200n,'59.94':4237833600n}[fps];
  assert.equal(snapshot.range.timebase,String(step));
  assert.equal(snapshot.items[0].end,String(1000002n*step));
  assert.equal(snapshot.items[0].inPoint,String(3n*step));
  assert.equal(snapshot.items[0].outPoint,String(1000003n*step));
  assert.equal(snapshot.range.inPoint,'0');
  assert.equal(snapshot.range.outPoint,String(1500000n*step));
  assert.equal(snapshot.range.playhead,'0');
  assert.equal(snapshot.items[1].trackMuted,true);
  assert.equal(snapshot.items[1].disabled,true);
  assert.equal(snapshot.items[0].status,'pending');
  f.select(await f.original.GetItemListInTrack('video',1));
  assert.deepEqual(await f.call('timeSyncWorkspaceSelectedVideo'),{ok:true,id:snapshot.items[0].id,sequenceId:snapshot.sequenceId});
});

for (const badImport of ['null','wrong-start','wrong-source','wrong-track','wrong-count']) test('rejects import with '+badImport,async t=>{
  const f=fixture(t,{badImport});
  const result=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
  assert.equal(result.code,'IMPORT_UNVERIFIED');
  assert.equal(await f.project.GetCurrentTimeline(),f.original);
  const retry=await f.call('timeSyncFolderImportStatus',f.projectPath,f.doc,f.file,0);
  assert.deepEqual(retry,result);
  assert.equal(f.imports.length,1);
  assert.equal(fs.existsSync(f.imports[0].file),false);
});

test('imports into a new timeline, verifies Orange, jumps and cuts without changing the original',async t=>{
  const f=fixture(t);
  const before=await f.call('timeSyncWorkbenchReadV3','timeline');
  assert.equal((await f.call('timeSyncWorkspaceImportHere','timeline',f.projectPath,f.doc,before.sequenceId,'invalid',f.file,0)).code,'STALE');
  assert.equal(f.imports.length,0);
  const report=await f.call('timeSyncWorkspaceImportHere','timeline',f.projectPath,f.doc,before.sequenceId,before.stamp,f.file,0);
  assert.equal(report.opened,true,JSON.stringify(report));
  const main=await f.project.GetCurrentTimeline();
  assert.equal(f.imports[0].options.importSourceClips,true);
  assert.deepEqual(f.imports[0].options.sourceClipsFolders,[f.sourceFolder]);
  assert.equal(await (await main.GetItemListInTrack('video',1))[0].GetMediaPoolItem(),f.originalMedia);
  assert.deepEqual(await f.call('timeSyncWorkspaceKeepMedia',f.projectPath,f.doc,before.sequenceId,report.bin),{ok:true,problems:[]});
  assert.equal(await (await main.GetItemListInTrack('video',1))[0].GetClipColor(),'Orange');
  assert.deepEqual(await f.call('timeSyncWorkspaceJump',f.projectPath,f.doc,report.sequenceId,f.tick(6)),{ok:true});
  assert.equal((await f.call('timeSyncWorkspacePlayhead',f.projectPath,f.doc)).tick,f.tick(6));
  assert.deepEqual(await f.call('timeSyncWorkspaceLocateClip',f.projectPath,f.doc,report.sequenceId,f.tick(5),f.mediaFile),{ok:true,selected:false});
  assert.equal((await f.call('timeSyncWorkspaceLocateClip',f.projectPath,f.doc,report.sequenceId,f.tick(5),f.file)).code,'NO_CLIP');
  const cut=await f.call('timeSyncWorkspaceSections',f.projectPath,f.doc,report.sequenceId,
    [{id:'',name:'01 11/28 下午 16:01–16:03',start:f.tick(10),end:f.tick(30)}],[],'');
  assert.deepEqual(cut.problems,[],JSON.stringify(cut));
  assert.equal(f.imports[1].options.importSourceClips,true);
  assert.equal(f.imports[1].options.timelineName,'01 11-28 下午 16.01–16.03');
  assert.deepEqual(f.imports[1].options.sourceClipsFolders,[f.sourceFolder]);
  assert.equal(await f.project.GetCurrentTimeline(),main);
  await f.call('timeSyncWorkspaceOpenResult',f.projectPath,f.doc,cut.ids[0]);
  const section=await f.call('timeSyncWorkbenchReadV3','timeline');
  assert.deepEqual([section.items[0].start,section.items[0].end,section.items[0].inPoint],[f.tick(0),f.tick(20),f.tick(9)]);
  const renamed=await f.call('timeSyncWorkspaceSections',f.projectPath,f.doc,report.sequenceId,
    [{id:cut.ids[0],name:'01 17:00/17:10'}],[],cut.binId);
  assert.deepEqual(renamed.problems,[]);
  assert.equal(await (await f.project.GetCurrentTimeline()).GetName(),'01 17.00-17.10');
  assert.equal(await (await (await f.project.GetCurrentTimeline()).GetItemListInTrack('video',1))[0].GetClipColor(),'Orange');
  assert.equal(await (await (await f.project.GetCurrentTimeline()).GetItemListInTrack('video',1))[0].GetMediaPoolItem(),f.originalMedia);
  assert.equal((await f.call('timeSyncWorkspaceTakePlace',f.projectPath,f.doc,before.sequenceId,report.sequenceId,report.bin)).code,'UNSUPPORTED');
  await f.call('timeSyncWorkspaceOpenResult',f.projectPath,f.doc,before.sequenceId);
  assert.deepEqual(await f.call('timeSyncWorkbenchReadV3','timeline'),before);
});

for (const badReuse of ['duplicate','offline','null-after-create']) test('cleans up '+badReuse+' without replacing original media',async t=>{
  const f=fixture(t,{badReuse});
  const before=await f.call('timeSyncWorkbenchReadV3','timeline');
  const report=await f.call('timeSyncWorkspaceImportHere','timeline',f.projectPath,f.doc,before.sequenceId,before.stamp,f.file,0);
  assert.equal(report.code,'IMPORT_UNVERIFIED');
  if (badReuse==='duplicate') assert.match(report.message,/未确认复用原素材/);
  assert.equal(f.imports.length,1);
  assert.equal(await f.project.GetTimelineCount(),1);
  assert.equal(await f.project.GetTimelineByIndex(1),f.original);
  assert.deepEqual(f.sourceFolder.clips,[f.originalMedia]);
  assert.equal(f.writes.some(([action])=>action==='delete media'),badReuse==='duplicate');
  assert.equal(await f.pool.GetCurrentFolder(),f.root);
});

test('does not retry if deletion of the failed timeline cannot be verified',async t=>{
  const f=fixture(t,{badReuse:'duplicate',ignoreDelete:true});
  const before=await f.call('timeSyncWorkbenchReadV3','timeline');
  const report=await f.call('timeSyncWorkspaceImportHere','timeline',f.projectPath,f.doc,before.sequenceId,before.stamp,f.file,0);
  assert.equal(report.code,'IMPORT_UNVERIFIED');
  assert.match(report.message,/清理/);
  assert.equal(f.imports.length,1);
  assert.equal(await f.project.GetCurrentTimeline(),f.original);
});

test('folder imports report no color warnings and sections reuse the newly imported pool item',async t=>{
  const f=fixture(t,{missing:true,mediaFPS:'25'});
  const report=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
  assert.equal(report.ok,true,JSON.stringify(report));
  assert.deepEqual(f.writes,[['media',f.mediaFile],['import',true]]);
  assert.equal(XML.value(f.imports[0].tc,'string'),'01:02:03:04');
  assert.equal(XML.value(XML.child(f.imports[0].tc,'rate'),'timebase'),'25');
  assert.deepEqual(await f.call('timeSyncWorkspaceKeepMedia',f.projectPath,f.doc,'',report.bin),{ok:true,problems:[]});
  const main=await f.project.GetCurrentTimeline();
  const imported=await (await main.GetItemListInTrack('video',1))[0].GetMediaPoolItem();
  const cut=await f.call('timeSyncWorkspaceSections',f.projectPath,f.doc,report.sequenceId,
    [{id:'',name:'分段',start:f.tick(10),end:f.tick(30)}],[],'');
  assert.deepEqual(cut.problems,[],JSON.stringify(cut));
  assert.equal(f.imports[1].options.importSourceClips,true);
  assert.equal(f.imports[1].options.sourceClipsFolders[0].clips[0],imported);
  await f.call('timeSyncWorkspaceOpenResult',f.projectPath,f.doc,cut.ids[0]);
  assert.equal(await (await (await f.project.GetCurrentTimeline()).GetItemListInTrack('video',1))[0].GetMediaPoolItem(),imported);
});

test('rejects a section linked to a different media pool item and cleans up the section',async t=>{
  const f=fixture(t,{badSection:true});
  const report=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
  assert.equal(report.ok,true,JSON.stringify(report));
  const main=await f.project.GetCurrentTimeline();
  const cut=await f.call('timeSyncWorkspaceSections',f.projectPath,f.doc,report.sequenceId,
    [{id:'',name:'分段',start:f.tick(10),end:f.tick(30)}],[],'');
  assert.deepEqual(cut.ids,['']);
  assert.match(cut.problems[0],/复用原素材/);
  assert.equal(await f.project.GetTimelineCount(),2);
  assert.equal(await f.project.GetCurrentTimeline(),main);
});

test('does not import a timeline when the new media is missing from the job bin readback',async t=>{
  const f=fixture(t,{missing:true,ignoreMediaImport:true});
  const report=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
  assert.equal(report.code,'IMPORT_UNVERIFIED');
  assert.match(report.message,/未确认导入素材/);
  assert.equal(f.imports.length,0);
});

test('Resolve WAV import options reproduce all four live outcomes',async t=>{
  const cases=[
    {enabled:false,current:'audio',folders:true,offline:true,copies:0,cameraReused:true,wavReused:true},
    {enabled:true,current:'audio',folders:true,offline:false,copies:0,cameraReused:true,wavReused:true},
    {enabled:true,current:'other',folders:true,offline:false,copies:1,cameraReused:true,wavReused:false},
    {enabled:true,current:'other',folders:false,offline:false,copies:2,cameraReused:false,wavReused:false}
  ];
  for (const row of cases) {
    const f=fixture(t,{wavBins:[1]});
    const prepared=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
    assert.equal(prepared.ok,true,JSON.stringify(prepared));
    const audio=f.wavFolders[0],current=row.current==='audio'?audio:f.root;
    await f.pool.SetCurrentFolder(current);
    const file=path.join(path.dirname(f.file),'prepared.xml');
    fs.writeFileSync(file,f.imports[0].text);
    const sequence=await f.pool.ImportTimelineFromFile(file,{timelineName:'Measured',
      importSourceClips:row.enabled,...(row.folders?{sourceClipsFolders:[f.sourceFolder,audio]}:{})});
    const camera=await (await sequence.GetItemListInTrack('video',1))[0].GetMediaPoolItem();
    const wav=await (await sequence.GetItemListInTrack('audio',2))[0].GetMediaPoolItem();
    assert.equal(await camera.GetUniqueId()===await f.originalMedia.GetUniqueId(),row.cameraReused);
    assert.equal(await wav.GetUniqueId()===await f.wavItems[0].GetUniqueId(),row.wavReused);
    assert.equal(await wav.GetClipProperty('Online Status')==='Offline',row.offline);
    assert.equal(current.clips.filter(item=>![...f.wavItems,f.originalMedia].includes(item)).length,row.copies+1);
  }
});

test('folder sync with new WAVs imports from the job bin with no copies',async t=>{
  const f=fixture(t,{wavBins:[1],missing:true});
  const report=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
  assert.equal(report.ok,true,JSON.stringify(report));
  const importedBin=f.imports[0].home;
  assert.equal(await importedBin.GetName(),report.bin);
  assert.deepEqual(f.imports[0].options.sourceClipsFolders,[importedBin]);
  assert.deepEqual(await Promise.all(importedBin.clips.map(clip=>clip.GetClipProperty('File Path'))),[f.mediaFile,...f.wavFiles,'']);
  assert.equal(await f.pool.GetCurrentFolder(),f.root);
});

test('folder sync omits an accepted cross-bin WAV copy from colour warnings',async t=>{
  const f=fixture(t,{wavBins:[1,2]});
  const report=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
  assert.equal(report.ok,true,JSON.stringify(report));
  const main=await f.project.GetCurrentTimeline();
  const copy=await (await main.GetItemListInTrack('audio',2))[0].GetMediaPoolItem();
  assert.notEqual(await copy.GetUniqueId(),await f.wavItems[0].GetUniqueId());
  assert.equal(await copy.GetClipProperty('File Path'),f.wavFiles[0]);
  assert.deepEqual(await f.call('timeSyncWorkspaceKeepMedia',f.projectPath,f.doc,'',report.bin),{ok:true,problems:[]});
});

test('current sync favours the bin with most WAVs and accepts minority copies without colour warnings',async t=>{
  const f=fixture(t,{wavBins:[1,2]});
  await f.pool.SetCurrentFolder(f.sourceFolder);
  const before=await f.call('timeSyncWorkbenchReadV3','timeline');
  const report=await f.call('timeSyncWorkspaceImportHere','timeline',f.projectPath,f.doc,before.sequenceId,before.stamp,f.file,0);
  assert.equal(report.ok,true,JSON.stringify(report));
  assert.equal(f.imports[0].home,f.wavFolders[1]);
  assert.deepEqual(f.sourceFolder.clips,[f.originalMedia]);
  assert.deepEqual(f.wavFolders[0].clips,[f.wavItems[0]]);
  assert.deepEqual(f.wavFolders[1].clips.slice(0,2),f.wavItems.slice(1));
  assert.equal(f.wavFolders[1].clips.length,3);
  assert.equal(await f.wavFolders[1].clips[2].GetClipProperty('File Path'),f.wavFiles[0]);
  const main=await f.project.GetCurrentTimeline();
  const job=f.root.subs.at(-1);
  assert.equal(await job.GetName(),report.bin);
  assert.deepEqual(job.clips,[await main.GetMediaPoolItem()]);
  assert.equal(await f.pool.GetCurrentFolder(),f.sourceFolder);
  assert.deepEqual(await f.call('timeSyncWorkspaceKeepMedia',f.projectPath,f.doc,before.sequenceId,report.bin),
    {ok:true,problems:[]});
  const cut=await f.call('timeSyncWorkspaceSections',f.projectPath,f.doc,report.sequenceId,
    [{id:'',name:'分段',start:f.tick(10),end:f.tick(30)}],[],'');
  assert.deepEqual(cut.problems,[],JSON.stringify(cut));
  assert.equal(f.imports[1].home,f.wavFolders[1]);
  assert.equal(f.wavFolders[1].clips.length,3);
  assert.equal(job.subs[0].clips.length,1);
  assert.equal(await f.pool.GetCurrentFolder(),f.sourceFolder);
});

test('failed WAV import removes the minority copy and preserves all original pool IDs',async t=>{
  const f=fixture(t,{wavBins:[1,2],badImport:'wrong-start'});
  const report=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
  assert.equal(report.code,'IMPORT_UNVERIFIED');
  assert.deepEqual(f.sourceFolder.clips,[f.originalMedia]);
  assert.deepEqual(f.wavFolders[0].clips,[f.wavItems[0]]);
  assert.deepEqual(f.wavFolders[1].clips,f.wavItems.slice(1));
  const removed=f.writes.find(([action])=>action==='delete media');
  assert.equal(removed.length,2);
  assert.match(removed[1],/^copy-/);
  assert.equal(await f.pool.GetCurrentFolder(),f.root);
});

test('reads each timeline mark independently',async t=>{
  const a=fixture(t,{marks:{video:{in:7}}}), b=fixture(t,{marks:{video:{out:11}}});
  const start=(await a.call('timeSyncWorkbenchReadV3','timeline')).range;
  const end=(await b.call('timeSyncWorkbenchReadV3','timeline')).range;
  assert.deepEqual([start.inPoint,start.outPoint],[a.tick(7),start.end]);
  assert.deepEqual([end.inPoint,end.outPoint],['0',b.tick(12)]);
});

test('rejects silent write failures while accepting null returns with successful readback',async t=>{
  const f=fixture(t,{ignoreColor:true,ignoreJump:true});
  const report=await f.call('timeSyncFolderImport',f.projectPath,f.doc,f.file,0);
  assert.equal(report.code,'IMPORT_UNVERIFIED');
  assert.match(report.message,/颜色/);
  const id=await f.original.GetUniqueId();
  assert.equal((await f.call('timeSyncWorkspaceJump',f.projectPath,f.doc,id,f.tick(12))).code,'JUMP_ERROR');
  assert.equal((await f.call('timeSyncWorkspaceJump',f.projectPath,f.doc,id,'0')).code,'JUMP_ERROR');
});

test('dispatch only accepts published names and JSON arguments',async()=>{
  let calls=0;
  const host=createHost(async()=>{calls++;});
  for (const script of ['timeSyncUnknown()','constructor()','timeSyncFolderTarget(); timeSyncFolderTarget()',
    'timeSyncWorkbenchReadV3(window.scope)','timeSyncFolderTarget({"x":undefined})'])
    assert.equal(JSON.parse(await host.dispatch(script)).code,'BAD_CALL');
  assert.equal(calls,0);
});

test('reads and writes timecode across drop-frame minute and ten-minute boundaries',()=>{
  assert.equal(frameTimecode(1800,30,true),'00:01:00;02');
  assert.equal(frameTimecode(17982,30,true),'00:10:00;00');
  assert.equal(frameTimecode(3600,60,true),'00:01:00;04');
  assert.equal(timecodeFrames('01:00:00;00',30),107892);
  assert.equal(timecodeFrames('00:01:00;04',60),3600);
});
