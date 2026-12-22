# ADR-0001: Tauri 2 + React/TypeScript + Python Worker 桌面架构

- 状态：`Accepted`
- 决策日期：2026-07-15
- 实现状态：`Implemented`
- 决策范围：Windows 桌面表现层与进程边界

## 背景

迁移前的 PyQt5 GUI 通过 `QProcess` 启动短生命周期 CLI，每次任务结束后进程和模型一起退出。桌面层需要支持任务队列、模型复用和可独立交付的 Windows EXE。选择受控常驻 Worker 以保留 Python 转录核心和本地离线运行能力。当前推理与发布细节见[当前架构](../current_architecture.md)。

## 决策

采用以下目标架构：

```mermaid
flowchart LR
    UI["React + TypeScript<br/>Tauri WebView2"] -->|"typed command"| Host["Tauri 2 / Rust Host"]
    Host -->|"versioned stdin/stdout IPC"| Worker["Persistent Python Worker"]
    Worker --> Core["domain + application"]
    Worker --> Infra["ASR adapter + hardware + files"]
    Worker -->|"machine-readable events"| Host
    Host -->|"validated desktop events"| UI
```

### 桌面形态

- 正式产品是本地 Windows EXE。
- 正式支持范围仅为 Windows 11 x64；Windows 10 不支持且不做兼容验证。
- React/TypeScript 仅渲染于 Tauri 内嵌 WebView2。
- 不打开外部浏览器，不要求用户访问 URL。
- 不使用 Gradio、Streamlit、NiceGUI。
- 正式产品不启动 FastAPI、localhost HTTP 或 WebSocket 服务；开发期允许 Tauri 通过固定 loopback Vite/HMR 服务加载 React 源码。

### 职责边界

- React/TypeScript：视图、交互、动画、任务状态、主题、图表和可访问性。
- Tauri/Rust：窗口、原生对话框、权限、生命周期、IPC 校验、Worker 监管和安装边界。
- Python Worker：模型、CUDA、转录、后处理、输出、健康状态和结构化任务事件。
- 现有 Python `domain/application/infrastructure`：继续作为业务和推理事实来源。

Rust 不实现转录算法，不复制 preset 和后处理规则，不直接操作推理库。前端不得直接执行任意 shell，也不得通过解析中文展示字符串判断状态。

### 进程与 IPC

- Tauri 以受控 sidecar 方式启动一个常驻 Python Worker。
- 正式协议优先使用 stdin/stdout 上的版本化 JSON 消息。
- Worker stdout 只输出协议；日志写 stderr 或滚动日志文件。
- Tauri 校验 Worker 消息后再向前端转发。
- 文件路径以结构化字符串字段传递，不拼接 shell 命令。
- 协议 schema、command/event/error code 在批次 1 实现，本 ADR 不创建运行时代码。

Tauri 官方将外部可执行文件称为 sidecar，并明确支持把 Python CLI/PyInstaller 产物作为外部二进制嵌入；sidecar 权限需通过 capabilities 精确声明。

### 入口切换

Python CLI 始终保持可用。批次 7 已退役 PyQt5 与 VBS，桌面入口为 Tauri EXE。

## 结果

正面结果：

- 复用稳定 Python 核心，不扩大算法回归面。
- 获得 React/TypeScript 的组件、样式、动画和测试生态。
- 常驻 Worker 可以复用模型并形成清晰的崩溃、取消和关闭边界。
- Tauri 权限和 sidecar 管理比在正式产品中开放本地服务端口更符合单机离线产品；开发用 Vite 端口不进入 Release。

代价与风险：

- 工程增加 TypeScript 和 Rust 两种语言。
- Worker、CUDA DLL、模型和 WebView2 的打包需要独立验证。
- 跨语言契约必须版本化，并维护一致性测试。
- 新旧 GUI 共存期间需要明确入口和回退策略。

## 发布边界

- Worker 使用 PyInstaller onedir。安装钩子校验 setup 相邻介质，并将直接模型快照复制到 `_internal/models/`。
- WebView2 使用安装介质相邻的微软签名 x64 离线安装器，由 NSIS 钩子受控执行。安装范围为 current-user。
- 完整便携目录为 `dist/Whisper/`，技术运行时与清单位于 `_internal/`。ZIP 按需生成。详见[发布指南](../../../tools/release/README.md)。

## 被拒绝或暂不采用的方案

- 深度重做 PyQt5/PySide6 Widgets：不能满足网页前端技术生态目标。
- Electron + React：可行，但当前优先选择更轻的 Tauri 桌面宿主。
- FastAPI + 浏览器：不符合本地独立桌面窗口和受控 IPC 目标。
- Gradio/Streamlit/NiceGUI：不作为正式产品表现层。
- Rust 重写推理核心：收益不足且显著放大回归风险。

## 参考

- [Tauri 2 prerequisites](https://v2.tauri.app/start/prerequisites/)
- [Tauri 2 embedding external binaries](https://v2.tauri.app/develop/sidecar/)
- [Tauri 2 Windows installer](https://v2.tauri.app/distribute/windows-installer/)
- [Microsoft WebView2 distribution](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)
