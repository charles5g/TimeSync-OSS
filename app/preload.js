const {contextBridge, ipcRenderer, webUtils} = require('electron');

const sync = (name, ...args) => ipcRenderer.sendSync('timesync:cep', name, args);
contextBridge.exposeInMainWorld('TimeSyncHost', {id:'app', name:'TimeSync'});
contextBridge.exposeInMainWorld('cep', {
  fs:{
    readFile:path=>sync('readFile',path),
    writeFile:(path,data,encoding)=>sync('writeFile',path,data,encoding),
    readdir:path=>sync('readdir',path),
    makedir:path=>sync('makedir',path),
    stat(path) {
      const result=sync('stat',path);
      if (result.err!==0) return result;
      const {directory,file}=result.data;
      return {err:0,data:{isDirectory:()=>directory,isFile:()=>file}};
    },
    showOpenDialog:(multiple,directory,title,path,types)=>sync('showOpenDialog',multiple,directory,title,path,types),
    getPathForFile(file) {
      try {
        const path=webUtils.getPathForFile(file)||'';
        return /^[a-z]:[\\/]/i.test(path)?path.replaceAll('\\','/'):path;
      }
      catch (error) {return '';}
    }
  },
  process:{
    createProcess:(...args)=>sync('createProcess',...args),
    processResult:id=>sync('processResult',id),
    isRunning:id=>sync('isRunning',id),
    terminate:id=>sync('terminate',id)
  }
});
contextBridge.exposeInMainWorld('__adobe_cep__', {
  getSystemPath:kind=>sync('getSystemPath',kind),
  getHostEnvironment:()=>JSON.stringify({appSkinInfo:{panelBackgroundColor:{color:{red:35,green:35,blue:35}}}}),
  evalScript:(script,callback)=>ipcRenderer.invoke('timesync:host',script).then(callback,()=>callback('EvalScript error.'))
});
