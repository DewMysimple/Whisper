---
type: knowledge
status: active
kind: architecture
importance: high
updated: 2026-12-22
topic: decisions-index
source_logs:
  - "[[日志/2026-12-22-Whisper更名与Qwen单引擎接管]]"
  - "[[日志/2026-09-20-硬件优化与工作台统一及便携版更新]]"
  - "[[日志/2026-09-20-模型与参数工作台及参数公开]]"
  - "[[日志/2026-08-23-项目记忆重建]]"
supersedes: null
---

# 工程决策

当前采用的高影响决策：

- [[决策/ADR-001-Tauri-React-Python-Worker|ADR-001：Tauri 2 + React/TypeScript + Python Worker]]
- [[决策/ADR-002-桌面入口与IPC边界|ADR-002：桌面入口与 IPC 边界]]
- [[决策/ADR-003-UI跨阶段同步门禁|ADR-003：UI 跨阶段同步门禁]]
- [[决策/ADR-004-模型与参数工作台|ADR-004：模型与参数工作台]]
- [[决策/ADR-005-硬件执行设置与工作台|ADR-005：硬件执行设置与工作台]]
- [[决策/ADR-007-Whisper独立产品与Qwen推理边界|ADR-007　独立字幕产品与 Qwen 推理边界]]

决策状态：`proposed` 表示候选，`active` 表示当前采用，`superseded`/`deprecated` 表示不再作为当前依据。新决策替代旧决策时保留旧页面并填写 `supersedes`。
