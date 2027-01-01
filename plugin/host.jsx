// app.path can point to the bundle, Contents folder or its executable.
function tsWorkspaceWavePreset() {
    try {
        var path = String(app.path || "").replace(/\\/g, "/").replace(/\/$/, "");
        var bundle = /^(.*?\.app)(?:\/.*)?$/i.exec(path);
        var suffix = "/MediaIO/systempresets/3F3F3F3F_57415645/Waveform Audio 48kHz 16-bit.epr";
        if (!path) return null;
        var roots = bundle ? [bundle[1] + "/Contents"] : [path, path + "/Contents"];
        for (var i = 0; i < roots.length; i++) {
            var candidate = new File(roots[i] + suffix);
            if (candidate.exists) return candidate;
        }
    } catch (e) {}
    return null;
}

function timeSyncRun(dir,id,shouldImport,stamp,audit) {
    try {
        if(!/^[A-Za-z0-9_-]{1,40}$/.test(id)||!/^\d+$/.test(stamp)) return "任务编号错误";
        var expected=new File(dir+"/TimeSync-"+id+".prproj");
        var name="TimeSync-"+id+(audit?"-Audit":"");
        var xml=new File(dir+"/"+name+".xml");
        function correct() {
            return app.project && app.project.path && expected.exists &&
                new File(app.project.path).fsName===expected.fsName;
        }
        if(!correct()) return "请先打开 "+expected.fsName;
        var p=app.project;
        function find() {
            var found=null;
            for(var i=0;i<p.sequences.numSequences;i++){
                var s=p.sequences[i];
                if(s.name===name){
                    if(found) throw {duplicateSequence:true};
                    found=s;
                }
            }
            return found;
        }
        var seq=find(), action="已复用";
        if(!seq && shouldImport) {
            if(!xml.exists||!correct()) return "XML 缺失或工程已切换";
            var ok=p.importFiles([xml.fsName],true,p.rootItem,false);
            seq=find();
            if(!seq) return "未找到预期序列，导入状态 "+ok+"。请检查 PR 导入提示";
            action="已导入";
        }
        if(!seq || !correct()) return "目标序列不存在或工程已切换";
        var result="", t, j, c;
        function collect(tracks,kind) {
            for(t=0;t<tracks.numTracks;t++) {
                for(j=0;j<tracks[t].clips.numItems;j++) {
                    c=tracks[t].clips[j];
                    result+=[kind,t,j,c.name,c.start.ticks,c.inPoint.ticks,c.end.ticks,c.outPoint.ticks,
                        c.projectItem.getMediaPath(),c.projectItem.isOffline(),tracks[t].isMuted(),c.disabled].join("\t")+"\n";
                }
            }
        }
        collect(seq.videoTracks,"V");
        collect(seq.audioTracks,"A");
        if(!correct()) return "工程已切换";
        p.openSequence(seq.sequenceID);
        if(action==="已导入" && correct()) p.save();
        if(!shouldImport && correct()) {
            var preset=tsWorkspaceWavePreset();
            var out=new File(dir+"/render-"+stamp+".wav");
            if(!preset||out.exists) return "预设缺失或输出冲突";
            if(typeof seq.exportAsMediaDirect!=="function") return "当前 Premiere 无法直接导出 WAV";
            action="WAV "+seq.exportAsMediaDirect(out.fsName,preset.fsName,0);
        }
        return ["OK",app.version,seq.name,action,seq.timebase,seq.sequenceID,p.path].join("\t")+"\n"+result;
    } catch(err) { return err && err.duplicateSequence ? "存在重复序列" :
        tsWorkspaceError("LEGACY_ERROR","无法核对或打开目标序列。",err); }
}

// Read-only collector for the production workbench. Time values are decimal
// strings so Premiere's absolute tick precision is not lost at long durations.
function tsWorkspaceJSON(value) {
    var keys, i, out;
    if (typeof JSON !== "undefined" && JSON.stringify) return JSON.stringify(value);
    if (value === null) return "null";
    if (typeof value === "boolean" || typeof value === "number") return String(value);
    if (typeof value === "string") return '"' + value.replace(/["\\\u0000-\u001f\u2028\u2029]/g, function (c) {
        if (c === '"' || c === "\\") return "\\" + c;
        return "\\u" + ("0000" + c.charCodeAt(0).toString(16)).slice(-4);
    }) + '"';
    out = [];
    if (Object.prototype.toString.call(value) === "[object Array]") {
        for (i = 0; i < value.length; i++) out.push(tsWorkspaceJSON(value[i]));
        return "[" + out.join(",") + "]";
    }
    for (keys in value) if (Object.prototype.hasOwnProperty.call(value, keys))
        out.push(tsWorkspaceJSON(keys) + ":" + tsWorkspaceJSON(value[keys]));
    return "{" + out.join(",") + "}";
}

function tsDiagnostic(code, err) {
    var result = {code:code};
    try {
        if (err && typeof err.number === "number" && isFinite(err.number)) result.number = err.number;
        if (err && typeof err.line === "number" && isFinite(err.line)) result.line = err.line;
    } catch (e) {}
    return result;
}
function tsWorkspaceFailure(code, message, err) {
    return {ok:false, code:code, message:message, publicMessage:message, diagnostic:tsDiagnostic(code, err)};
}

function tsWorkspaceError(code, message, err) {
    return tsWorkspaceJSON(tsWorkspaceFailure(code, message, err));
}

function tsWorkspaceTicks(input) {
    var candidate = input && input.ticks !== undefined ? input.ticks : input;
    var text = candidate === null || candidate === undefined ? "" : String(candidate);
    return /^-?\d+$/.test(text) ? text : "";
}

function tsWorkspaceSequencePoint(sequence, timeMethod, secondsMethod) {
    try {
        if (typeof sequence[timeMethod] === "function") return tsWorkspaceTicks(sequence[timeMethod]());
        if (secondsMethod && typeof sequence[secondsMethod] === "function" && typeof Time === "function") {
            var seconds = Number(sequence[secondsMethod]());
            if (!isFinite(seconds)) return "";
            var value = new Time();
            value.seconds = seconds;
            return tsWorkspaceTicks(value);
        }
    } catch (e) {}
    return "";
}

function tsWorkspaceBinType() {
    return typeof ProjectItemType !== "undefined" && ProjectItemType.BIN !== undefined ? ProjectItemType.BIN : 2;
}

function tsWorkspaceMedia(item) {
    if (!item) return {nodeId:"", path:"", status:"unsupported"};
    var path = "", status = "unsupported", isSequence = false;
    try { isSequence = typeof item.isSequence === "function" && item.isSequence(); } catch (e) {}
    try { if (!isSequence) path = String(item.getMediaPath() || ""); } catch (e) {}
    if (path) {
        status = "pending";
        try { // Just after a project opens Premiere calls media offline that it has not linked yet.
            // The engine reads the file itself, so a file that is there counts.
            if (typeof item.isOffline === "function" && item.isOffline() && !new File(path).exists) status = "offline"; } catch (e) { status = "unsupported"; }
    }
    return {nodeId:String(item.nodeId || ""), path:path, status:status};
}

function timeSyncWorkbenchReadV3(scope, raw) {
    try {
        if (scope !== "timeline" && scope !== "project")
            return tsWorkspaceError("BAD_SCOPE", "输入范围无法识别。");
        var p = app.project, s, items = [], traversed = 0, skipped = 0, maxItems = 10000, item;
        if (!p) return tsWorkspaceError("NO_PROJECT", "请先打开 Premiere 工程。");
        if (!p.path) return tsWorkspaceError("UNSAVED_PROJECT", "请先保存当前工程，便于确认来源。");
        var snapshot = {
            ok:true, scope:scope, project:{name:String(p.name || ""),path:String(p.path), documentId:String(p.documentID || "")},
            premiereVersion:String(app.version || ""), sequenceId:"", sequenceName:"", range:null, items:items, skipped:0
        };
        function trackItems(collection, kind) {
            for (var t = 0; t < collection.numTracks; t++) {
                var track = collection[t];
                var trackMuted = false;
                try { if (typeof track.isMuted === "function") trackMuted = !!track.isMuted(); } catch (e) {}
                for (var j = 0; j < track.clips.numItems; j++) {
                    if (++traversed > maxItems) throw Error("超过 10,000 个时间线片段。请使用较小的工作序列。");
                    var c = track.clips[j], m = tsWorkspaceMedia(c.projectItem), speed = null;
                    try {
                        if (typeof c.getSpeed === "function" && isFinite(c.getSpeed())) speed = Number(c.getSpeed());
                        if (typeof c.isSpeedReversed === "function" && c.isSpeedReversed()) speed = -Math.abs(speed || 1);
                    } catch (e) {}
                    items.push({
                        id:kind + ":" + t + ":" + j + ":" + String(c.nodeId || m.nodeId),
                        nodeId:m.nodeId, name:String(c.name || ""), path:m.path, status:m.status,
                        kind:kind, track:t, start:tsWorkspaceTicks(c.start), end:tsWorkspaceTicks(c.end),
                        inPoint:tsWorkspaceTicks(c.inPoint), outPoint:tsWorkspaceTicks(c.outPoint),
                        disabled:!!c.disabled, trackMuted:trackMuted, speed:speed
                    });
                }
            }
        }
        function children(bin, parentPath, depth) {
            if (depth > 100) throw Error("素材箱层级超过 100 层。无法完整读取。");
            if (!bin.children) return;
            for (var i = 0; i < bin.children.numItems; i++) {
                if (++traversed > maxItems) throw Error("当前项目超过 10,000 个项目项。请改用工作序列。");
                var x = bin.children[i];
                var thisPath = parentPath + "/" + i;
                var binType = tsWorkspaceBinType();
                if (x.type === binType) {
                    if (depth === 0 && /^TimeSync 自动同步 \d{10,18}-[a-z0-9]{5,12}$/.test(String(x.name))) continue;
                    children(x, thisPath, depth + 1);
                    continue;
                }
                var media = tsWorkspaceMedia(x);
                if (media.status === "unsupported" && !media.path) { skipped++; continue; }
                items.push({
                    id:"media:" + (media.nodeId || thisPath), nodeId:media.nodeId, name:String(x.name || ""),
                    path:media.path, status:media.status, kind:"media"
                });
            }
        }
        if (scope === "timeline") {
            s = p.activeSequence;
            if (!s || !s.sequenceID) return tsWorkspaceError("NO_SEQUENCE", "请先在 Premiere 打开要处理的时间线序列。");
            snapshot.sequenceId = String(s.sequenceID);
            snapshot.sequenceName = String(s.name || "");
            snapshot.range = {
                inPoint:tsWorkspaceSequencePoint(s,"getInPointAsTime","getInPoint"), outPoint:tsWorkspaceSequencePoint(s,"getOutPointAsTime","getOutPoint"),
                playhead:tsWorkspaceSequencePoint(s,"getPlayerPosition"), timebase:tsWorkspaceTicks(s.timebase), end:tsWorkspaceTicks(s.end),
                width:Number(s.frameSizeHorizontal) || 0, height:Number(s.frameSizeVertical) || 0
            };
            trackItems(s.videoTracks, "video");
            trackItems(s.audioTracks, "audio");
        } else {
            children(p.rootItem, "", 0);
            snapshot.skipped = skipped;
        }
        if (!app.project || String(app.project.path) !== snapshot.project.path ||
            String(app.project.documentID || "") !== snapshot.project.documentId ||
            (s && (!app.project.activeSequence || String(app.project.activeSequence.sequenceID) !== snapshot.sequenceId)))
            return tsWorkspaceError("STALE", "读取时工程或序列已切换，请重试。");
        snapshot.stamp = tsWorkspaceStamp(snapshot);
        return raw ? snapshot : tsWorkspaceJSON(snapshot);
    } catch (err) {
        return tsWorkspaceError("READ_ERROR", "无法读取目前的 Premiere 工程。", err);
    }
}

