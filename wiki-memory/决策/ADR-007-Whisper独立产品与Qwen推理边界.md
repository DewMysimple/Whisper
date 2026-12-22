---
title: ADR-007-Whisper独立产品与Qwen推理边界
type: decision
status: active
kind: architecture
importance: high
updated: 2026-12-22
topic: independent-subtitle-qwen-only
source_logs:
  - "[[日志/2026-12-22-Whisper更名与Qwen单引擎接管]]"
supersedes: "[[决策/ADR-006-多后端本地识别与Qwen适配]]"
---

# ADR-007　Whisper 独立产品与 Qwen 推理边界

用户选择长期保持引擎可替换的字幕产品，当前只研发与交付 Qwen。产品名 Whisper，与已退役的 OpenAI 模型家族分开管理。

- 应用依赖中立的转录接口，适配器在 infrastructure 组合。新增模型族须有独立验收，不维护未使用的第二套推理实现。
- 仅提供 Qwen3-ASR 1.7B（默认）、0.6B（轻量），共用 ForcedAligner 0.6B。四个预设控制文本后处理，识别默认自动检测语言。模型和参数分别由 Python 注册表投影到 Web、Host 与 v1 schema。
- 设备由 PyTorch 探测。音频使用 PyAV 与 Silero VAD 的 16 kHz sequence ONNX。转录模型、对齐模型均只读取本地快照，无自动下载。
- 移除旧引擎、量化精度、翻译、二次识别与旧专属参数。命令与生命周期保留 v1，新请求拒绝已退役的模型与选项。旧记录可读，不把旧任务静默换模型重跑。
- 产品与安装入口统一为 Whisper。保留 Python 导入路径、旧 CLI 别名、Tauri identifier、配置键、自动化账本位置和个人插件 ID，避免丢失历史。打包必须同时更新前端、Host、Worker、CLI 与模型目录。

详见 [[知识/模块/Python转录核心]]、[[知识/流程/发布与模型管理]]。
