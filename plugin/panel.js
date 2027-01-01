(() => {
'use strict';
if(window.TimeSyncHost?.id==='app'||!window.__adobe_cep__||!window.cep?.fs)return;
const {userError,panelError}=window.TimeSyncWorkbench;
const bridge=window.__adobe_cep__, fs=window.cep.fs;
const el=id=>document.getElementById(id);
const statusLine=el('status');
const base=decodeURI(bridge.getSystemPath('extension')).replace(/^file:\/\//,'');
const config=fs.readFile(base+'/default.txt');
el('folder').value=config.err?'':config.data.trim();
const host=expr=>new Promise(resolve=>bridge.evalScript(expr,resolve));
async function run(send,task=el('task').value) {
  const audit=task==='audit';
  const dir=el('folder').value.trim().replace(/\/$/,'');
  el('send').disabled=el('check').disabled=true;
  try {
    if (!dir.startsWith('/')||dir.includes('/../')) throw userError('请填写本地任务目录');
    const file=fs.readFile(dir+(audit?'/audit.json':'/job.json'));
    if(file.err) throw userError('未找到所选任务');
    const job=JSON.parse(file.data);
    if(!/^[A-Za-z0-9_-]{1,40}$/.test(job.id)||job.version!==1) throw userError('任务格式错误');
    if ((job.suffix||'')!==(audit?'-Audit':'')) throw userError('序列标识不符');
    statusLine.textContent='正在核对目标工程与同步序列…';
    const stamp=String(Date.now());
    const args=[dir,job.id,send,stamp,audit].map(x=>JSON.stringify(x)).join(',');
    const reply=await host('timeSyncRun('+args+')');
    if(!reply.startsWith('OK\t')) {
      let detail;
      try { detail=JSON.parse(reply).diagnostic; } catch(e) {}
      throw userError('无法完成工程核对，请确认工程、序列和任务文件。',detail||{code:'LEGACY_ERROR'});
    }
    const lines=reply.trim().split('\n');
    const receipt={id:job.id,stamp,header:lines.shift().split('\t'),clips:lines.map(line=>line.split('\t'))};
    if(fs.writeFile(dir+'/receipt-'+stamp+'.json',JSON.stringify(receipt,null,2)).err) throw userError('写入回执失败');
    const expected=new Map(job.assets.map(a=>[dir+'/'+a.file,a]));
    if(receipt.header[2]!=='TimeSync-'+job.id+(job.suffix||'')||receipt.header[4]!=='4237833600'
      ||receipt.clips.length!==expected.size) throw userError('序列名称、片段数或帧率不一致，请查看回执');
    for (const row of receipt.clips) {
      const asset=expected.get(row[8]), ticks=4237833600;
      if(!asset||row[9]!=='false'||Number(row[4])!==ticks*(asset.timeline||0)||Number(row[5])!==0||
         Number(row[6])!==ticks*((asset.timeline||0)+(asset.frames||job.frames))||
         (asset.track!==undefined&&Number(row[1])!==asset.track)) throw userError('媒体或时间线有差异，请查看回执 '+stamp);
      expected.delete(row[8]);
    }
    statusLine.textContent='已回读 '+receipt.clips.length+' 个片段 · '+receipt.header[2]+'\n'+receipt.header[3]+'\n回执 '+stamp;
  } catch(error) { statusLine.textContent=panelError(error); }
  finally { el('send').disabled=el('check').disabled=false; }
}
el('send').onclick=()=>run(true);
el('check').onclick=()=>run(false);
host('app.version+" · "+app.project.name').then(x=>statusLine.textContent=x);

})();