function timeSyncWorkspaceJump(projectPath, documentId, sequenceId, tick) {
    try {
        var p = app.project, s = p && p.activeSequence;
        if (!p || !s || String(p.path) !== projectPath || String(p.documentID || "") !== documentId ||
            String(s.sequenceID) !== sequenceId)
            return tsWorkspaceError("STALE", "工程或序列已切换，未移动播放头。");
        var end = tsWorkspaceTicks(s.end).replace(/^0+(?=\d)/, "");
        if (!/^\d+$/.test(tick) || !/^\d+$/.test(end))
            return tsWorkspaceError("BAD_TICK", "播放头位置无效。");
        var trimmed=String(tick).replace(/^0+(?=\d)/, "");
        if (trimmed.length > end.length || (trimmed.length === end.length && trimmed > end))
            return tsWorkspaceError("BAD_TICK", "播放头位置超出序列。");
        if (typeof s.setPlayerPosition !== "function")
            return tsWorkspaceError("JUMP_ERROR","当前 Premiere 无法移动播放头。");
        s.setPlayerPosition(trimmed);
        return tsWorkspaceJSON({ok:true});
    } catch (err) { return tsWorkspaceError("JUMP_ERROR", "无法移动播放头。", err); }
}

function tsWorkspaceNativePath(path) {
    var f = new File(path), resolved = null;
    try { if (f.alias) resolved = f.resolve(); } catch (e) {}
    return (resolved || f).fsName;
}

// Dedicated import accepts only a different, saved, empty review project.
// No save/reset, no source timeline mutation, and never an automatic import.
function tsWorkspaceReviewCheck(sourcePath, sourceDocumentId, targetPath, targetDocumentId) {
    var p = app.project;
    if (!p || !p.path) return tsWorkspaceFailure("NO_REVIEW_PROJECT","请先打开并保存一个空白的 Premiere 复核工程。");
    var path = tsWorkspaceNativePath(String(p.path));
    var source = tsWorkspaceNativePath(sourcePath);
    var id = String(p.documentID || "");
    if (path === source || (id && sourceDocumentId && id === sourceDocumentId))
        return tsWorkspaceFailure("SOURCE_PROJECT","现在打开的是源工程。请新建并保存空白复核工程；不会修改你的原工程。");
    if ((targetPath && path !== tsWorkspaceNativePath(targetPath)) ||
        (targetPath && id !== targetDocumentId))
        return tsWorkspaceFailure("REVIEW_SWITCHED","确认后工程已经切换。没有导入。");
    if (!p.rootItem || !p.rootItem.children || p.rootItem.children.numItems !== 0 ||
        !p.sequences || p.sequences.numSequences !== 0)
        return tsWorkspaceFailure("REVIEW_NOT_EMPTY","只允许导入到空白复核工程，不会向已有剪辑或素材箱导入。");
    return {ok:true,path:path,documentId:id,name:String(p.name || "")};
}

function timeSyncWorkspaceReviewTarget(sourcePath, sourceDocumentId) {
    try { return tsWorkspaceJSON(tsWorkspaceReviewCheck(sourcePath,sourceDocumentId,"","")); }
    catch(err) { return tsWorkspaceError("REVIEW_TARGET_ERROR","无法核对复核工程。", err); }
}

function timeSyncWorkspaceImport(sourcePath, sourceDocumentId, targetPath, targetDocumentId, xmlPath) {
    try {
        var guard = tsWorkspaceReviewCheck(sourcePath,sourceDocumentId,targetPath,targetDocumentId);
        if (!guard.ok) return tsWorkspaceJSON(guard);
        var match = /\/TimeSync-(chapters|sync)-(\d{10,18})-([a-z0-9]{5,12})\.xml$/.exec(xmlPath);
        if (!match) return tsWorkspaceError("BAD_XML", "不是此工作台生成的序列 XML。");
        var file = new File(xmlPath);
        if (!file.exists) return tsWorkspaceError("BAD_XML", "生成的 XML 已不存在。");
        var p = app.project, binName = "TimeSync " + match[2] + "-" + match[3];
        var targetBin = p.rootItem.createBin(binName);
        if (!targetBin) return tsWorkspaceError("BIN_ERROR","无法在复核工程新建 TimeSync 素材箱。");
        if (tsWorkspaceNativePath(String(app.project.path)) !== guard.path || String(app.project.documentID || "") !== guard.documentId)
            return tsWorkspaceError("REVIEW_SWITCHED","工程已切换；复核工程只留下一个空白素材箱，未写入序列。");
        var imported = p.importFiles([file.fsName], true, targetBin, false);
        if (tsWorkspaceNativePath(String(app.project.path)) !== guard.path || String(app.project.documentID || "") !== guard.documentId)
            return tsWorkspaceError("REVIEW_SWITCHED","导入期间工程已切换，请检查刚才的复核工程。");
        var mainName = match[1] === "chapters" ? "00-TimeSync 分段总序列" : "TimeSync-同步候选";
        var main = null, names = [], i;
        for (i=0; i<p.sequences.numSequences; i++) {
            var seq = p.sequences[i];
            names.push(String(seq.name));
            if (seq.name === mainName) main = seq;
        }
        if (!imported || !main)
            return tsWorkspaceError("IMPORT_UNVERIFIED","尚未确认总序列；复核工程可能已留有导入项。没有保存或重试。");
        p.openSequence(main.sequenceID);
        return tsWorkspaceJSON({ok:true,name:guard.name,path:guard.path,bin:binName,sequenceNames:names,main:mainName});
    } catch (err) {
        return tsWorkspaceError("IMPORT_ERROR","未确认导入成功，请检查复核工程。", err);
    }
}

// A short change detector for the synchronous host-side check. The panel also
// compares the full source snapshot, including all occurrence trims and tracks.
function tsWorkspaceStamp(snapshot) {
    var data = tsWorkspaceJSON([snapshot.scope, snapshot.project.path, snapshot.project.documentId,
        snapshot.sequenceId, snapshot.range && snapshot.range.timebase,
        snapshot.range && snapshot.range.end, snapshot.items]);
    var a = 5381, b = 0;
    for (var i=0; i<data.length; i++) {
        var c = data.charCodeAt(i);
        a = ((a << 5) + a + c) | 0;
        b = (c + (b << 6) + (b << 16) - b) | 0;
    }
    return data.length + ":" + a + ":" + b;
}

function timeSyncWorkspaceImportHere(scope, projectPath, documentId, sequenceId, stamp, xmlPath, chapterCount) {
    try {
        var current = timeSyncWorkbenchReadV3(scope,true);
        if (!current.ok || !stamp || current.stamp !== stamp ||
                current.project.path !== projectPath || current.project.documentId !== documentId ||
                current.sequenceId !== sequenceId)
            return tsWorkspaceError("STALE","工程、序列或素材已变化，没导入；请重新同步。");
    } catch (err) {
        return tsWorkspaceError("IMPORT_ERROR", "未导入。", err);
    }
    return tsWorkspaceImportGenerated(scope, projectPath, documentId, sequenceId, xmlPath, chapterCount);
}

// Folder mode has no source sequence: import into whichever saved project is open.
function timeSyncFolderTarget() {
    try {
        var p = app.project;
        if (!p || !p.path) return tsWorkspaceError("NO_PROJECT", "请先在 Premiere 打开并保存一个工程。");
        return tsWorkspaceJSON({ok:true, name:String(p.name || ""), path:String(p.path), documentId:String(p.documentID || "")});
    } catch (err) { return tsWorkspaceError("NO_PROJECT", "无法读取当前工程。", err); }
}

function timeSyncFolderImport(projectPath, documentId, xmlPath, chapterCount) {
    var p = app.project, active = "";
    try { if (p && p.activeSequence) active = String(p.activeSequence.sequenceID); } catch (e) {}
    return tsWorkspaceImportGenerated("folder", projectPath, documentId, active, xmlPath, chapterCount);
}

// ExtendScript can mis-evaluate nested conditional expressions in this code path.
function tsWorkspaceImportedMainName(chronology, chapters, suffix) {
    if (chronology && chapters) return "TimeSync-锚点同步 " + suffix;
    if (chronology) return "TimeSync-机位上下分轨 " + suffix;
    if (chapters) return "00-TimeSync 分段总序列 " + suffix;
    return "TimeSync-同步 " + suffix;
}

// Reconcile the original ticket before considering an import that never started.
function timeSyncFolderImportStatus(projectPath, documentId, xmlPath, chapterCount) {
    var match=/\/TimeSync-chronology-(\d{10,18}-[a-z0-9]{5,12})\.xml$/.exec(xmlPath);
    var p=app.project;
    if (!match || !p || String(p.path)!==projectPath || String(p.documentID || "")!==documentId)
        return tsWorkspaceError("STALE","工程或同步任务已切换，未重新导入。");
    var suffix=match[1], key="sync:"+suffix;
    if (tsWorkspacePendingImports[key])
        return timeSyncWorkspaceFinishImport(projectPath,documentId,suffix,false);
    if (tsWorkspacePendingOpens[key])
        return timeSyncWorkspaceCheckOpen(projectPath,documentId,suffix,false,false);
    var name=tsWorkspaceImportedMainName(true,chapterCount>0,suffix);
    var main=null, verified=0, expected=chapterCount+1;
    for(var i=0;i<p.sequences.numSequences;i++){
        var item=p.sequences[i], title=String(item.name);
        if(title===name){main=item;verified++;}
        else if(chapterCount && title.slice(-(suffix.length+3))===" · "+suffix)verified++;
    }
    if(!main && verified===0){
        var bin="TimeSync 自动同步 "+suffix, found=false;
        for(var j=0;j<p.rootItem.children.numItems;j++)
            if(String(p.rootItem.children[j].name)===bin){found=true;break;}
        if(!found)return timeSyncFolderImport(projectPath,documentId,xmlPath,chapterCount);
    }
    if(!main || verified!==expected)
        return tsWorkspaceError("IMPORT_UNVERIFIED","未确认上次导入。序列可能仍在生成，请查看 Premiere 的导入窗口及 TimeSync 素材箱。没有重复导入。");
    return tsWorkspaceJSON({ok:true,main:name,sequenceId:String(main.sequenceID),bin:"TimeSync 自动同步 "+suffix,
        opened:!!(p.activeSequence && String(p.activeSequence.sequenceID)===String(main.sequenceID))});
}

