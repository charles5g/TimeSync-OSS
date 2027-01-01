const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const XML=require('./timeline-xml');
const {verifyTimeline,prepareMedia,importOne,sourceTiming,timing,poolItems,deleteNewTimelines,deleteNewMedia,setFolder}=require('./host-resolve');

module.exports=async function selfcheck(resolve) {
  const manager=await resolve.GetProjectManager();
  const name='TimeSync 自检 '+new Date().toISOString().replace(/[:.]/g,'-');
  const project=await manager.CreateProject(name);
  const id=await project?.GetUniqueId();
  if (!id||id!==await (await manager.GetCurrentProject())?.GetUniqueId()||await project.GetTimelineCount()!==0)
    throw Error('无法核对全新的达芬奇自检工程。');
  const mediaFile=path.join(__dirname,'selfcheck.mov');
  const url=XML.escape(pathToFileURL(mediaFile).href.replace('file:///','file://localhost/'));
  const rate='<rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate>';
  const source='<file id="fixture"><name>selfcheck.mov</name><pathurl>'+url+'</pathurl>'+rate+'<duration>48</duration>'+
    '<media><video><samplecharacteristics>'+rate+'<width>64</width><height>64</height></samplecharacteristics></video>'+
    '<audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics><channelcount>2</channelcount></audio></media></file>';
  const members=[['v1','video',1],['a1','audio',1],['a2','audio',2]];
  const links=members.map(([ref,kind,index])=>'<link><linkclipref>'+ref+'</linkclipref><mediatype>'+kind+
    '</mediatype><trackindex>'+index+'</trackindex><clipindex>1</clipindex>'+
    (kind==='audio'?'<groupindex>1</groupindex>':'')+'</link>').join('');
  const clip=(id,channel)=>'<clipitem id="'+id+'"'+(channel?' premiereChannelType="stereo"':'')+
    '><name>selfcheck.mov</name><enabled>TRUE</enabled><duration>48</duration>'+rate+
    '<start>6</start><end>30</end><in>4</in><out>28</out>'+
    (channel?'<file id="fixture"/><sourcetrack><mediatype>audio</mediatype><trackindex>'+channel+'</trackindex></sourcetrack>':source)+
    links+'<labels><label2>Mango</label2></labels></clipitem>';
  const audio=channel=>'<track premiereTrackType="Stereo" currentExplodedTrackIndex="'+(channel-1)+
    '" totalExplodedTrackCount="2">'+clip('a'+channel,channel)+'</track>';
  const title='TimeSync 合成音画 24 fps';
  const xml='<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4"><sequence id="selfcheck"><name>'+
    title+'</name><duration>30</duration>'+rate+'<timecode>'+rate+
    '<string>00:00:00:00</string><frame>0</frame><displayformat>NDF</displayformat></timecode>'+
    '<media><video><format><samplecharacteristics>'+rate+'<width>1920</width><height>1080</height>'+
    '</samplecharacteristics></format><track>'+clip('v1')+'</track></video>'+
    '<audio><numOutputChannels>2</numOutputChannels>'+audio(1)+audio(2)+'</audio></media></sequence></xmeml>';
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'timesync-selfcheck-'));
  const report={ok:false,工程:name,预期:{视频轨:1,音频轨:2,记录起点:6,记录终点:30,源入点:4,源声道:[1,2],颜色:'Orange',音画连结:true},轨道:[]};
  try {
    const guard=async()=>{
      if (id!==await (await manager.GetCurrentProject())?.GetUniqueId()) throw Error('自检工程已切换。');
    };
    await guard();
    const pool=await project.GetMediaPool();
    const document=XML.parse(xml);
    const root=await pool.GetRootFolder(),home=await pool.GetCurrentFolder(),before=await poolItems(root),attempt=new Set();
    let sequence;
    try {
      const media=await prepareMedia(pool,root,[mediaFile],new Map(),guard);
      ({sequence}=await importOne(project,pool,document,document.sequences[0],dir,'selfcheck',guard,media,root,attempt));
    } catch(error) {
      await deleteNewTimelines(project,pool,new Map(),new Set([title]),attempt,guard);
      await deleteNewMedia(pool,root,before,new Set([mediaFile]),guard);
      throw error;
    } finally {
      await guard();
      await setFolder(pool,home);
    }
    if (!await sequence?.GetUniqueId()||await sequence.GetName()!==title||await project.GetTimelineCount()!==1||
        await (await project.GetTimelineByIndex(1))?.GetUniqueId()!==await sequence.GetUniqueId())
      throw Error('达芬奇未确认导入合成时间线。');
    const time=await timing(sequence,false), video=[], audioItems=[];
    for (const kind of ['video','audio']) {
      const count=await sequence.GetTrackCount(kind);
      for (let track=1;track<=count;track++) {
        const row={类型:kind,轨道:track,格式:kind==='audio'?await sequence.GetTrackSubType(kind,track):'',片段:[]};
        report.轨道.push(row);
        for (const item of await sequence.GetItemListInTrack(kind,track)||[]) {
          const links=[];
          for (const link of await item.GetLinkedItems()||[]) links.push(await link.GetUniqueId());
          const original=await item.GetClipColor();
          if (id!==await (await manager.GetCurrentProject())?.GetUniqueId()) throw Error('自检工程已切换。');
          if (original!=='Orange') await item.SetClipColor('Orange');
          const mapping=kind==='audio'?await item.GetSourceAudioChannelMapping():null;
          let channels=[];
          if (mapping) {
            try {channels=Object.values(JSON.parse(mapping).track_mapping||{}).flatMap(track=>track.channel_idx||[]);}
            catch (error) {channels=[];}
          }
          const sourceTime=await sourceTiming(item,await item.GetMediaPoolItem(),time);
          const data={ID:await item.GetUniqueId(),起点:await item.GetStart()-time.origin,终点:await item.GetEnd()-time.origin,
            源入点:sourceTime.start,源声道:channels,映射:mapping,原始颜色:original,标色后:await item.GetClipColor(),连结:links};
          row.片段.push(data);
          (kind==='video'?video:audioItems).push(data);
        }
      }
    }
    try {await verifyTimeline(sequence,document,document.sequences[0]);report.位置和轨道保留=true;}
    catch (error) {report.位置和轨道保留=false;report.核对错误=error.message;}
    report.声道保留=audioItems.length===2&&audioItems.every((item,index)=>item.源声道.length===1&&item.源声道[0]===index+1);
    report.XML颜色保留=[...video,...audioItems].length>0&&[...video,...audioItems].every(item=>item.原始颜色==='Orange');
    report.标色成功=[...video,...audioItems].length>0&&[...video,...audioItems].every(item=>item.标色后==='Orange');
    report.音画连结保留=video.length===1&&audioItems.length===2&&audioItems.every(item=>video[0].连结.includes(item.ID));
    report.ok=report.位置和轨道保留&&report.声道保留&&report.标色成功&&report.音画连结保留;
    return report;
  } finally {fs.rmSync(dir,{recursive:true,force:true});}
};
