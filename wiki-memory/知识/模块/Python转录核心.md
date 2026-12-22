---
type: knowledge
status: active
kind: module
importance: high
updated: 2026-12-22
topic: python-transcription-core
source_logs:
  - "[[日志/2026-12-22-Qwen识别精度与参数校准]]"
  - "[[日志/2026-12-22-Qwen五阶段专项优化]]"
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

- `domain/boundary_review.py` 与 `domain/term_review.py` 分别核对跨窗和词表证据。只有开启词时间的智能、极致精度策略才通过 `infrastructure/qwen_boundary.py` 和 `qwen_terms.py` 进行这些额外复听。智能只复核明确的时间冲突、用户术语疑点。极致精度扩大至硬切漏字和文件内多次确认的动态词。动态词复听不使用提示。失败保留原文，取消向上传递。
- `qwen_trace.py` 保留实际采样偏移、切点来源和重试信息。生产仅暂存复核所需邻窗。测试通过 `capture_windows` 采集可重算的原始和输出片段，勿记录到产品日志。热词和字幕完整词匹配共用 `domain/quality.py`，词典仅用本机 pypinyin。
- `domain/models.py` 定义两档 Qwen3-ASR 和共享 ForcedAligner。`domain/presets.py` 定义四预设，`domain/parameters.py` 约束 14 个参数。模型与预设变更分别运行 `tools/codegen/generate_model_catalog.py` 与 `generate_preset_catalog.py`。
- `application/transcribe.py` 只编排一次识别、后处理和输出。`domain/quality.py` 记录语言与热词审计，v1 兼容占位数字不能解释为评估。`domain/postprocess/` 保持纯文本规则。
- `infrastructure/engines.py` 提供工厂，Qwen 适配器通过本机 Transformers 加载。设备由 PyTorch 解析，任务提交时冻结。模型和对齐器可复用，VAD 复用独立的 CPU 会话。VAD 首次导入及推理前后恢复 Torch 线程设置。
- PyAV 直接解码单声道 16 kHz 音频，Silero 序列模型返回语音区间。默认 30 秒窗口、440 token。到达预算无 EOS 或对齐校验失败时，优先沿中点附近至少 80 毫秒的低能量停顿拆窗，无合适停顿则取中点。子窗至少一秒，最多五层。保留原始偏移与取消语义，重试耗尽时明确失败。
- CUDA 处理长文件时通过 `infrastructure/qwen_batch.py` 依显存余量和长短窗自适应同文件分批。生成按行核对 EOS 和上文提示，依原始顺序对齐与取消。批失败后该文件切回逐窗。多文件允许预解码下一条至多 600 秒，失败、变更或超限按需重解。预取不触碰模型、VAD 或输出。Worker 只有在转入另一个同设备、同精度、同模型目录的字幕任务时才可跨 ASR 复用同一对齐器，切换前释放旧 ASR。
- 同一文件的连续语音优先切在可靠的 VAD 或能量停顿，切分保留原始采样偏移和尾段。仅在有词时间且必须硬切时才允许 240 ms 音频重叠。相同字词也须核对实际时间交集才会消除。无词时间不启用重叠。
- `domain/window_context.py` 只从相邻上一窗提取最多四个短专名。无声、超时或疑似循环时舍弃自动提示，用户 `hotwords` 和初始提示优先。仅异常候选触发局部重听，以长度、文本重合及语言约束替换。该机制不提供置信度。防幻觉策略保留两三遍强调和可证实的独立重复，缺少时间证据的长循环仍可能被折叠。
- SRT 通过 ForcedAligner 获取字词边界。词级文本在排版前清洗一次，保留原标点和大小写。`domain/subtitle_layout.py` 按停顿、语义、阅读预算、行宽和术语全局选择断句，再均衡行宽。优先借用静音，在邻句允许时微调显示边界最多 200 ms。密集语音优先保留文本和顺序。TXT、MD 无对齐需求时不加载对齐器。

- 桌面 Worker 和显式 CLI `transcribe` 对非空、有完整词时间的原始 SRT 默认启用 `infrastructure/transcript_cache.py`。本机账户明文缓存，路径及原文件摘要必须一致，保留 7 天读取窗口，上限 128 MiB、256 份、每份 16 MiB。可用 `WHISPER_SUBTITLE_CACHE_DIR=off` 关闭。常规重转始终使用推理引擎。独立 `application/reflow.py` 只读取已校验的词缓存，另存为新 SRT，不加载模型或访问媒体。排版不影响 TXT 和 Markdown，缓存不出现在输出清单。

架构缘由见 [[决策/ADR-007-Whisper独立产品与Qwen推理边界]]。旧模型的旁白校准结果不能用于评估当前模型。真实数据由 `tests/benchmark` 记录。