function tsWorkspaceImportGenerated(scope, projectPath, documentId, sequenceId, xmlPath, chapterCount) {
    var stage = "check";
    try {
        var match = /\/TimeSync-(sync|chapters|chronology)-(\d{10,18})-([a-z0-9]{5,12})\.xml$/.exec(xmlPath);
        if (!match) return tsWorkspaceError("BAD_XML","找不到这次同步生成的 XML。");
        var file = new File(xmlPath);
        if (!file.exists) return tsWorkspaceError("BAD_XML","这次同步的 XML 已不存在。");
        var chronology = match[1] === "chronology";
        var chapters = match[1] === "chapters" || (chronology && chapterCount > 0);
        if (chapters && ((scope !== "timeline" && scope !== "folder") || typeof chapterCount !== "number" ||
                chapterCount < 1 || chapterCount > 200 || Math.floor(chapterCount) !== chapterCount))
            return tsWorkspaceError("BAD_CHAPTERS","分段数量不符，没有导入。");
        var p = app.project, suffix = match[2] + "-" + match[3];
        var binName = "TimeSync 自动同步 " + suffix;
        var mainName = tsWorkspaceImportedMainName(chronology, chapters, suffix);
        var before = {}, i, seq;
        for (i=0; i<p.sequences.numSequences; i++) {
            seq = p.sequences[i];
            if (String(seq.name) === mainName)
                return tsWorkspaceError("DUPLICATE","已存在本次同步序列，请检查项目面板，不要重复导入。");
            before["id:"+String(seq.sequenceID)] = true;
        }
        for (i=0; i<p.rootItem.children.numItems; i++)
            if (String(p.rootItem.children[i].name) === binName)
                return tsWorkspaceError("DUPLICATE","已存在本次同步素材箱，请先检查刚才的导入。");
        var path = tsWorkspaceNativePath(projectPath);
        function active() {
            return app.project && tsWorkspaceNativePath(String(app.project.path)) === path &&
                String(app.project.documentID || "") === documentId;
        }
        if (!active())
            return tsWorkspaceError("STALE","工程已切换，没有导入。");
        stage = "bin";
        var bin = p.rootItem.createBin(binName);
        if (!bin) return tsWorkspaceError("BIN_ERROR","没有建好独立的同步素材箱。没有保存工程。");
        if (!active() || (scope === "timeline" && (!p.activeSequence || String(p.activeSequence.sequenceID) !== sequenceId)))
            return tsWorkspaceError("STALE","工程或序列已切换，未导入；原工程可能留有本次空素材箱。");
        stage = "import";
        p.importFiles([file.fsName], true, bin, false);
        if (!active()) return tsWorkspaceError("STALE","导入期间工程已切换，请检查刚才的工程；没有保存或重试。");
        tsWorkspacePendingImports["sync:"+suffix] = {before:before, mainName:mainName, bin:binName,
            expected:chapters ? chapterCount+1 : 1, chapters:chapters, sourceId:sequenceId, path:path, doc:documentId};
        return timeSyncWorkspaceFinishImport(projectPath,documentId,suffix,false);
    } catch (err) {
        return tsWorkspaceError("IMPORT_ERROR", stage === "check" ? "未导入。" : "请检查本次素材箱，未保存或重试。", err);
    }
}

var tsWorkspacePendingImports = {};
var tsWorkspacePendingOpens = {};
function timeSyncWorkspaceFinishImport(projectPath, documentId, suffix, lastCheck) {
    var k="sync:"+suffix, state=tsWorkspacePendingImports[k], p=app.project;
    if (!state || !p || state.doc!==documentId || state.path!==tsWorkspaceNativePath(projectPath) ||
            state.doc!==String(p.documentID || "") || state.path!==tsWorkspaceNativePath(String(p.path)))
        return tsWorkspaceError("STALE","工程已切换，未打开同步结果。");
    var main=null, verified=0, i, seq;
    for (i=0; i<p.sequences.numSequences; i++) {
        seq=p.sequences[i];
        if (!state.before["id:"+String(seq.sequenceID)]) {
            var name=String(seq.name);
            if (name===state.mainName) { main=seq; verified++; }
            else if (state.chapters && name.slice(-(suffix.length+3))===" · "+suffix) verified++;
        }
    }
    if (!main || verified!==state.expected) {
        if (!lastCheck) return tsWorkspaceJSON({ok:true,pending:true,ticket:suffix,verified:verified,expected:state.expected});
        delete tsWorkspacePendingImports[k];
        return tsWorkspaceError("IMPORT_UNVERIFIED","Premiere 未确认新序列；请检查本次素材箱。未保存或重复导入。");
    }
    delete tsWorkspacePendingImports[k];
    var result={ok:true,main:state.mainName,sequenceId:String(main.sequenceID),bin:state.bin,opened:false};
    var current=p.activeSequence ? String(p.activeSequence.sequenceID) : "";
    if (current===result.sequenceId) {result.opened=true;return tsWorkspaceJSON(result);}
    if (current && current!==state.sourceId) return tsWorkspaceJSON(result);
    tsWorkspacePendingOpens[k]={path:state.path, doc:state.doc, sourceId:state.sourceId, result:result, retried:false};
    try {p.openSequence(main.sequenceID);} catch(openError) {}
    return timeSyncWorkspaceCheckOpen(projectPath,documentId,suffix,false,false);
}

function timeSyncWorkspaceCheckOpen(projectPath,documentId,suffix,retry,lastCheck) {
    var k="sync:"+suffix, state=tsWorkspacePendingOpens[k], p=app.project;
    if (!state) return tsWorkspaceError("STALE","未找到本次打开记录。");
    var r=state.result;
    if (!p || state.doc!==documentId || state.path!==tsWorkspaceNativePath(projectPath) ||
            state.doc!==String(p.documentID || "") || state.path!==tsWorkspaceNativePath(String(p.path))) {
        delete tsWorkspacePendingOpens[k];return tsWorkspaceJSON(r);
    }
    var activeId=p.activeSequence ? String(p.activeSequence.sequenceID) : "";
    if (activeId && activeId!==state.sourceId && activeId!==r.sequenceId) {
        delete tsWorkspacePendingOpens[k];return tsWorkspaceJSON(r);
    }
    if (retry && !state.retried && activeId!==r.sequenceId) {
        state.retried=true;
        try {p.openSequence(r.sequenceId);} catch(openError) {}
        activeId=p.activeSequence ? String(p.activeSequence.sequenceID) : "";
    }
    if (activeId===r.sequenceId) r.opened=true;
    if (r.opened || lastCheck) {delete tsWorkspacePendingOpens[k];return tsWorkspaceJSON(r);}
    return tsWorkspaceJSON({ok:true,main:r.main,sequenceId:r.sequenceId,bin:r.bin,opened:false,openPending:true,ticket:suffix});
}

function tsWorkspaceWhere(c) { return [c.start.ticks, c.end.ticks, c.inPoint.ticks, c.outPoint.ticks].join(); }

// Changing the item rewinds a trimmed clip to the start of its file: put the trim back, source first.
function tsWorkspacePut(clips, n, item, was) {
    var spot = was.split(","), names = ["inPoint","outPoint","start","end"], at = [2,3,0,1];
    clips[n].projectItem = item;
    for (var f=0; f<4; f++) {
        if (String(clips[n][names[f]].ticks) === spot[at[f]]) continue;
        var moment = new Time();
        moment.ticks = spot[at[f]];
        clips[n][names[f]] = moment;
    }
    return tsWorkspaceWhere(clips[n]) === was && String(clips[n].projectItem.nodeId) === String(item.nodeId);
}

// Importing XML registers footage anew as plain Rec. 709 and makes a sequence with log colour off.
// So every synced clip is put back on the item the owner already has (its colour space, overrides,
// proxies and all); footage that is new to the project is re-read from its file. The sequence gets
// the settings of the one it came from, or those Premiere itself gives this footage.
// Positions are read back after every swap: a clip that would move keeps its imported item.
// Organize only this import, after colour restoration and duplicate cleanup.
// Existing project items are never moved or deleted here.
function tsWorkspaceOrganizeImported(box) {
    var entries=[], paths=[], i, j;
    function scan(bin, depth) {
        if (depth > 100 || !bin.children) throw Error("bin depth");
        for (var n=0; n<bin.children.numItems; n++) {
            var x=bin.children[n];
            if (x.type===tsWorkspaceBinType()) { scan(x,depth+1); continue; }
            var sequence=false, path="";
            try { sequence=!!x.isSequence(); } catch(e) {}
            if (!sequence) try { path=String(x.getMediaPath() || "").replace(/\\/g,"/"); } catch(e) {}
            if (sequence) entries.push({item:x,sequence:true,home:bin});
            else if (path && path.indexOf("/")>=0) {
                var dirs=path.split("/"); dirs.pop();
                entries.push({item:x,dirs:dirs,home:bin}); paths.push(dirs);
            }
        }
    }
    scan(box,0);
    var common=paths.length ? paths[0].length : 0;
    for (i=1; i<paths.length; i++) {
        common=Math.min(common,paths[i].length);
        for (j=0; j<common; j++) if (paths[0][j]!==paths[i][j]) { common=j; break; }
    }
    // Include the shared source folder's own name, and retain full ancestry if
    // paths have no common directory (for example, different volumes).
    var start=Math.max(0,common-1), cache={}, moved=0;
    function sub(parent,name,key) {
        if (!cache[key]) {
            var found=null;
            for (var n=0; n<parent.children.numItems; n++)
                if (parent.children[n].type===tsWorkspaceBinType() && String(parent.children[n].name)===name) { found=parent.children[n]; break; }
            cache[key]=found || parent.createBin(name);
            if (!cache[key]) throw Error("create bin");
        }
        return cache[key];
    }
    for (i=0; i<entries.length; i++) {
        var e=entries[i], parent=box, key=e.sequence ? "S" : "M";
        parent=sub(parent,e.sequence ? "序列" : "素材",key);
        if (!e.sequence) for (j=start; j<e.dirs.length; j++) {
            if (!e.dirs[j]) continue;
            key+="/"+e.dirs[j].length+":"+e.dirs[j];
            parent=sub(parent,e.dirs[j],key);
        }
        if (e.home === parent) continue;
        if (typeof e.item.moveBin!=="function" || e.item.moveBin(parent)===false) throw Error("move item");
        moved++;
    }
    return moved;
}

function tsWorkspaceZeroLut(id) {
    var text = String(id || "").replace(/^\s+|\s+$/g, "");
    return !text || /^0+(?:-0+)*$/.test(text);
}

function tsWorkspaceHasUserMediaOverride(x) {
    if (!x) return false;
    try {
        if (typeof x.getOverrideColorSpace === "function") {
            var ov = x.getOverrideColorSpace();
            if (ov && ov.empty === false && ov.name) return true;
        }
    } catch (e) {}
    try {
        if (typeof x.getInputLUTID === "function" && !tsWorkspaceZeroLut(x.getInputLUTID())) return true;
    } catch (e) {}
    try {
        if (typeof x.hasProxy === "function" && x.hasProxy()) return true;
    } catch (e) {}
    try {
        if (typeof x.getProxyPath === "function" && String(x.getProxyPath() || "")) return true;
    } catch (e) {}
    return false;
}

function tsWorkspaceIsColorManaged(x, clip) {
    if (!x) return false;
    try { if (clip && String(clip.mediaType) === "Audio") return false; } catch (e) {}
    try { if (typeof x.isColorManagedMedia === "function" && !x.isColorManagedMedia()) return false; } catch (e) {}
    return true;
}

// Bulk FCP7 XML imports in Premiere Pro stamp video items as BT.709 RGB Full
// (Rec. 709, primaries=1, transfer=1, matrixEquation=0, isSceneReferred=false)
// without probing camera Log/HDR/bit-depth metadata. Never reuse such an item
// over a freshly re-read clip when the owner has not set an override, LUT or proxy.
function tsWorkspaceLooksXmlColor(x) {
    if (!x || tsWorkspaceHasUserMediaOverride(x)) return false;
    if (!tsWorkspaceIsColorManaged(x, null)) return false;
    try {
        var c = typeof x.getOriginalColorSpace === "function" ? x.getOriginalColorSpace() :
            (typeof x.getColorSpace === "function" ? x.getColorSpace() : null);
        if (!c || c.empty) return false;
        return String(c.name || "") === "Rec. 709" &&
            Number(c.primaries) === 1 &&
            Number(c.transferCharacteristic) === 1 &&
            Number(c.matrixEquation) === 0 &&
            !c.isSceneReferred;
    } catch (e) { return false; }
}

