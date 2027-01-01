// Shared by the Electron main processes. The CEP renderer does not load this module.
const fs = require('fs');
const os = require('os');
const path = require('path');

function capture(directory) {
  const temp = fs.mkdtempSync(path.join(directory, 'timesync-diagnostic-'));
  const file = path.join(temp, 'exception.json');
  return {
    env: {...process.env, TIMESYNC_DIAGNOSTIC: file},
    finish(exit, signal, error) {
      let fields;
      try { fields = JSON.parse(fs.readFileSync(file, 'utf8')); } catch {}
      finally { try { fs.rmSync(temp, {recursive:true, force:true}); } catch {} }
      return {exception:fields?.exception,module:fields?.module,line:fields?.line,exit,
        signal:os.constants.signals[signal],
        code:error?.code==='ENOENT'?'ENGINE_NOT_FOUND':
          ['EACCES','EPERM'].includes(error?.code)?'ENGINE_NOT_EXECUTABLE':
          error?'ENGINE_START':undefined};
    }
  };
}

function remember(results, id, result) {
  results.set(id,result);
  if (results.size>32) results.delete(results.keys().next().value);
}

module.exports = {capture,remember};
