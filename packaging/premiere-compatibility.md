# Premiere Pro 24.x / 25.x 兼容清单

Adobe 将 24.x 放在 CEP 11 运行时范围内，25.0 切换到 CEP 12。面板声明的宿主范围是 `[23.0,99.9]`，最低运行时是 CSXS 11.0。该范围让未来版本尝试加载，表中的 API 根据公开文档与模拟测试评估。Adobe 未发布覆盖每个 24.x 和 25.x 小版本的 ExtendScript API 矩阵。

资料：[Adobe CEP 12 Cookbook 的宿主与运行时表](https://github.com/Adobe-CEP/CEP-Resources/blob/master/CEP_12.x/Documentation/CEP%2012%20HTML%20Extension%20Cookbook.md)、[Adobe CEP 11 发行说明](https://github.com/Adobe-CEP/CEP-Resources/releases)、[Adobe PProPanel 样例](https://github.com/Adobe-CEP/Samples/tree/master/PProPanel)。

| 宿主或对象 | `host.jsx` 使用的成员 | Premiere 24.x | Premiere 25.x | 缺失或失败时 | 依据 |
| --- | --- | --- | --- | --- | --- |
| Application | `app.project`、`app.version`、`app.path` | 文档列出 | 文档列出 | 无工程时不读写。路径或 EPR 无法确认时跳过旧核对工具的 WAV 导出 | [Application](https://ppro-scripting.docsforadobe.dev/application/application/) |
| Project | `activeSequence`、`documentID`、`name`、`path`、`rootItem`、`sequences`、`numSequences`、`importFiles`、`openSequence`、`save` | 文档列出 | 文档列出 | 工程路径和身份不一致时中止。读写失败时提示检查当前工程，避免重复导入 | [Project](https://ppro-scripting.docsforadobe.dev/general/project/)、[SequenceCollection](https://ppro-scripting.docsforadobe.dev/collection/sequencecollection/) |
| Project，临时设置序列 | `createNewSequenceFromClips`、`deleteSequence` | 文档列出，逐小版本未确认 | 文档列出，逐小版本未确认 | 两者齐备才建临时序列。失败时保留 XML 结果 | [Project](https://ppro-scripting.docsforadobe.dev/general/project/) |
| Sequence，结构 | `audioTracks`、`videoTracks`、`end`、`frameSizeHorizontal`、`frameSizeVertical`、`name`、`projectItem`、`sequenceID`、`timebase` | 文档列出 | 文档列出 | 读不到必要身份或时间信息时阻止对应操作 | [Sequence](https://ppro-scripting.docsforadobe.dev/sequence/sequence/) |
| Sequence，区间和播放头 | `getInPointAsTime`、`getOutPointAsTime`、`getInPoint`、`getOutPoint`、`setInPoint`、`setOutPoint`、`getPlayerPosition`、`setPlayerPosition` | 文档列出 | 文档列出 | 优先用 Time，必要时从秒值读取。缺失分段所需成员时先中止，创建子序列失败时仍尝试恢复入出点 | [Sequence](https://ppro-scripting.docsforadobe.dev/sequence/sequence/)、[Time](https://ppro-scripting.docsforadobe.dev/other/time/) |
| Sequence，选区、输出和设置 | `getSelection`、`exportAsMediaDirect`、`createSubsequence`、`getSettings`、`setSettings`、`videoFrameRate`、`videoFrameWidth`、`videoFrameHeight`、`previewFrameWidth`、`previewFrameHeight` | 文档列出，色彩字段行为逐小版本未确认 | 文档列出，色彩字段行为逐小版本未确认 | 缺少选区读取时禁用选区操作，定位仍可用。缺少导出、分段或设置接口时只跳过对应操作并提示 | [Sequence](https://ppro-scripting.docsforadobe.dev/sequence/sequence/) |
| Track 与集合 | `clips`、`isMuted`、`numTracks`、`numItems`、索引访问 | 文档列出 | 文档列出 | 快照可在无法读取静音状态时继续。访问必要集合失败时安全返回 | [Track](https://ppro-scripting.docsforadobe.dev/sequence/track/)、[Collection](https://ppro-scripting.docsforadobe.dev/collection/collection/) |
| TrackItem | `name`、`nodeId`、`start`、`end`、`inPoint`、`outPoint`、`disabled`、`projectItem`、`mediaType`、`components`、`getSpeed`、`isSpeedReversed`、`setSelected` | 文档列出，替换 `projectItem` 的行为需验证 | 文档列出，替换 `projectItem` 的行为需验证 | 速度未知仍记录未知。定位可只移动播放头。替换素材后读回位置和身份，失败时尝试恢复原项并提示 | [TrackItem](https://ppro-scripting.docsforadobe.dev/item/trackitem/) |
| ProjectItem | `children`、`nodeId`、`name`、`type`、`ProjectItemType.BIN`、`createBin`、`deleteBin`、`moveBin`、`getMediaPath`、`isSequence`、`isOffline`、`changeMediaPath` | 文档列出 | 文档列出 | 枚举缺失用类型值 2。路径缺失跳过分析。媒体重新读取失败保留现有项。清理和移动素材箱失败时不重试破坏性操作 | [ProjectItem](https://ppro-scripting.docsforadobe.dev/item/projectitem/) |
| ProjectItem，特殊媒体 | `isMulticamClip`、`isMergedClip` | 文档列出，逐小版本未确认 | 文档列出，逐小版本未确认 | 无法判定普通素材时不拿该项作为同路径的自动替换来源 | [ProjectItem](https://ppro-scripting.docsforadobe.dev/item/projectitem/) |
| ProjectItem，色彩 | `getColorSpace`、`name`、`primaries`、`transferCharacteristic` | 早期公开 API，逐小版本未确认 | 文档列出，逐小版本未确认 | 检查方法与返回对象，异常或空值记为未核验。素材同步保留，并提示人工确认色彩 | [Adobe 接口发布说明](https://community.adobe.com/questions-729/new-projectitem-property-in-api-allows-you-to-return-a-clip-s-colorspace-properties-and-lutid-1386013)、[ProjectItem](https://ppro-scripting.docsforadobe.dev/item/projectitem/) |
| Component / ComponentParam | `matchName`、`properties`、`displayName`、`isTimeVarying`、`getValue`、`setValue` | 文档列出，匹配的内置组件随素材变化 | 文档列出，匹配的内置组件随素材变化 | 仅复制匹配的静态内置参数并读回。接口失败时保留结果并提示未恢复 | [Component](https://ppro-scripting.docsforadobe.dev/sequence/component/)、[ComponentParam](https://ppro-scripting.docsforadobe.dev/sequence/componentparam/) |
| ExtendScript 基础运行时 | `new File`、`fsName`、`exists`、`alias`、`resolve`、`new Time`、`seconds`、`ticks`、`JSON.stringify` | 内建对象，JSON 视宿主环境 | 内建对象，JSON 视宿主环境 | 无法解析别名就用原路径。缺少 JSON 时用 ES3 序列化。无 Time 接口时不改分段 | [File](https://extendscript.docsforadobe.dev/file-system-access/file-object/)、[Time](https://ppro-scripting.docsforadobe.dev/other/time/) |

共用界面以 Chromium 88 和 Node 15.9 为兼容目标。界面用显式根类代替 `:has()`。脚本使用 Chromium 88 已提供的可选链、空值合并、BigInt、`replaceChildren()`、`replaceAll()`、ResizeObserver、Pointer Events 和 Canvas 2D。样式依赖 Grid、Flex gap、`:is()`、CSS 自定义属性和 `min()/clamp()`。不识别装饰性 `text-wrap` 时使用默认换行。CEP 路径使用 `cep.fs`、`cep.process` 和 `__adobe_cep__`，不直接加载 Node 模块。宿主 ExtendScript 单独保持 ES3 语法。参考 [Chromium 88 平台](https://developer.chrome.com/blog/new-in-chrome-88/) 和 [Node.js 15.9](https://nodejs.org/en/blog/release/v15.9.0)。

面板只显示应用产生的固定错误文案。原始异常、引擎报告的错误详情、失败素材名和本地路径不进入错误提示。Premiere 版本取 CEP 宿主数据，macOS 版本取系统版本文件，读不到时显示「未知」。

模拟覆盖旧宿主版本值、缺少预设、选区、色彩与临时序列能力，以及底层错误脱敏。24.x / 25.x 的 CEP 加载、XML 导入、色彩、分段和旧核对工具的预设发现仍需朋友在真实宿主验证。

错误提示的版本行下方显示短诊断。Premiere 传递固定操作码和可用的数字错误编号、行号。色彩回退使用独立步骤码，例如 `MEDIA_COLOR`、`MEDIA_RELINK` 和 `MEDIA_SETTINGS`。引擎任务可报告退出码或终止信号，异常记录只包含类名及 TimeSync 内部模块和行号。缺少引擎或无执行权限分别显示 `ENGINE_NOT_FOUND` 和 `ENGINE_NOT_EXECUTABLE`。若进程未留下可用退出状态，面板显示 `ENGINE_STATUS`。