function tsWorkspaceColorKey(x, onError) {
    try {
        var c = typeof x.getColorSpace === "function" && x.getColorSpace();
        if (!c || c.empty || !c.name) return null;
        var parts = [c.name, c.primaries, c.transferCharacteristic];
        if (c.matrixEquation !== undefined) parts.push(c.matrixEquation);
        return parts.join();
    } catch (e) {
        if (onError) onError(e);
        return null;
    }
}

function timeSyncWorkspaceKeepMedia(projectPath, documentId, sourceId, binName) {
    var p, i, t, j, k;
    var out = {ok:true, adjusted:0, clips:0, relinked:0, refreshed:0, removed:0, settings:0, sequences:0, problems:[], diagnostics:[]};
    function warn(code, err) {
        var detail = tsDiagnostic(code, err);
        for (var n=0; n<out.diagnostics.length; n++) if (out.diagnostics[n].code === code) return;
        out.diagnostics.push(detail);
    }
    function same() {
        return app.project && String(app.project.path) === projectPath && String(app.project.documentID || "") === documentId;
    }
    try {
        p = app.project;
        if (!same()) return tsWorkspaceError("STALE","工程已切换，素材的色彩信息没有还原。");
        var isBin = function (x) { return x.type === tsWorkspaceBinType(); };
        var isSeq = function (x) { try { return !!x.isSequence(); } catch (e) { return false; } };
        var pathOf = function (x) { try { return String(x.getMediaPath() || ""); } catch (e) { return ""; } };
        var box = null, own = {}, ours = {}, main = {};
        for (i=0; i<p.rootItem.children.numItems; i++)
            if (String(p.rootItem.children[i].name) === binName) box = p.rootItem.children[i];
        if (!box) return tsWorkspaceError("NO_BIN","找不到本次同步的素材箱，素材的色彩信息没有还原。");
        // Footage by path: the owner's own items, never one an earlier sync registered
        // and never an un-refreshed XML placeholder (BT.709 RGB Full without overrides).
        var walk = function (bin, imported, depth) {
            if (depth > 100 || !bin.children) return;
            for (var n=0; n<bin.children.numItems; n++) {
                var x = bin.children[n];
                if (isBin(x)) {
                    walk(x, imported || (depth === 0 && /^TimeSync (自动同步 )?\d{10,18}-[a-z0-9]{5,12}$/.test(String(x.name))), depth + 1);
                    continue;
                }
                if (isSeq(x)) continue;
                if (imported) { ours["n:" + x.nodeId] = true; continue; }
                var path = pathOf(x), special = false;
                try {
                    special = typeof x.isMulticamClip !== "function" || typeof x.isMergedClip !== "function" ||
                        x.isMulticamClip() || x.isMergedClip();
                    if (typeof x.isMulticamClip !== "function" || typeof x.isMergedClip !== "function") warn("MEDIA_IDENTIFY");
                } catch (e) { special = true; warn("MEDIA_IDENTIFY", e); }
                if (path && !special && !tsWorkspaceLooksXmlColor(x) && !own["p:" + path]) own["p:" + path] = x;
            }
        };
        walk(p.rootItem, false, 0);
        var collectMain = function (bin, depth) {
            if (depth > 100 || !bin.children) return;
            for (var n=0; n<bin.children.numItems; n++) {
                var x = bin.children[n];
                if (isBin(x)) collectMain(x, depth + 1);
                else if (isSeq(x)) main["n:" + x.nodeId] = true;
            }
        };
        collectMain(box, 0);
        var made = [], source = null;
        for (i=0; i<p.sequences.numSequences; i++) {
            var q = p.sequences[i];
            if (sourceId && String(q.sequenceID) === sourceId) source = q;
            else if (q.projectItem && main["n:" + q.projectItem.nodeId]) made.push(q);
        }
        out.sequences = made.length;
        if (!made.length) return tsWorkspaceError("NO_SEQUENCE","找不到同步出来的序列，素材的色彩信息没有还原。");
        var each = function (s, visit) {
            var groups = [s.videoTracks, s.audioTracks];
            for (var g=0; g<2; g++)
                for (var a=0; a<groups[g].numTracks; a++)
                    for (var b=0; b<groups[g][a].clips.numItems; b++) visit(groups[g][a].clips, b);
        };
        // The very item each clip came from wins over another copy of the same file.
        var origin = {}, parts = {}, cut = function (c, path) { return "c:" + [c.mediaType, path, c.inPoint.ticks, c.outPoint.ticks].join("|"); };
        var sourceVideoCount = 0, sourceXmlVideoCount = 0;
        if (source) each(source, function (clips, n) {
            var x = clips[n].projectItem, path = x ? pathOf(x) : "", id = cut(clips[n], path);
            if (path && !origin[id]) origin[id] = clips[n];
            id = "f:" + clips[n].mediaType + "|" + path;
            if (path) (parts[id] = parts[id] || []).push(clips[n]);
            if (tsWorkspaceIsColorManaged(x, clips[n])) {
                sourceVideoCount++;
                if (tsWorkspaceLooksXmlColor(x)) sourceXmlVideoCount++;
            }
            if (path && !ours["n:" + x.nodeId] && !tsWorkspaceLooksXmlColor(x)) own["p:" + path] = x;
        });
        // A section may show only a stretch of a clip: that stretch looks like the clip it was taken from.
        var model = function (c, path) {
            var all = parts["f:" + c.mediaType + "|" + path] || [], slack = Number(source.timebase);
            if (origin[cut(c, path)]) return origin[cut(c, path)];
            for (var n=0; n<all.length; n++)
                if (Number(all[n].inPoint.ticks) <= Number(c.inPoint.ticks) + slack &&
                    Number(all[n].outPoint.ticks) >= Number(c.outPoint.ticks) - slack) return all[n];
            return null;
        };
        var where = tsWorkspaceWhere, put = tsWorkspacePut;
        // Scale, position, opacity, level: whatever was set by hand without keyframes, compared value by value.
        var fixed = {"AE.ADBE Motion":1, "AE.ADBE Opacity":1, "Internal Volume Stereo":1, "Internal Volume Mono":1};
        var dress = function (from, to) {
            var changed = false, a, b, e, y;
            for (a=0; a<from.components.numItems; a++) {
                e = from.components[a];
                if (!fixed[String(e.matchName)]) continue;
                for (b=0; b<to.components.numItems; b++) if (String(to.components[b].matchName) === String(e.matchName)) break;
                if (b === to.components.numItems) continue;
                y = to.components[b];
                for (var f=0; f<e.properties.numItems && f<y.properties.numItems; f++) {
                    var was = e.properties[f], now = y.properties[f];
                    if (String(was.displayName) !== String(now.displayName) || was.isTimeVarying() || now.isTimeVarying()) continue;
                    if (String(was.getValue()) === String(now.getValue())) continue;
                    now.setValue(was.getValue(), true);
                    changed = true;
                    if (String(was.getValue()) !== String(now.getValue())) throw Error("value");
                }
            }
            return changed;
        };
        var used = {}, reread = {}, temp = null, front = p.activeSequence ? String(p.activeSequence.sequenceID) : "";
        var again = function (x, path) {
            reread["n:" + x.nodeId] = true;
            var ok = false;
            try { ok = typeof x.changeMediaPath === "function" && x.changeMediaPath(path, true); } catch (e) { warn("MEDIA_REFRESH", e); }
            if (!ok) warn("MEDIA_REFRESH");
            if (ok) out.refreshed++;
            return ok;
        };
        // While a long sequence is on screen, Premiere's own panels recompute all of it for every footage change and
        // answer nobody for minutes: work behind a one-clip sequence. In folder mode it also supplies the settings.
        try {
            var first = null;
            for (k=0; k<made.length && !first; k++) {
                for (t=0; t<made[k].videoTracks.numTracks && !first; t++) {
                    for (j=0; j<made[k].videoTracks[t].clips.numItems && !first; j++) {
                        var vc = made[k].videoTracks[t].clips[j];
                        if (vc && vc.projectItem && tsWorkspaceIsColorManaged(vc.projectItem, vc)) first = vc.projectItem;
                    }
                }
            }
            if (!first) each(made[0], function (clips, n) { if (!first && clips[n].projectItem) first = clips[n].projectItem; });
            var origins = pathOf(first);
            if (own["p:" + origins]) first = own["p:" + origins];
            else if (first && (ours["n:" + first.nodeId] || tsWorkspaceLooksXmlColor(first)) && origins && !again(first, origins)) out.problems.push(String(first.name));
            if (first && typeof p.createNewSequenceFromClips === "function" && typeof p.deleteSequence === "function")
                temp = p.createNewSequenceFromClips("TimeSync 设置 " + binName.slice(-5), [first], box);
            if (!temp) warn("MEDIA_TEMP");
        } catch (e) { warn("MEDIA_TEMP", e); }
        for (k=0; k<made.length; k++) each(made[k], function (clips, n) {
            var c = clips[n], x = c.projectItem, path = x ? pathOf(x) : "", mine = own["p:" + path];
            out.clips++;
            if (mine && String(mine.nodeId) !== String(x.nodeId)) {
                var was = where(c), total = clips.numItems, fine = false;
                try { fine = put(clips, n, mine, was) && clips.numItems === total; } catch (e) { warn("MEDIA_RELINK", e); }
                if (fine) out.relinked++;
                else { warn("MEDIA_RELINK"); try { if (!put(clips, n, x, was)) warn("MEDIA_RESTORE"); } catch (e) { warn("MEDIA_RESTORE", e); } out.problems.push(String(c.name)); }
            }
            var like = source ? model(clips[n], path) : null;
            if (like) try { if (dress(like, clips[n])) out.adjusted++; } catch (e) { warn("MEDIA_EFFECT", e); out.problems.push(String(c.name)); }
            x = clips[n].projectItem;
            if (x) {
                used["n:" + x.nodeId] = true;
                if ((ours["n:" + x.nodeId] || tsWorkspaceLooksXmlColor(x)) && path && !reread["n:" + x.nodeId] && !again(x, path)) out.problems.push(String(c.name));
            }
        });
        if (!same()) return tsWorkspaceError("STALE","还原素材时工程已切换，请检查刚才的工程。");
        // Settings travel as one object: that is the only way log colour management comes along.
        try {
            var useTempSettings = !source;
            if (source && temp && sourceVideoCount > 0 && sourceXmlVideoCount === sourceVideoCount) {
                try {
                    var srcSet = source.getSettings();
                    if (srcSet && srcSet.autoToneMapEnabled === false && srcSet.autoInputGamutCompressionEnabled === false)
                        useTempSettings = true;
                } catch (e) {}
            }
            for (k=0; k<made.length; k++) {
                var settingsSource = useTempSettings ? temp : source;
                if (!settingsSource || typeof settingsSource.getSettings !== "function" ||
                    typeof made[k].getSettings !== "function" || typeof made[k].setSettings !== "function") {
                    warn("MEDIA_SETTINGS");
                    out.problems.push("序列色彩设置");
                    continue;
                }
                var now = made[k].getSettings(), want = settingsSource.getSettings();
                want.videoFrameRate = now.videoFrameRate;
                if (useTempSettings) {
                    var size = ["videoFrameWidth","videoFrameHeight","previewFrameWidth","previewFrameHeight"];
                    for (j=0; j<size.length; j++) want[size[j]] = now[size[j]];
                }
                var beat = String(made[k].timebase);
                made[k].setSettings(want);
                if (String(made[k].timebase) === beat) out.settings++; else { warn("MEDIA_SETTINGS"); out.problems.push(String(made[k].name)); }
            }
        } catch (e) { warn("MEDIA_SETTINGS", e); out.problems.push("序列色彩设置"); }
        // Premiere's panels work off these changes only after this call returns: the short sequence stays on
        // screen until then, and timeSyncWorkspaceMediaDone brings the long one back.
        if (temp) { out.temp = String(temp.sequenceID); out.front = front || String(made[0].sequenceID); }
        // Copies this import registered that no synced clip needs any more.
        try {
            var spare = [];
            var collectSpare = function (bin, depth) {
                if (depth > 100 || !bin.children) return;
                for (var n=0; n<bin.children.numItems; n++) {
                    var y = bin.children[n];
                    if (isBin(y)) collectSpare(y, depth + 1);
                    else if (!isSeq(y) && !used["n:" + y.nodeId]) spare.push(y);
                }
            };
            collectSpare(box, 0);
            if (spare.length && typeof box.createBin === "function" && typeof box.deleteBin === "function") {
                var trash = box.createBin("TimeSync 多余副本");
                if (trash && typeof trash.deleteBin === "function") {
                    for (i=0; i<spare.length; i++)
                        if (typeof spare[i].moveBin === "function") spare[i].moveBin(trash);
                    out.removed = trash.children.numItems;
                    trash.deleteBin();
                }
            }
        } catch (e) { warn("MEDIA_CLEANUP", e); }
        // Read everything back: the colour space Premiere now uses must be the one of the original.
        // Only check color-managed video clips; audio-only files (e.g. WAV recorders) carry no color space.
        var color = function (x) {
            return tsWorkspaceColorKey(x, function (e) { warn("MEDIA_COLOR", e); });
        };
        var spaces = {}, files = {};
        out.files = 0;
        for (k=0; k<made.length; k++) each(made[k], function (clips, n) {
            var clip = clips[n], x = clip.projectItem;
            var from = x ? pathOf(x) : "";
            if (from && !files["p:" + from]) { files["p:" + from] = true; out.files++; }
            if (!tsWorkspaceIsColorManaged(x, clip)) return;
            var c = x ? color(x) : null, mine = x ? own["p:" + from] : null;
            if (c) { var name = c.split(",")[0]; spaces[name] = (spaces[name] || 0) + 1; }
            else { warn("MEDIA_COLOR"); out.unverifiedColors = (out.unverifiedColors || 0) + 1; }
            var expected = mine ? color(mine) : null;
            if (c && expected && expected !== c) { warn("MEDIA_COLOR"); out.problems.push(String(clip.name)); }
        });
        out.colors = [];
        for (j in spaces) if (spaces.hasOwnProperty(j)) out.colors.push({name:j, clips:spaces[j]});
        try { out.organized = tsWorkspaceOrganizeImported(box); }
        catch (organizeError) { warn("MEDIA_ORGANIZE", organizeError); out.problems.push("素材箱整理未完成"); }
        return tsWorkspaceJSON(out);
    } catch (err) { return tsWorkspaceError("MEDIA_ERROR","素材的色彩信息没有还原。", err); }
}

