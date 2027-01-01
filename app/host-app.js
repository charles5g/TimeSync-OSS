'use strict';

const fs = require('node:fs');
const path = require('node:path');

const formats = ['premiere', 'resolve', 'fcp'];

function inDirectory(dir, file) {
  if (typeof file !== 'string' || !path.isAbsolute(file)) return false;
  const relative = path.relative(dir, file);
  return relative && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative);
}

function reserveOutput(movies, source, now) {
  const name = path.basename(source);
  const pad = n => String(n).padStart(2, '0');
  const date = [now.getFullYear(), pad(now.getMonth() + 1), pad(now.getDate())].join('-');
  const time = pad(now.getHours()) + pad(now.getMinutes());
  const outputRoot = path.join(movies, 'TimeSync');
  fs.mkdirSync(outputRoot, {recursive: true});
  const root = fs.realpathSync(outputRoot);
  // Keep a single filename component within the filesystem limit, including the date and suffix.
  let stem = '';
  for (const character of name) {
    if (Buffer.byteLength(stem + character) > 215) break;
    stem += character;
  }
  for (let n = 1; ; n++) {
    const directory = path.join(root, stem + ' ' + date + ' ' + time + (n === 1 ? '' : ' (' + n + ')'));
    try {
      fs.mkdirSync(directory);
      return {directory, name: stem.replace(/[.\s:：]/g, '') ? stem : 'TimeSync'};
    } catch (error) {
      if (error.code !== 'EEXIST') throw error;
    }
  }
}

function removeEmpty(directory) {
  try { fs.rmdirSync(directory); } catch {}
}

function readReceipt(job) {
  let report;
  try { report = JSON.parse(fs.readFileSync(job.report, 'utf8')); }
  catch { throw Error('没有收到有效的导出报告。'); }
  if (report?.ok === false && typeof report.error === 'string') throw Error(report.error);
  if (report?.ok !== true || !report.files || !Array.isArray(report.sections) ||
      !Number.isSafeInteger(report.clips) || report.clips < 0 || !Array.isArray(report.warnings)) {
    throw Error('导出报告格式无效。');
  }
  if (fs.lstatSync(job.directory).isSymbolicLink()) throw Error('导出目录路径无效。');
  const root = fs.realpathSync.native(job.directory);
  function verify(file, parent) {
    if (typeof file === 'string' && path.isAbsolute(file) && fs.existsSync(file)) {
      const resolved = fs.realpathSync.native(file);
      if (path.dirname(resolved) === parent && fs.statSync(resolved).isFile()) return resolved;
    }
    throw Error('导出报告中的文件缺失或路径无效。');
  }
  const files = Object.fromEntries(formats.map(key => [key, verify(report.files[key], root)]));
  if (report.sections.length !== job.sectionCount) throw Error('导出报告时段数量不匹配。');
  const sections = report.sections.map(section => {
    if (typeof section?.name !== 'string') throw Error('导出报告的时段名称无效。');
    return {name: section.name, resolve: verify(section.resolve, path.join(root, '按时段'))};
  });
  return {...report, files, sections};
}

