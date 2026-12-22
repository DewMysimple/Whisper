---
type: knowledge
status: active
kind: module
importance: high
updated: 2026-12-22
topic: python-transcription-core
source_logs:
  - "[[日志/2026-12-22-Whisper更名与Qwen单引擎接管]]"
  - "[[日志/2026-11-11-Qwen触顶自动拆窗与双视频验收]]"
  - "[[日志/2026-10-31-输出安全诊断语义与持续集成]]"
  - "[[日志/2026-09-28-公共契约与后端生命周期维护]]"
  - "[[日志/2026-09-27-Qwen本地模型适配与Whisper兼容]]"
  - "[[日志/2026-09-26-校准四预设并修复配乐旁白漏识别]]"
  - "[[日志/2026-08-23-项目记忆重建]]"
  - "[[日志/2026-08-24-架构瘦身实施]]"
  - "[[日志/2026-09-09-工程定期维护]]"
  - "[[日志/2026-09-17-优化仓库与发布目录结构]]"
supersedes: null
---

# Python 转录核心

## 职责

- `domain/models.py` 定义两档 Qwen3-ASR 和共享 ForcedAligner。`domain/presets.py` 定义四预设，`domain/parameters.py` 约束 13 个参数。模型与预设变更分别运行 `tools/codegen/generate_model_catalog.py` 与 `generate_preset_catalog.py`。
- `application/transcribe.py` 只编排一次识别、后处理和输出。`domain/quality.py` 记录语言与热词审计，v1 兼容占位数字不能解释为评估。`domain/postprocess/` 保持纯文本规则。
- `infrastructure/engines.py` 提供工厂，Qwen 适配器通过本机 Transformers 加载。设备由 PyTorch 解析，任务提交时冻结。模型和对齐器可复用，VAD 复用独立的 CPU 会话。VAD 首次导入及推理前后恢复 Torch 线程设置。
- PyAV 直接解码单声道 16 kHz 音频，Silero 序列模型返回语音区间。默认 30 秒窗口、440 token。到达预算无 EOS 或对齐校验失败时，优先沿中点附近至少 80 毫秒的低能量停顿拆窗，无合适停顿则取中点。子窗至少一秒，最多五层。保留原始偏移与取消语义，重试耗尽时明确失败。
- SRT 通过 ForcedAligner 获取字词边界。相邻短句在行数、宽度和时长允许时合并，冲突按毫秒级调整。密集语音优先保留文本和顺序。TXT、MD 无对齐需求时不加载对齐器。

架构缘由见 [[决策/ADR-007-Whisper独立产品与Qwen推理边界]]。旧模型的旁白校准结果不能用于评估当前模型。真实数据由 `tests/benchmark` 记录。
