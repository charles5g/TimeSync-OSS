const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {EventEmitter}=require('node:events');

test('preload exposes synchronous CEP results and resolves a native dropped file',async()=>{
  const exposed={}, nativeFile={};
  const electron={
    contextBridge:{exposeInMainWorld:(key,value)=>{exposed[key]=value;}},
    ipcRenderer:{
      sendSync(channel,name,args) {
        assert.equal(channel,'timesync:cep');
        if (name==='stat') return args[0]==='/media'?{err:0,data:{directory:true,file:false}}:{err:3};
        if (name==='readFile') return {err:0,data:'sample'};
        if (name==='isRunning') return {err:0,data:false};
        assert.fail('Unexpected sync call '+name);
      },
      async invoke(channel,script) {
        assert.equal(channel,'timesync:host');
        assert.equal(script,'timeSyncFolderTarget()');
        return '{"ok":true}';
      }
    },
    webUtils:{getPathForFile(file) {
      if (file!==nativeFile) throw Error('Not a native file');
      return '/media';
    }}
  };
  vm.runInNewContext(fs.readFileSync(require.resolve('../resolve/preload'),'utf8'),{require:name=>{
    assert.equal(name,'electron');
    return electron;
  }});
  assert.equal(exposed.TimeSyncHost.id,'resolve');
  assert.equal(exposed.cep.fs.stat('/media').data.isDirectory(),true);
  assert.equal(exposed.cep.fs.stat('/media').data.isFile(),false);
  assert.equal(exposed.cep.fs.stat('/absent').err,3);
  assert.equal(exposed.cep.fs.readFile('/media/sample').data,'sample');
  assert.equal(exposed.cep.process.isRunning(2).data,false);
  assert.equal(exposed.cep.fs.getPathForFile(nativeFile),'/media');
  assert.equal(exposed.cep.fs.getPathForFile({}),'');
  assert.equal(await new Promise(done=>exposed.__adobe_cep__.evalScript('timeSyncFolderTarget()',done)),'{"ok":true}');
});

test('main only spawns the fixed engine from its own renderer',async()=>{
  const filename=require.resolve('../resolve/main'), dir=path.dirname(filename);
  const engine='/Library/Application Support/TimeSync/engine/timesync';
  let handle,window,preferences,spawned;
  const initializers=[];
  const electron={
    app:{getPath:()=>'/fixture',whenReady:()=>({then:work=>initializers.push(work)}),on:()=>{}},
    BrowserWindow:class {
      constructor(options) {
        preferences=options.webPreferences;
        this.webContents={setWindowOpenHandler:()=>{},on:()=>{}};
        window=this;
      }
      loadFile() {}
    },
    ipcMain:{on:(channel,fn)=>{if (channel==='timesync:cep') handle=fn;},handle:()=>{}},
    Menu:{setApplicationMenu:()=>{},buildFromTemplate:()=>{}}
  };
  const modules={
    [path.join(dir,'ui/process-diagnostics')]:{
      capture:()=>({env:{},finish:(exit,signal)=>({exit,signal})}),
      remember:(table,id,result)=>table.set(id,result)
    },
    electron,
    'node:fs':{constants:fs.constants,accessSync:file=>assert.equal(file,engine)},
    'node:child_process':{spawn:(file,args,options)=>{
      spawned={file,args:[...args],shell:options.shell};
      spawned.child=new EventEmitter();
      return spawned.child;
    }},
    './WorkflowIntegration.node':{},
    './selfcheck':()=>{},
    './host-resolve':{createHost:()=>({})}
  };
  vm.runInNewContext(fs.readFileSync(filename,'utf8'),{__dirname:dir,require:name=>modules[name]||require(name)});
  await initializers[0]();
  assert.equal(preferences.sandbox,true);
  assert.equal(preferences.contextIsolation,true);
  assert.equal(preferences.nodeIntegration,false);
  const event={sender:window.webContents,senderFrame:{url:pathToFileURL(path.join(dir,'ui/index.html')).href}};
  handle(event,'createProcess',['/bin/sh','scan']);
  assert.equal(event.returnValue.err,2);
  handle(event,'createProcess',[engine,'arbitrary']);
  assert.equal(event.returnValue.err,2);
  const outside={...event,senderFrame:{url:'https://example.invalid/'}};
  handle(outside,'createProcess',[engine,'scan']);
  assert.equal(outside.returnValue.err,2);
  assert.equal(spawned,undefined);
  handle(event,'createProcess',[engine,'sync','plan with spaces.json','output.xml','--mode','chapters']);
  assert.equal(event.returnValue.err,0);
  const {child,...request}=spawned;
  const id=event.returnValue.data;
  child.emit('exit',null,9);
  handle(event,'processResult',[id]);
  assert.equal(event.returnValue.data.signal,9);
  assert.deepEqual(request,{file:engine,args:['sync','plan with spaces.json','output.xml','--mode','chapters'],shell:false});
});
