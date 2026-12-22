# Whisper 文档

## 当前文档

- [升级与旧入口迁移](migration/legacy_entrypoints.md)
- [本机批量转录与 MCP](automation.md)
- [Codex 课程整理模板](codex-course-notes.md)
- [Qwen 本地安装、模型与硬件](development/qwen_asr.md)
- [四预设的推理与排版规则](development/transcription_calibration.md)
- [固定语料与性能基准](development/quality_benchmark.md)
- [持续集成与真实 Windows/GPU 验收](development/continuous_integration.md)
- [当前架构](architecture/current_architecture.md)
- [ADR-0001：Tauri 2 + React/TypeScript + Python Worker 桌面架构](architecture/adr/0001-tauri-react-python-worker.md)
- [扩展开发指南](development/extension_guide.md)
- [定期工程维护指南](development/maintenance_guide.md)
- [Windows 发布与成品目录](../tools/release/README.md)
- [仓库资料与产物策略](repository_policy.md)

## 历史执行资料

- [批次 3 Tauri/React 工程骨架执行报告](../wiki-memory/历史归档/20-第二阶段-Tauri桌面架构迁移/批次3-TauriReact工程骨架/执行报告.md)
- [批次 4 Tauri Worker 真实链路执行报告](../wiki-memory/历史归档/20-第二阶段-Tauri桌面架构迁移/批次4-TauriWorker真实链路/执行报告.md)
- [批次 5 产品体验与诊断执行报告](../wiki-memory/历史归档/20-第二阶段-Tauri桌面架构迁移/批次5-产品体验与诊断/执行报告.md)
- [批次 6 Windows 打包、安装与便携验证执行报告](../wiki-memory/历史归档/20-第二阶段-Tauri桌面架构迁移/批次6-Windows打包安装与便携验证/执行报告.md)
- [批次 7 正式切换与 PyQt5 退役执行报告](../wiki-memory/历史归档/20-第二阶段-Tauri桌面架构迁移/批次7-正式切换与PyQt5退役/执行报告.md)

上方“批次”报告及 `archive/` 保存历史验收、单体架构诊断、图表和旧脚本说明，只用于追溯，不代表当前代码结构或推荐调用方式。

需求原文保存在 `wiki-memory/历史归档/90-原始需求/`，项目当前记忆位于 `wiki-memory/`，历史执行证据位于 `wiki-memory/历史归档/`。这些内容属于审计与交接资料，不与当前开发文档混放。