// Repair color spaces on the active sequence (for sequences imported manually from FCP7 XML
// or standalone TimeSync.app, or older projects whose clips stayed at BT.709 RGB Full).
function timeSyncRestoreColorSpace(projectPath, documentId) {
    var p = app.project, s = p && p.activeSequence;
    var out = {ok:true, sequenceName:"", checked:0, refreshed:0, alreadyOk:0, skipped:0,
        settingsUpdated:false, shifted:0, colors:[], problems:[], diagnostics:[]};
    function warn(code, err) {
        var detail = tsDiagnostic(code, err);
        for (var n=0; n<out.diagnostics.length; n++) if (out.diagnostics[n].code === code) return;
        out.diagnostics.push(detail);
    }
    try {
        if (!p || !p.path) return tsWorkspaceError("NO_PROJECT", "请先在 Premiere 打开并保存一个工程。");
        if (projectPath && tsWorkspaceNativePath(String(p.path)) !== tsWorkspaceNativePath(projectPath))
            return tsWorkspaceError("STALE", "工程已切换，没有修改素材色彩空间。");
        if (documentId && String(p.documentID || "") !== documentId)
            return tsWorkspaceError("STALE", "工程已切换，没有修改素材色彩空间。");
        if (!s || !s.sequenceID || !s.videoTracks)
            return tsWorkspaceError("NO_SEQUENCE", "请先在 Premiere 打开要修复色彩空间的序列。");
        out.projectPath = String(p.path);
        out.documentId = String(p.documentID || "");
        out.sequenceName = String(s.name || "");

        var isSeq = function (x) { try { return !!x.isSequence(); } catch (e) { return false; } };
        var pathOf = function (x) { try { return String(x.getMediaPath() || ""); } catch (e) { return ""; } };
        var snapshotLayout = function (seq) {
            var arr = [], groups = [seq.videoTracks, seq.audioTracks], g, t, j;
            for (g=0; g<2; g++) {
                if (!groups[g]) continue;
                for (t=0; t<groups[g].numTracks; t++) {
                    var clips = groups[g][t].clips;
                    for (j=0; j<clips.numItems; j++) arr.push(tsWorkspaceWhere(clips[j]));
                }
            }
            return arr;
        };

        var before = snapshotLayout(s);
        var seen = {}, targets = [], first = null, t, j, i;
        for (t=0; t<s.videoTracks.numTracks; t++) {
            var clips = s.videoTracks[t].clips;
            for (j=0; j<clips.numItems; j++) {
                var c = clips[j], x = c && c.projectItem;
                if (!x || seen["n:" + x.nodeId]) continue;
                seen["n:" + x.nodeId] = true;
                if (isSeq(x) || !tsWorkspaceIsColorManaged(x, c)) { out.skipped++; continue; }
                var path = pathOf(x);
                if (!path) { out.skipped++; continue; }
                var offline = false, special = false;
                try { offline = typeof x.isOffline === "function" && x.isOffline() && !new File(path).exists; } catch (e) {}
                try {
                    special = (typeof x.isMulticamClip === "function" && x.isMulticamClip()) ||
                        (typeof x.isMergedClip === "function" && x.isMergedClip());
                } catch (e) {}
                if (offline || special || tsWorkspaceHasUserMediaOverride(x)) { out.skipped++; continue; }
                out.checked++;
                if (!first) first = x;
                if (tsWorkspaceLooksXmlColor(x)) targets.push({item:x, path:path});
                else out.alreadyOk++;
            }
        }

        var needsSettings = false;
        try {
            var curSet = typeof s.getSettings === "function" ? s.getSettings() : null;
            if (curSet && (curSet.autoToneMapEnabled === false || curSet.autoInputGamutCompressionEnabled === false))
                needsSettings = true;
        } catch (e) {}

        var temp = null, front = String(s.sequenceID);
        if ((targets.length || needsSettings) && first &&
            typeof p.createNewSequenceFromClips === "function" && typeof p.deleteSequence === "function") {
            try {
                if (targets.length && targets[0].item === first) {
                    var okFirst = typeof first.changeMediaPath === "function" && first.changeMediaPath(targets[0].path, true);
                    if (okFirst) out.refreshed++; else { warn("MEDIA_REFRESH"); out.problems.push(String(first.name)); }
                    targets.shift();
                }
                temp = p.createNewSequenceFromClips("TimeSync 色彩 " + String(new Date().getTime()).slice(-5), [first], p.rootItem);
                if (!temp) warn("MEDIA_TEMP");
            } catch (e) { warn("MEDIA_TEMP", e); }
        }

        for (i=0; i<targets.length; i++) {
            var ok = false;
            try { ok = typeof targets[i].item.changeMediaPath === "function" && targets[i].item.changeMediaPath(targets[i].path, true); }
            catch (e) { warn("MEDIA_REFRESH", e); }
            if (ok) out.refreshed++;
            else { warn("MEDIA_REFRESH"); out.problems.push(String(targets[i].item.name)); }
        }

        if (needsSettings && temp && typeof temp.getSettings === "function" &&
            typeof s.getSettings === "function" && typeof s.setSettings === "function") {
            try {
                var now = s.getSettings(), want = temp.getSettings();
                want.videoFrameRate = now.videoFrameRate;
                var size = ["videoFrameWidth","videoFrameHeight","previewFrameWidth","previewFrameHeight"];
                for (j=0; j<size.length; j++) want[size[j]] = now[size[j]];
                var beat = String(s.timebase);
                s.setSettings(want);
                if (String(s.timebase) === beat) out.settingsUpdated = true;
                else { warn("MEDIA_SETTINGS"); out.problems.push("序列色彩设置"); }
            } catch (e) { warn("MEDIA_SETTINGS", e); out.problems.push("序列色彩设置"); }
        }

        if (temp) { out.temp = String(temp.sequenceID); out.front = front; }

        var after = snapshotLayout(s);
        if (before.length !== after.length) out.shifted = Math.abs(before.length - after.length);
        else for (i=0; i<before.length; i++) if (before[i] !== after[i]) out.shifted++;
        if (out.shifted > 0) { warn("MEDIA_SHIFT"); out.problems.push("片段位置变化"); }

        var spaces = {}, counted = {};
        for (t=0; t<s.videoTracks.numTracks; t++) {
            var vclips = s.videoTracks[t].clips;
            for (j=0; j<vclips.numItems; j++) {
                var vc = vclips[j], vx = vc && vc.projectItem;
                if (!vx || isSeq(vx) || !tsWorkspaceIsColorManaged(vx, vc)) continue;
                var key = tsWorkspaceColorKey(vx, function (e) { warn("MEDIA_COLOR", e); });
                if (key) {
                    var cname = key.split(",")[0];
                    if (!counted["n:" + vx.nodeId]) {
                        counted["n:" + vx.nodeId] = true;
                        spaces[cname] = (spaces[cname] || 0) + 1;
                    }
                } else {
                    warn("MEDIA_COLOR");
                    out.unverifiedColors = (out.unverifiedColors || 0) + 1;
                }
            }
        }
        for (j in spaces) if (spaces.hasOwnProperty(j)) out.colors.push({name:j, items:spaces[j]});
        return tsWorkspaceJSON(out);
    } catch (err) { return tsWorkspaceError("COLOR_RESTORE_ERROR", "无法修复当前序列的色彩空间。", err); }
}

function timeSyncWorkspaceMediaDone(projectPath, documentId, tempId, frontId) {
    var p = app.project, i;
    try {
        if (!p || String(p.path) !== projectPath || String(p.documentID || "") !== documentId)
            return tsWorkspaceError("STALE","工程已切换，同步序列没有重新打开。");
        for (i=0; i<p.sequences.numSequences; i++)
            if (String(p.sequences[i].sequenceID) === tempId) { p.deleteSequence(p.sequences[i]); break; }
        p.openSequence(frontId);
        return tsWorkspaceJSON({ok:true, opened:!!p.activeSequence && String(p.activeSequence.sequenceID) === frontId});
    } catch (err) { return tsWorkspaceError("OPEN_ERROR","请在项目面板双击打开同步序列。", err); }
}

