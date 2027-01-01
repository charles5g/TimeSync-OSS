# TimeSync

本仓库提供 TimeSync 2.0.7 的源码。安装说明适用于自行构建的安装包，构建步骤见 [packaging/README.md](packaging/README.md)。

多机位声音同步工具：只按**声音**对齐机位和录音。一个安装包包含三部分，共用同一个引擎，不需要另装 Python 或 FFmpeg。

- **TimeSync 独立软件**：拖入素材文件夹，点「一键同步」，导出 Premiere Pro、DaVinci Resolve 和 Final Cut Pro 能导入的时间线文件，保存在「影片/TimeSync」。
- **Premiere Pro 面板**：同步文件夹，或直接同步当前序列；「复原画面大小」在代理换回原片后，按序列大小换算每段的缩放（含嵌套），另外生成新序列。
- **DaVinci Resolve Studio 插件**：同步文件夹，或同步当前时间线。

## 同步结果

- 每台机器、每条录音各自计算时钟。同一文件夹里的不同机身按文件名前缀区分；时钟相差很大的录音会按声音在整段里查找位置。
- 内录整条保留、不静音。找不到相同声音的录音不会放入，并说明原因。
- 片段分为四类：声音已对齐；同时在拍但声音不同，已按时间放好；没把握，用橙色标出；当时只有一个机位在录。
- 可按时间段生成分段序列。

原素材只读取，不修改、不复制。

## TimeSync 2.0.7 安装（macOS 13 或更新版本，Apple 芯片）

1. 退出 Premiere Pro 和 DaVinci Resolve。
2. 双击 `.pkg` 安装，新版本直接覆盖旧版本。安装包未签名，如被系统拦截，在「系统设置 → 隐私与安全性」中点「仍要打开」。
3. 打开方式：
   - 独立软件：「应用程序 → TimeSync」
   - Premiere Pro：「窗口 → 扩展 → TimeSync」
   - DaVinci Resolve Studio：「工作区 → 工作流程整合 → TimeSync」

卸载脚本是 `packaging/install/uninstall.sh`。

构建后可用 [验证脚本](packaging/verify_app.py) 检查安装包或便携版，按文末步骤运行源码测试。

**兼容性评估**以 macOS 13 的包内二进制最低部署目标和 Premiere 23.0–99.9 的 CEP 声明为基础。「复原画面大小」在 Premiere 2026 实机验证过。macOS 13 实机安装、Premiere 24/25 的真实加载与导入、达芬奇插件加载仍待试用确认。详见 [Premiere 24/25 API 清单](packaging/premiere-compatibility.md)。Final Cut Pro XML 经格式检查，早期版本也曾在 DaVinci Resolve 验证导入。

## 目录

- `app/` 独立软件
- `plugin/` 共用界面和 Premiere 脚本
- `resolve/` DaVinci Resolve 插件
- `engine/` 声音匹配与求解
- `export/` 时间线、分段和各格式输出
- `packaging/` 引擎、软件和安装包的构建，见 `packaging/README.md`
- `tools/` 开发用安装脚本；`relink_prproj_copy.py` 为旧工程的副本补回音画链接
- `tests/` 自动测试，只用合成素材

## 测试

使用 `packaging/python-version` 指定的 Python，并确保能从命令行运行 FFmpeg 和 FFprobe。旧工程修复工具及其测试还需要 lxml。

```sh
python -m pip install -r packaging/requirements.txt lxml==6.2.1
PYTHONPATH=tests:. python -m unittest discover -s tests
for t in tests/*.cjs; do case "$t" in tests/replay-*) continue ;; esac; node "$t"; done
```

`tests/replay-*.cjs` 用无界面 Chrome 回放整个面板并检查排版，用法见各文件开头。

## 许可

TimeSync 自有源码和随附文档采用 [MIT 许可证](LICENSE)，版权归 charles5g 所有。再分发时请保留版权声明和许可文本。

构建或运行时使用的第三方组件各自遵循其原有许可。FFmpeg 和 FFprobe 的构建配置采用 LGPL 2.1 或更高版本。分发自行构建的程序时，请另行核对对应版本的源码提供义务及授权声明，包括 Electron 随附的 `LICENSE` 和 `LICENSES.chromium.html`。详见[构建说明](packaging/README.md)和 [Python 依赖清单](packaging/requirements.txt)。

Adobe Premiere Pro 和 DaVinci Resolve 的宿主软件及 SDK 遵循各自的许可。Resolve 插件所需的 `WorkflowIntegration.node` 来自本机的 Resolve 安装，本仓库未附带该文件。
