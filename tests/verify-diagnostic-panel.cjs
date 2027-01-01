const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const diagnostic=require('../plugin/diagnostic-export');
const nodes={};
function el(id){return nodes[id] ||= {classList:{add(){},remove(){}},value:'',hidden:true,dataset:{},style:{setProperty(){}},replaceChildren(){},appendChild(){},setAttribute(){},removeAttribute(){}};}
let saved,exists=false;
const context={document:{getElementById:el,querySelectorAll:()=>[],querySelector:el,createElement:()=>({})},setTimeout,clearTimeout,setInterval,clearInterval,window:{
 TimeSyncDiagnostic:diagnostic,TimeSyncWorkbench:{userError:(message,diagnostic)=>({message,diagnostic}),panelError:x=>x.message},TimeSyncRunner:{executable:()=>false,safePath:p=>typeof p==='string'&&p.startsWith('/')},
 cep:{fs:{showOpenDialog:()=>({err:0,data:['/tmp']}),stat:()=>({err:exists?0:1}),readFile:()=>({data:'<key>ProductVersion</key><string>15.2</string>'}),writeFile:(path,data,encoding)=>{saved={path,data,encoding};return {err:0};}}},
 __adobe_cep__:{getHostEnvironment:()=>JSON.stringify({appVersion:'25.1'}),getSystemPath:()=>'/tmp'},localStorage:{getItem:()=>null}
}};
vm.runInNewContext(fs.readFileSync('plugin/workbench-panel.js','utf8'),context);
el('export-diagnostic').onclick();
assert.equal(saved.path,'/tmp/TimeSync-diagnostic.zip');assert.equal(saved.encoding,'Base64');
assert.match(Buffer.from(saved.data,'base64').toString('utf8'),/unavailable_or_unknown/);
saved=null;exists=true;el('export-diagnostic').onclick();assert.equal(saved,null);
assert.match(el('diagnostic-status').textContent,/已有/);
console.log('Diagnostic panel export without engine and existing-file protection: PASS');