// The synced sequence takes the name and the bin of the one it came from; the
// original is kept beside the import as a backup. Clips cannot be moved in place:
// Premiere's scripting cannot change their track without breaking picture and sound apart.
function timeSyncWorkspaceTakePlace(projectPath, documentId, sourceId, resultId, binName) {
    var source = null, made = null, name = "", madeName = "", i, s, p = app.project;
    try {
        if (!p || String(p.path) !== projectPath || String(p.documentID || "") !== documentId)
            return tsWorkspaceError("STALE","工程已切换，两条序列都保持原样。");
        for (i=0; i<p.sequences.numSequences; i++) {
            s = p.sequences[i];
            if (String(s.sequenceID) === sourceId) source = s;
            if (String(s.sequenceID) === resultId) made = s;
        }
        if (!source || !made || sourceId === resultId)
            return tsWorkspaceError("NO_SEQUENCE","找不到要替换的序列，两条序列都保持原样。");
        name = String(source.name); madeName = String(made.name);
        var taken = {}, backup = name + "（同步前）", n = 1;
        for (i=0; i<p.sequences.numSequences; i++) taken["n:" + String(p.sequences[i].name)] = true;
        while (taken["n:" + backup]) backup = name + "（同步前 " + (++n) + "）";
        source.name = backup;
        made.name = name;
        if (String(source.name) !== backup || String(made.name) !== name) throw Error("Premiere 没有接受改名");
    } catch (err) {
        try { if (source && name) source.name = name; } catch (e) {}
        try { if (made && madeName) made.name = madeName; } catch (e) {}
        return tsWorkspaceError("RENAME_ERROR","两条序列都保留原名。",err);
    }
    // Where they sit is a convenience; the names already tell them apart.
    var moved = false;
    try {
        var home = null, ours = null, id = String(source.projectItem.nodeId);
        var find = function (bin, depth) {
            if (home || depth > 100 || !bin.children) return;
            for (var j=0; j<bin.children.numItems && !home; j++) {
                var x = bin.children[j];
                if (String(x.nodeId) === id) home = bin;
                else if (x.type === tsWorkspaceBinType()) find(x, depth + 1);
            }
        };
        find(p.rootItem, 0);
        for (i=0; i<p.rootItem.children.numItems; i++)
            if (String(p.rootItem.children[i].name) === binName) ours = p.rootItem.children[i];
        if (home && ours) {
            made.projectItem.moveBin(home);
            source.projectItem.moveBin(ours);
            moved = true;
        }
    } catch (e) {}
    return tsWorkspaceJSON({ok:true, name:name, backup:backup, moved:moved});
}

// Selection is separate from the source stamp; merely clicking a clip
// must not invalidate the anchor draft or alter the timeline.
function timeSyncWorkspaceSelectedVideo() {
    try {
        var p = app.project, s = p && p.activeSequence;
        if (!s || typeof s.getSelection !== "function") return tsWorkspaceError("NO_SELECTION","请在时间线上选中一条画面。");
        var sel=s.getSelection(), selected={}, matches=[], i,t,j;
        for(i=0;i<sel.length;i++) if(sel[i] && sel[i].nodeId) selected["id:"+String(sel[i].nodeId)]=true;
        for(t=0;t<s.videoTracks.numTracks;t++) {
            var track=s.videoTracks[t];
            for(j=0;j<track.clips.numItems;j++) {
                var c=track.clips[j];
                if(c.nodeId && selected["id:"+String(c.nodeId)])matches.push("video:"+t+":"+j+":"+String(c.nodeId));
            }
        }
        if(matches.length!==1)return tsWorkspaceError("NO_SELECTION","请在时间线上只选中一条画面，再添加段落起点。");
        return tsWorkspaceJSON({ok:true,id:matches[0], sequenceId:String(s.sequenceID)});
    } catch(e){return tsWorkspaceError("NO_SELECTION","读不到时间线选区，请重选一条画面。", e);}
}
function timeSyncWorkspaceOpenResult(projectPath,documentId,sequenceId) {
    try {
        var p=app.project;
        if(!p||tsWorkspaceNativePath(String(p.path))!==tsWorkspaceNativePath(projectPath)||String(p.documentID || "")!==documentId)
          return tsWorkspaceError("STALE","请切回生成结果的工程。");
        for(var i=0;i<p.sequences.numSequences;i++)if(String(p.sequences[i].sequenceID)===sequenceId){
            p.openSequence(sequenceId);
            return tsWorkspaceJSON({ok:true, name:String(p.sequences[i].name),opened:!!(p.activeSequence && String(p.activeSequence.sequenceID)===sequenceId)});
        }
        return tsWorkspaceError("NO_SEQUENCE","找不到这条序列，可能已删除。");
    } catch(e){return tsWorkspaceError("NO_SEQUENCE","没打开结果，请在项目面板双击序列。", e);}
}

// Make the stretches of the day match `wanted`: [{id, name, start, end}] in ticks of the main sequence.
// New ones are cut by Premiere itself out of the main sequence, so colour, scale and labels come along;
// known ones are only renamed; ones no longer wanted are put aside, never deleted.
function timeSyncWorkspaceSections(projectPath, documentId, mainId, wanted, dropped, binId) {
    var p = app.project, i, main = null, byId = {}, out = {ok:true, ids:[], problems:[], bin:""};
    try {
        if (!p || String(p.path) !== projectPath || String(p.documentID || "") !== documentId)
            return tsWorkspaceError("STALE","请切回生成结果的工程。");
        for (i=0; i<p.sequences.numSequences; i++) byId["s:" + p.sequences[i].sequenceID] = p.sequences[i];
        main = byId["s:" + mainId];
        if (!main) return tsWorkspaceError("NO_SEQUENCE","找不到总序列，可能已删除。");
        for (i=0; i<wanted.length; i++) if (wanted[i].id && !byId["s:" + wanted[i].id])
            return tsWorkspaceError("NO_SEQUENCE","找不到一个时段，可能已删除。请重新分段。");
        var front = p.activeSequence ? String(p.activeSequence.sequenceID) : "";
        var bin = function (home, name) {
            for (var n=0; n<home.children.numItems; n++)
                if (home.children[n].type === 2 && String(home.children[n].name) === name) return home.children[n];
            return home.createBin(name);
        };
        out.bin = "按时段 · " + String(main.name);
        for (i=0; i<p.rootItem.children.numItems; i++) {        // the main sequence may have been renamed since
            var b = p.rootItem.children[i];
            if (binId && b.type === 2 && String(b.nodeId) === binId) out.bin = String(b.name);
        }
        var needsCut = false;
        for (i=0; i<wanted.length; i++) if (!wanted[i].id) needsCut = true;
        if (needsCut && (typeof Time !== "function" || typeof main.getInPoint !== "function" ||
            typeof main.getOutPoint !== "function" || typeof main.setInPoint !== "function" ||
            typeof main.setOutPoint !== "function" || typeof main.createSubsequence !== "function"))
            return tsWorkspaceError("SECTION_ERROR","当前 Premiere 无法从入出点生成时段。");
        var a = needsCut ? main.getInPoint() : null, z = needsCut ? main.getOutPoint() : null;
        var home = bin(p.rootItem, out.bin), cut = false;
        out.binId = String(home.nodeId);
        for (i=0; i<wanted.length; i++) {
            var want = wanted[i], made = want.id ? byId["s:" + want.id] : null;
            if (!made) {
                var from = new Time(), to = new Time();
                from.ticks = String(want.start); to.ticks = String(want.end);
                cut = true;
                main.setInPoint(from.seconds); main.setOutPoint(to.seconds);
                made = main.createSubsequence(true);
                if (!made) { out.problems.push(want.name); out.ids.push(""); continue; }
                try { made.projectItem.moveBin(home); } catch (e) {}
            } else if (want.back) try { made.projectItem.moveBin(home); } catch (e) {}
            if (String(made.name) !== want.name) made.name = want.name;
            out.ids.push(String(made.sequenceID));
        }
        if (dropped && dropped.length) {
            var aside = bin(home, "合并或拆开前");
            for (i=0; i<dropped.length; i++) if (byId["s:" + dropped[i]]) try { byId["s:" + dropped[i]].projectItem.moveBin(aside); } catch (e) {}
        }
        if (front && p.activeSequence && String(p.activeSequence.sequenceID) !== front) p.openSequence(front);
        return tsWorkspaceJSON(out);
    } catch (err) { return tsWorkspaceError("SECTION_ERROR","时段没有全部生成，请检查总序列。", err); }
    finally {
        if (cut) {
            try { main.setInPoint(a); } catch (e) {}
            try { main.setOutPoint(z); } catch (e) {}
        }
    }
}

function timeSyncWorkspacePlayhead(projectPath, documentId) {
    try {
        var p = app.project, s = p && p.activeSequence;
        if (!p || String(p.path) !== projectPath || String(p.documentID || "") !== documentId)
            return tsWorkspaceError("STALE","请切回生成结果的工程。");
        if (!s) return tsWorkspaceError("NO_SEQUENCE","请先打开总序列或一个时段。");
        return tsWorkspaceJSON({ok:true, id:String(s.sequenceID), tick:String(s.getPlayerPosition().ticks)});
    } catch (err) { return tsWorkspaceError("NO_SEQUENCE","读不到播放头位置。", err); }
}

// Review list click: open the generated main sequence, park the playhead at
// the clip's first frame and select that clip (picture and its audio).
function timeSyncWorkspaceLocateClip(projectPath, documentId, sequenceId, tick, mediaPath) {
    try {
        var p = app.project;
        if (!p || tsWorkspaceNativePath(String(p.path)) !== tsWorkspaceNativePath(projectPath) ||
            String(p.documentID || "") !== documentId)
            return tsWorkspaceError("STALE", "请切回生成结果的工程。");
        var found = false, i, t, j;
        for (i = 0; i < p.sequences.numSequences; i++)
            if (String(p.sequences[i].sequenceID) === sequenceId) { found = true; break; }
        if (!found) return tsWorkspaceError("NO_SEQUENCE", "找不到这条序列，可能已删除。");
        p.openSequence(sequenceId);
        var s = p.activeSequence;
        if (!s || String(s.sequenceID) !== sequenceId)
            return tsWorkspaceError("NO_SEQUENCE", "没打开结果，请在项目面板双击序列。");
        var trimmed = String(tick).replace(/^0+(?=\d)/, "");
        var end = tsWorkspaceTicks(s.end).replace(/^0+(?=\d)/, "");
        if (!/^\d+$/.test(trimmed) || !/^\d+$/.test(end) || trimmed.length > end.length ||
            (trimmed.length === end.length && trimmed > end))
            return tsWorkspaceError("BAD_TICK", "播放头位置无效。");
        if (typeof s.setPlayerPosition !== "function")
            return tsWorkspaceError("JUMP_ERROR","当前 Premiere 无法移动播放头。");
        s.setPlayerPosition(trimmed);
        var selected = 0, selectionApplied = false;
        var groups = [s.videoTracks, s.audioTracks];
        // Touching each of two thousand clips takes seconds: let go of what is selected, then look the clip up by its start.
        var old = typeof s.getSelection === "function" ? s.getSelection() : null;
        for (i = 0; old && i < old.length; i++) try { if (typeof old[i].setSelected === "function") old[i].setSelected(false, 1); } catch (e) {}
        for (var g = 0; g < groups.length; g++) {
            for (t = 0; t < groups[g].numTracks; t++) {
                var clips = groups[g][t].clips, low = 0, high = clips.numItems;
                while (old && low < high) {
                    var middle = Math.floor((low + high) / 2), at = tsWorkspaceTicks(clips[middle].start).replace(/^0+(?=\d)/, "");
                    if (at.length < trimmed.length || (at.length === trimmed.length && at < trimmed)) low = middle + 1;
                    else high = middle;
                }
                for (j = low; j < (old ? Math.min(low + 1, clips.numItems) : clips.numItems); j++) {
                    var c = clips[j], hit = false;
                    try {
                        hit = tsWorkspaceTicks(c.start) === trimmed &&
                              String(c.projectItem.getMediaPath()) === mediaPath;
                    } catch (e) {}
                    if (hit) selected++;
                    if (hit || !old) try {
                        if (typeof c.setSelected === "function") { c.setSelected(hit, 1); if (hit) selectionApplied = true; }
                    } catch (e) {}
                }
            }
        }
        if (!selected) return tsWorkspaceError("NO_CLIP", "已移动播放头，但没找到对应片段。");
        return tsWorkspaceJSON({ok:true, selected:selectionApplied ? selected : false});
    } catch (err) { return tsWorkspaceError("LOCATE_ERROR", "无法定位片段。", err); }
}