function createHost({workDir, movies, windows = false, start, isRunning, processResult, reveal, finalCut, openFinalCut, now = () => new Date()}) {
  const target = {ok: true, path: 'timesync-app', documentId: 'timesync-app', name: 'TimeSync', windows};
  let job;
  function findJob(project, id, xml) {
    if (project !== target.path || id !== target.documentId ||
        !inDirectory(workDir, xml) || !/^TimeSync-chronology-\d+-[a-z0-9]+\.xml$/.test(path.basename(xml))) {
      throw Error('无法识别本次同步记录。');
    }
    return job?.xml === xml ? job : null;
  }
  function status(current) {
    if (!current) throw Error('没有找到本次导出记录。');
    if (isRunning(current.processId)) {
      return {ok: true, pending: true, processId: current.processId, progress: current.progress, cancel: current.cancel};
    }
    if (current.sectionsFile) fs.rmSync(current.sectionsFile, {force: true});
    try { current.result ||= readReceipt(current); }
    catch (error) {
      removeEmpty(current.directory);
      error.diagnostic = processResult?.(current.processId);
      throw error;
    }
    return {...current.result, finalCutInstalled: Boolean(finalCut())};
  }
  const handlers = {
    timeSyncFolderTarget: () => target,
    timeSyncFolderImport(project, id, xml, _count, source, sections = []) {
      const current = findJob(project, id, xml);
      if (current) return status(current);
      if (job && isRunning(job.processId)) throw Error('上一次导出仍在进行。');
      if (!inDirectory(fs.realpathSync(workDir), fs.realpathSync(xml)) || !fs.statSync(xml).isFile()) {
        throw Error('没有找到本次生成的同步 XML。');
      }
      if (typeof source !== 'string' || !path.isAbsolute(source) || !fs.statSync(source).isDirectory()) {
        throw Error('无法识别素材文件夹。');
      }
      if (!Array.isArray(sections) || sections.some((section, index) =>
        typeof section?.name !== 'string' || !section.name.trim() ||
        !Number.isSafeInteger(section.start) || !Number.isSafeInteger(section.end) ||
        section.start < 0 || section.end <= section.start ||
        (index > 0 && section.start < sections[index - 1].end))) {
        throw Error('时段名称或帧区间无效。');
      }
      const {directory, name} = reserveOutput(movies, source, now());
      const report = xml + '.export.json';
      const progress = report + '.progress.jsonl';
      const cancel = report + '.cancel.json';
      const sectionsFile = xml + '.sections.json';
      let sectionsWritten = false;
      try {
        if ([report, progress, progress + '.live', cancel].some(file => fs.existsSync(file))) {
          throw Error('导出记录已存在，请重新同步。');
        }
        if (sections.length > 1) {
          fs.writeFileSync(sectionsFile, JSON.stringify(sections), {flag: 'wx'});
          sectionsWritten = true;
        }
        const processId = start('export', xml, '--output-dir', directory, '--name', name,
          '--report', report, '--progress', progress, '--cancel', cancel,
          ...(sectionsWritten ? ['--sections', sectionsFile] : []));
        job = {xml, directory, report, progress, cancel, processId, sectionsFile: sectionsWritten ? sectionsFile : null, sectionCount: sectionsWritten ? sections.length : 0};
        return status(job);
      } catch (error) {
        if (sectionsWritten) fs.rmSync(sectionsFile, {force: true});
        removeEmpty(directory);
        throw error;
      }
    },
    timeSyncFolderImportStatus(project, id, xml) {
      return status(findJob(project, id, xml));
    },
    timeSyncAppReveal(format) {
      const file = formats.includes(format) && job?.result?.files[format];
      if (!file || !fs.existsSync(file)) throw Error('已导出的文件已移动或找不到。');
      reveal(file);
      return {ok: true};
    },
    async timeSyncAppOpenFinalCut() {
      const file = job?.result?.files.fcp;
      const application = finalCut();
      if (!application || !file || !fs.existsSync(file)) throw Error('找不到 Final Cut Pro 或已导出的文件。');
      await openFinalCut(application, file);
      return {ok: true};
    }
  };
  return {
    cleanup() { if (job && !job.result) removeEmpty(job.directory); },
    async dispatch(script) {
      try {
        const call = typeof script === 'string' && /^\s*(timeSync\w+)\(([\s\S]*)\)\s*$/.exec(script);
        if (!call || !Object.hasOwn(handlers, call[1])) {
          return JSON.stringify({ok: false, code: 'UNSUPPORTED', message: 'TimeSync 独立软件不支持此剪辑软件操作。'});
        }
        return JSON.stringify(await handlers[call[1]](...JSON.parse('[' + call[2] + ']')));
      } catch (error) {
        // System errors can include private paths. Use a localized summary for filesystem errors.
        return JSON.stringify({ok: false, code: 'APP_ERROR',
          ...(error.diagnostic?{diagnostic:error.diagnostic}:{}),
          message: error.code ? '无法访问同步或导出文件，请检查文件和目录权限。' : error.message});
      }
    }
  };
}
module.exports = {createHost, inDirectory};
