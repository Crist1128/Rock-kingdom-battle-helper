# capture-agent

洛克王国世界识屏捕获 Agent 原型。

当前阶段只验证 **Rust + Windows Graphics Capture** 首选路线是否可行：

- 检查本机是否支持 Windows Graphics Capture；
- 枚举当前可见窗口，后续用于锁定游戏窗口；
- 暂不读取游戏帧、不识别、不写入后端事件流。

## 环境要求

- Windows 10/11；
- Rust stable `x86_64-pc-windows-msvc`；
- 当前 Codex/PowerShell 会话需要能访问 `cargo.exe`。

如果 `cargo` 不在 PATH，可在当前 PowerShell 临时追加：

```powershell
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
```

## 常用命令

```powershell
cd tools/capture-agent
cargo check
cargo run -- env-check
cargo run -- list-windows
cargo run -- list-windows 洛克
cargo run -- probe-window 洛克 ..\..\data\capture_agent
```

`env-check` 输出 `Windows Graphics Capture 支持: yes` 时，说明可以继续进入稳定帧流 PoC。

也可以从仓库根目录运行：

```powershell
scripts\test_capture_agent.cmd 洛克
```

`probe-window` 会匹配首个标题包含关键词的可见窗口，并写出：

- `data/capture_agent/status.json`
- `data/capture_agent/latest_capture.png`

当前单帧截图使用 GDI 窗口 DC 做读取探针，用于快速确认游戏窗口能否被系统读到；稳定高频帧流仍计划接 Windows Graphics Capture 帧池。

## 后续路线

1. 用窗口标题或进程信息锁定游戏窗口。
2. 接入 Windows Graphics Capture 帧池。
3. 在 Agent 内部完成固定 ROI 裁剪和变化检测。
4. 只把 ROI 小图、识别摘要或调试图路径传给现有 FastAPI 后端。

不要把高频完整帧写入 SQLite，也不要让前端长时间处理完整视频流。