// Compatibility for older read-only checks; the new panel uses its versioned endpoint.
function timeSyncWorkspaceRead(scope) { return timeSyncWorkbenchReadV3(scope,false); }

// Restore picture size after proxies were swapped for the camera originals. Premiere keeps each clip's
// Scale, but Scale counts source pixels. The sequence's frame size is the proxy's size: a larger video
// of the same shape that is still at 100% or more is multiplied by sequence width / source width.
// The work is done on copies with their own names; no original sequence is ever changed, renamed or moved.
// Nested sequences are converted against their own frame size, and the copied parents point at the copies.
// Position and Anchor Point are normalised by the scripting API and are left alone.
var tsRestoreMark = "（复原画面大小";

function tsRestoreFail(code, message) { throw {restore:tsWorkspaceFailure(code, message)}; }

function tsRestoreNeed(object, names) {
    for (var i=0; i<names.length; i++) if (!object || typeof object[names[i]] !== "function")
        tsRestoreFail("RESTORE_API", "当前 Premiere 缺少脚本接口 " + names[i] + "，没有改动任何序列。");
}

// "3840 x 2160 (1.0)" in Premiere's private project metadata; null means unknown, never guessed.
function tsRestoreFrameSize(item) {
    tsRestoreNeed(item, ["getProjectMetadata"]);
    try {
        if (ExternalObject.AdobeXMPScript === undefined)
            ExternalObject.AdobeXMPScript = new ExternalObject("lib:AdobeXMPScript");
    } catch (e) {}
    if (typeof XMPMeta !== "function")
        tsRestoreFail("RESTORE_API", "当前 Premiere 无法读取素材尺寸，没有改动任何序列。");
    try {
        var field = new XMPMeta(item.getProjectMetadata()).getProperty(
            "http://ns.adobe.com/premierePrivateProjectMetaData/1.0/", "Column.Intrinsic.VideoInfo");
        var match = /^\D*(\d+)\D+(\d+)/.exec(String(field && field.value !== undefined ? field.value : field || ""));
        if (match && Number(match[1]) > 0 && Number(match[2]) > 0) return [Number(match[1]), Number(match[2])];
    } catch (e) {}
    return null;
}

// Motion's parameters have only localised names: they are taken in their fixed order,
// Position, Scale, Scale Width, Uniform Scale.
function tsRestoreScales(clip) {
    var list = clip.components, i, props = null;
    for (i=0; list && i<list.numItems; i++)
        if (String(list[i].matchName) === "AE.ADBE Motion") { props = list[i].properties; break; }
    if (!props || props.numItems < 4) return null;
    tsRestoreNeed(props[3], ["getValue"]);
    var uniform = props[3].getValue();
    var out = uniform === false || uniform === 0 ? [props[1], props[2]] : [props[1]];
    for (i=0; i<out.length; i++) {
        tsRestoreNeed(out[i], ["isTimeVarying", "getValue", "setValue"]);
        if (out[i].isTimeVarying()) tsRestoreNeed(out[i], ["getKeys", "getValueAtKey", "setValueAtKey"]);
    }
    return out;
}

// Every value a Scale parameter takes: its keyframes, or the one it holds.
function tsRestoreValues(params) {
    var out = [], i, k;
    for (i=0; i<params.length; i++) {
        if (!params[i].isTimeVarying()) { out.push(Number(params[i].getValue())); continue; }
        var keys = params[i].getKeys();
        if (!keys || !keys.length) return null;
        for (k=0; k<keys.length; k++) out.push(Number(params[i].getValueAtKey(keys[k])));
    }
    for (i=0; i<out.length; i++) if (!isFinite(out[i])) return null;
    return out;
}

// What a project item is, before anything about its size is read.
function tsRestoreKind(item) {
    tsRestoreNeed(item, ["isMulticamClip", "isSequence", "getMediaPath", "isOffline"]);
    if (item.isMulticamClip()) return {skip:"multicam"};
    if (item.isSequence()) return {nest:String(item.nodeId)};
    var path = String(item.getMediaPath() || "");
    if (!path) return {skip:"noMedia"};
    // An offline file's metadata may still describe the file that was there before.
    if (item.isOffline()) return {skip:"offline"};
    // Stills and graphics are never converted, so only known video containers go on.
    if (!/\.(mp4|mov|m4v|mxf|mts|m2ts|m2t|ts|avi|mkv|mpg|mpeg|wmv|webm|3gp|r3d|braw|crm)$/i.test(path))
        return {skip:"notVideo"};
    return {path:path, name:path.replace(/^.*[\/\\]/, "")};
}

// Adds the frame size: the one read from the file when the panel has it, else Premiere's VideoInfo,
// which can still describe the file that used to be there.
function tsRestoreSource(item, sizes, refresh) {
    var source = tsRestoreKind(item);
    if (!source.path) return source;
    var real = sizes && sizes.hasOwnProperty(source.path) ? sizes[source.path] : null;
    if (!real) source.size = tsRestoreFrameSize(item);
    else {
        source.size = [Number(real[0]), Number(real[1])];
        if (refresh) try {
            var known = tsRestoreFrameSize(item);
            if (known && (known[0] !== source.size[0] || known[1] !== source.size[1]) &&
                    typeof item.refreshMedia === "function") item.refreshMedia();
        } catch (e) {}
    }
    return source.size ? source : {skip:"noSize"};
}

// Read only: one sequence's Scale targets and the nested sequences its video clips show.
function tsRestoreScan(sequence, name, plan, cache) {
    var node = {sequence:sequence, id:String(sequence.sequenceID), name:name, targets:{}, nests:[]};
    var width = Number(sequence.frameSizeHorizontal), height = Number(sequence.frameSizeVertical);
    var restored = node.name.indexOf(tsRestoreMark) >= 0;
    plan.layout.push([node.id, node.name, width, height]);
    for (var t=0; t<sequence.videoTracks.numTracks; t++) {
        var clips = sequence.videoTracks[t].clips;
        for (var j=0; j<clips.numItems; j++) {
            var clip = clips[j], item = clip.projectItem, source;
            if (!item || (typeof clip.isAdjustmentLayer === "function" && clip.isAdjustmentLayer())) source = {skip:"noMedia"};
            else source = cache["n:" + item.nodeId] || (cache["n:" + item.nodeId] = tsRestoreSource(item, plan.sizes, plan.refresh));
            if (source.skip) { plan.untouched[source.skip]++; continue; }
            if (source.nest) { node.nests.push({t:t, j:j, item:source.nest}); continue; }
            var w = source.size[0], h = source.size[1], size = w + "×" + h;
            if (Math.abs((w / h) / (width / height) - 1) > 0.01) {
                if (Math.max(w, h) <= Math.max(width, height)) { plan.untouched.small++; continue; }
                var shape = plan.shapes["p:" + source.path];
                if (!shape) {
                    shape = plan.shapes["p:" + source.path] = {name:source.name, size:size, clips:0};
                    plan.shape.push(shape);
                }
                shape.clips++;
                continue;
            }
            if (w <= width) { plan.untouched.small++; continue; }
            var params = tsRestoreScales(clip), values = params && tsRestoreValues(params);
            if (!values) { plan.untouched.noMotion++; continue; }
            var factor = width / w, full = true, right = true, i;
            for (i=0; i<values.length; i++) {
                if (values[i] < 99.9) full = false;
                if (Math.abs(values[i] - factor * 100) > 0.1) right = false;
            }
            plan.layout.push([t, j, source.path, size, tsWorkspaceTicks(clip.start), tsWorkspaceTicks(clip.end), values]);
            if (right) { plan.untouched.right++; continue; }
            // A clip that was at 200% or more still looks unconverted in a restored copy: never tick it there.
            // Not a chained ?: — ExtendScript evaluates those from the left.
            var kind = "auto";
            if (!full) kind = "check";
            else if (restored) kind = "again";
            var key = kind + ":" + source.path;
            var line = plan.byKey[key];
            if (!line) {
                line = plan.byKey[key] = {key:key, kind:kind, name:source.name, size:size, factor:factor,
                    clips:0, nested:0, scales:[], keyed:false};
                plan.lines.push(line);
            }
            line.clips++;
            if (node.id !== plan.root) line.nested++;
            if (line.factor !== factor) line.factor = 0;   // sequences of different sizes
            var keyed = false;
            for (i=0; i<params.length; i++) if (params[i].isTimeVarying()) keyed = true;
            if (keyed) line.keyed = true;
            else {
                var shown = values.join(" / "), seen = false;
                for (i=0; i<line.scales.length; i++) if (line.scales[i] === shown) seen = true;
                if (!seen) line.scales.push(shown);
            }
            if (!node.targets[key]) node.targets[key] = [];
            node.targets[key].push({name:String(clip.name || ""), factor:factor, scales:params});
        }
    }
    return node;
}

function tsRestoreNewPlan(root, sizes) {
    return {root:String(root.sequenceID), sizes:sizes, lines:[], byKey:{}, shape:[], shapes:{}, layout:[],
        untouched:{right:0, small:0, notVideo:0, noMedia:0, nested:0, multicam:0, offline:0, noSize:0, noMotion:0}};
}

// Sequences by the project item that stands for them; matched by project item, never by name.
function tsRestoreByItem(project) {
    var byItem = {};
    for (var i=0; i<project.sequences.numSequences; i++) {
        var s = project.sequences[i];
        try { if (s.projectItem) byItem["n:" + s.projectItem.nodeId] = s; } catch (e) {}
    }
    return byItem;
}

// Every sequence reachable from `root`, each once, children before the parents that show them.
function tsRestorePlan(project, root, sizes, refresh) {
    var plan = tsRestoreNewPlan(root, sizes), cache = {}, byItem = tsRestoreByItem(project), state = {};
    plan.refresh = refresh;
    plan.nodes = [];
    function sized(s) { return Number(s.frameSizeHorizontal) > 0 && Number(s.frameSizeVertical) > 0; }
    if (!sized(root)) tsRestoreFail("RESTORE_API", "读不到当前序列的画面大小，没有改动任何序列。");
    function visit(sequence, depth) {
        var id = String(sequence.sequenceID);
        state["id:" + id] = "open";
        var node = tsRestoreScan(sequence, String(sequence.name), plan, cache), nests = [];
        for (var n=0; n<node.nests.length; n++) {
            var nest = node.nests[n], child = byItem["n:" + nest.item];
            // A merged clip, a sequence that cannot be found or read, or one that contains itself.
            if (!child || depth > 50 || state["id:" + child.sequenceID] === "open" || !child.videoTracks || !sized(child)) {
                plan.untouched.nested++;
                continue;
            }
            nest.child = String(child.sequenceID);
            if (!state["id:" + nest.child]) visit(child, depth + 1);
            var clip = sequence.videoTracks[nest.t].clips[nest.j];
            plan.layout.push([id, nest.t, nest.j, nest.child, tsWorkspaceWhere(clip)]);
            nests.push(nest);
        }
        node.nests = nests;
        state["id:" + id] = "done";
        plan.nodes.push(node);
    }
    visit(root, 0);
    return plan;
}

function tsRestoreActive() {
    var p = app.project;
    if (!p || !p.path) tsRestoreFail("NO_PROJECT", "请先在 Premiere 打开并保存一个工程。");
    var s = p.activeSequence;
    if (!s || !s.sequenceID || !s.videoTracks) tsRestoreFail("NO_SEQUENCE", "请先在 Premiere 打开要处理的时间线序列。");
    return {project:p, sequence:s};
}

// The active sequence and its plan, after every check that must pass before anything is written.
function tsRestoreRead(sizes, refresh) {
    var active = tsRestoreActive(), p = active.project, s = active.sequence;
    tsRestoreNeed(s, ["clone"]);
    tsRestoreNeed(p, ["openSequence", "deleteSequence"]);
    var plan = tsRestorePlan(p, s, sizes, refresh);
    for (var n=0; n<plan.nodes.length; n++) {
        tsRestoreNeed(plan.nodes[n].sequence, ["clone"]);
        if (plan.nodes[n].nests.length && typeof Time !== "function")
            tsRestoreFail("RESTORE_API", "当前 Premiere 缺少脚本接口 Time，没有改动任何序列。");
    }
    var data = tsWorkspaceJSON(plan.layout), hash = 5381;
    for (var i=0; i<data.length; i++) hash = ((hash << 5) + hash + data.charCodeAt(i)) | 0;
    return {project:p, sequence:s, plan:plan, stamp:data.length + ":" + hash};
}

// Every clip's place on every track, picture and sound.
function tsRestoreLayout(sequence) {
    var out = [], groups = [sequence.videoTracks, sequence.audioTracks];
    for (var g=0; g<2; g++)
        for (var t=0; t<groups[g].numTracks; t++) {
            var clips = groups[g][t].clips;
            out.push(clips.numItems);
            for (var j=0; j<clips.numItems; j++) out.push(tsWorkspaceWhere(clips[j]));
        }
    return out.join(";");
}

// Point the copied parent's nested clips at the copied children; false when anything else would change.
function tsRestoreSwap(sequence, swaps) {
    try {
        var before = tsRestoreLayout(sequence);
        for (var i=0; i<swaps.length; i++) {
            var swap = swaps[i], clips = sequence.videoTracks[swap.t].clips, total = clips.numItems;
            var scale = function () {
                var params = tsRestoreScales(clips[swap.j]);
                return params ? String(tsRestoreValues(params)) : "";
            };
            var was = scale();
            if (String(clips[swap.j].projectItem.nodeId) !== swap.from) return false;
            if (!tsWorkspacePut(clips, swap.j, swap.item, tsWorkspaceWhere(clips[swap.j])) ||
                    clips.numItems !== total || scale() !== was) return false;
        }
        return tsRestoreLayout(sequence) === before;
    } catch (e) { return false; }
}

function tsRestoreError(err) {
    return err && err.restore ? tsWorkspaceJSON(err.restore) :
        tsWorkspaceError("RESTORE_ERROR", "无法复原画面大小，原序列没有改动。如项目里多出一条序列副本，请检查后删掉。", err);
}

// Multiply one parameter and read it back; keyframes keep their times.
function tsRestoreMultiply(param, factor) {
    function near(a, b) { return Math.abs(Number(a) - b) <= 0.001; }
    if (!param.isTimeVarying()) {
        var value = Number(param.getValue());
        if (!isFinite(value)) return false;
        param.setValue(value * factor, true);
        return near(param.getValue(), value * factor);
    }
    var keys = param.getKeys(), want = [], ticks = [], i, ok = true;
    if (!keys || !keys.length) return false;
    // Read all of them first, so no new value can leak into a later read.
    for (i=0; i<keys.length; i++) {
        want.push(Number(param.getValueAtKey(keys[i])) * factor);
        ticks.push(String(keys[i].ticks));
        if (!isFinite(want[i])) return false;
    }
    for (i=0; i<keys.length; i++) param.setValueAtKey(keys[i], want[i], true);
    var after = param.getKeys();
    if (!after || after.length !== keys.length) return false;
    for (i=0; i<after.length; i++)
        if (String(after[i].ticks) !== ticks[i] || !near(param.getValueAtKey(after[i]), want[i])) ok = false;
    return ok;
}

// The video files shown in the active sequence and everything nested in it, for the panel to measure.
function timeSyncRestoreMediaPaths() {
    try {
        var active = tsRestoreActive(), byItem = tsRestoreByItem(active.project);
        var queue = [active.sequence], seen = {}, items = {}, listed = {}, paths = [];
        seen["id:" + active.sequence.sequenceID] = true;
        for (var n=0; n<queue.length; n++) {
            var tracks = queue[n].videoTracks;
            for (var t=0; t<tracks.numTracks; t++) {
                var clips = tracks[t].clips;
                for (var j=0; j<clips.numItems; j++) {
                    var item = clips[j].projectItem;
                    if (!item || items["n:" + item.nodeId]) continue;
                    items["n:" + item.nodeId] = true;
                    var source = tsRestoreKind(item);
                    if (source.path && !listed["p:" + source.path]) {
                        listed["p:" + source.path] = true;
                        paths.push(source.path);
                    }
                    var child = source.nest ? byItem["n:" + source.nest] : null;
                    if (child && child.videoTracks && !seen["id:" + child.sequenceID]) {
                        seen["id:" + child.sequenceID] = true;
                        queue.push(child);
                    }
                }
            }
        }
        return tsWorkspaceJSON({ok:true, paths:paths});
    } catch (err) { return tsRestoreError(err); }
}

// sizes: {path:[width, height]} as read from the files; may be empty.
function timeSyncRestoreScaleCheck(sizes) {
    try {
        var found = tsRestoreRead(sizes, true), plan = found.plan, p = found.project;
        return tsWorkspaceJSON({ok:true, projectPath:String(p.path), documentId:String(p.documentID || ""),
            sequenceId:String(found.sequence.sequenceID), name:String(found.sequence.name),
            width:Number(found.sequence.frameSizeHorizontal), height:Number(found.sequence.frameSizeVertical),
            lines:plan.lines, shape:plan.shape, untouched:plan.untouched, stamp:found.stamp});
    } catch (err) { return tsRestoreError(err); }
}

// keys: the lines the owner left ticked, at whatever depth their clips are.
function timeSyncRestoreScaleApply(projectPath, documentId, sequenceId, stamp, keys, sizes) {
    var p = app.project, copies = [], originalId = "";
    // Remove every unfinished copy, parents first, and put the original back on screen.
    function discard() {
        var left = [];
        for (var i=copies.length-1; i>=0; i--) {
            var removed = false;
            try { removed = !!p.deleteSequence(copies[i]); } catch (e) {}
            if (removed) continue;
            try { copies[i].name = String(copies[i].name) + "（复原未完成，可删除）"; } catch (e) {}
            left.push(String(copies[i].name));
        }
        copies = [];
        try { p.openSequence(originalId); } catch (e) {}
        return left.join("」「");
    }
    try {
        var found = tsRestoreRead(sizes), s = found.sequence, plan = found.plan;
        p = found.project;
        originalId = String(s.sequenceID);
        var stale = "检查之后工程、序列或片段有变化，没有改动；请重新检查。";
        if (String(p.path) !== projectPath || String(p.documentID || "") !== documentId ||
                originalId !== sequenceId || found.stamp !== stamp)
            return tsWorkspaceError("STALE", stale);
        var i, j, k, n;
        for (i=0; i<keys.length; i++) if (!plan.byKey[keys[i]]) return tsWorkspaceError("STALE", stale);
        // A sequence is copied when it has a ticked clip or shows a sequence that is copied.
        var needed = {}, work = [], expected = 0;
        for (n=0; n<plan.nodes.length; n++) {
            var node = plan.nodes[n], rows = 0, nests = [];
            for (i=0; i<keys.length; i++) if (node.targets[keys[i]]) rows += node.targets[keys[i]].length;
            for (i=0; i<node.nests.length; i++) if (needed["id:" + node.nests[i].child]) nests.push(node.nests[i]);
            expected += rows;
            if (rows || nests.length) { needed["id:" + node.id] = true; work.push({node:node, rows:rows, nests:nests}); }
        }
        if (!expected) return tsWorkspaceError("RESTORE_INPUT", "没有勾选要改的文件，没有改动。");
        var taken = {}, originals = [];
        for (i=0; i<p.sequences.numSequences; i++) taken["n:" + String(p.sequences[i].name)] = true;
        var made = {}, problems = [], changed = 0;
        function failed(name, missing) {
            return tsWorkspaceJSON({ok:true, made:false, sequence:name, problems:problems, missing:missing,
                leftover:discard()});
        }
        for (n=0; n<work.length; n++) {
            var step = work[n], original = step.node.sequence, base = step.node.name;
            originals.push({sequence:original, name:base});
            // Premiere names the copy itself: it is the one whose ID was not there before.
            var before = {}, fresh = [];
            for (i=0; i<p.sequences.numSequences; i++) before["id:" + String(p.sequences[i].sequenceID)] = true;
            original.clone();
            for (i=0; i<p.sequences.numSequences; i++)
                if (!before["id:" + String(p.sequences[i].sequenceID)]) fresh.push(p.sequences[i]);
            if (fresh.length !== 1) {
                discard();
                return tsWorkspaceError("RESTORE_CLONE", "无法确认复制出的序列，没有改动缩放。请检查项目面板有没有多出的副本。");
            }
            var copy = fresh[0];
            copies.push(copy);
            // Judged under the original's name, so each clip falls on the same line as at the check.
            var targets = tsRestoreScan(copy, base, tsRestoreNewPlan(copy, sizes), {}).targets, done = 0, wrong = problems.length;
            for (i=0; i<keys.length; i++) {
                if (!step.node.targets[keys[i]]) continue;
                var list = targets[keys[i]] || [];
                for (j=0; j<list.length; j++) {
                    var fine = true;
                    for (k=0; k<list[j].scales.length; k++) {
                        try { if (!tsRestoreMultiply(list[j].scales[k], list[j].factor)) fine = false; } catch (e) { fine = false; }
                    }
                    if (fine) done++; else problems.push(list[j].name);
                }
            }
            changed += done;
            if (problems.length > wrong || done !== step.rows)
                return failed(base, step.rows - done - (problems.length - wrong));
            var name = base + tsRestoreMark + "）", number = 1;
            while (taken["n:" + name]) name = base + tsRestoreMark + " " + (++number) + "）";
            taken["n:" + name] = true;
            copy.name = name;
            if (String(copy.name) !== name) throw Error("name");
            var swaps = [];
            for (i=0; i<step.nests.length; i++) {
                var nest = step.nests[i], child = made["id:" + nest.child];
                if (!child.projectItem) return failed(base, 0);
                swaps.push({t:nest.t, j:nest.j, from:nest.item, item:child.projectItem});
            }
            if (swaps.length && !tsRestoreSwap(copy, swaps)) return failed(base, 0);
            made["id:" + step.node.id] = copy;
        }
        for (i=0; i<originals.length; i++)
            if (String(originals[i].sequence.name) !== originals[i].name) throw Error("name");
        var top = made["id:" + originalId], copyId = String(top.sequenceID), result = String(top.name);
        var count = copies.length - 1;
        copies = [];
        var opened = false;
        try {
            p.openSequence(copyId);
            opened = !!p.activeSequence && String(p.activeSequence.sequenceID) === copyId;
        } catch (e) {}
        return tsWorkspaceJSON({ok:true, made:true, name:result, original:String(s.name), opened:opened,
            changed:changed, nested:count});
    } catch (err) {
        if (copies.length) discard();
        return tsRestoreError(err);
    }
}
