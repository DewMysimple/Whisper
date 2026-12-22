# Qwen3-ASR 本地后端

Whisper 当前仅提供两档 Qwen3-ASR。默认 `qwen3-asr-1.7b`，轻量选项为
`qwen3-asr-0.6b`。两者使用相同的预设、媒体处理和字幕输出流程。
旧引擎的 ID、专用参数和翻译任务不会转交给新模型，详见[迁移指南](../migration/legacy_entrypoints.md)。

## 识别和速度

在模型参数的「上下文与提示词」中打开「项目术语表」。可以粘贴文稿提取候选词，也可以直接输入专名。核对拼写后保存到本机，点击「添加到术语提示」才会合并到当前提示。切换预设后可重新载入。提示不能保证命中，请在生成后核对人名和专有名词。

长录音优先选停顿分窗。开启词时间时，硬切处最多重叠 240 毫秒，按词和时间消除重复。上一窗最多提供四个短专名。异常循环或密度异常时，程序会尝试在局部重新识别。防幻觉预设保留有独立时间证据的重复和两三次强调。无独立时间的多次连续重复仍可能被清理。

CUDA 长文件按可用显存和各窗长度自动分批。显存紧张或批次失败时退回逐窗推理。批处理时 CPU 可提前解码下一条短于或等于十分钟的音频。CPU 识别、单窗和短文件使用串行识别。相同录音的标点和个别字词可能随分批方式变化。复测命令与限制见[质量基准](quality_benchmark.md)。

### 选择识别策略

打开「模型与参数 → 参数调节 → 识别与对齐 → 识别策略」。原四个预设的默认值仍为标准。设置保存在所选模型与预设下。策略不会切换识别模型或覆盖指定的语言、窗口、VAD 参数。

| 策略 | 复听范围 | 建议 |
| --- | --- | --- |
| 标准 `standard` | 保留已有的异常识别检查和相邻窗口去重 | 日常转录、批量任务 |
| 智能场景 `smart` | 实际强切两侧有明显的词时间冲突，或识别与显式术语的读音、英文标识符分隔有冲突时检查短片段 | 采访、带项目词表的课程 |
| 极致精度 `precision` | 额外检查强切处漏字和文件内多次出现的专名、术语 | 愿意多花时间复核的字幕任务 |

两项可选策略需要真实词时间。生成 SRT 时自动请求对齐。仅文本且关闭词时间时跳过这些复听。建议优先提供短且相关的项目词表，姓名、同音字和正文仍需人工复核。模型无法单靠发音确定姓名的写法。

局部复核每个切点前后最多各 3 秒，每分钟最多一次，单文件上限 12 次。术语前后各取至多 2 秒。智能与极致精度每分钟分别最多复听 1、2 次术语，文件上限分别是 8、16 次。复核显式词可提示其拼写，自动学到的词只定位复听区域。中文候选优先查验 2–8 字的同音或近音项。英文只支持被空格断开的连续技术标识符。复听与相邻词、实际时间都吻合才采纳。空白、歧义、时轴冲突和资源不足时保留原结果。

极致精度的临时词库只从同一文件中不同时间、不同上下文至少两次出现的称谓、技术词与特色英文标识符收集证据。近五分钟内最多激活 16 项。任务结束即释放，项目术语表不会自动改写。实测对照和限制见[识别校准报告](qwen_calibration.md)。

## 逐词排版与本地缓存

SRT 优先使用 ForcedAligner 词时间。生成时先按原文固定标点与大小写、清理不可靠重复，然后根据停顿、语义、阅读速度和行宽为整段词序列选分界。能在一行显示的已命中术语尽量保持完整。展示时间优先使用附近静音，在相邻行有余量时可微调分界，仍保留原始词时间。媒体很短或说话过快时，最短显示时长和行间隔可能无法同时满足。

桌面 Worker 和命令行 `transcribe` 成功生成非空且有完整词时间的本地 SRT 后，在当前账户的 `%LOCALAPPDATA%/WhisperSubtitle/transcripts-v1` 保存明文识别片段、词时间、命中的术语和模型标识。参数和文件路径只存摘要。不复制媒体、完整提示或词库。仅 TXT、Markdown 的任务、目录监听和 MCP 不新增此缓存。缓存失败不会导致已成功输出的任务失败。

- 缓存最多 256 份，共 128 MiB，单份 16 MiB。超过七天将拒绝读取，写入新缓存时回收过期条目和超额的旧条目。卸载模型与清除字幕缓存是两件独立的操作。
- 可设置 `WHISPER_SUBTITLE_CACHE_DIR` 为本机绝对目录，程序使用其下的 `transcripts-v1`。设为 `off` 并重启可关闭读写。关闭前可先清除已有缓存。
- 缓存绑定原 SRT 路径和文件内容。重排依原始字幕重新校验，拒绝套用到移动、修改或替换的文件。需要新转录时由用户发起。即使识别模型可用，重新排版也不会调用识别模型。保留原 SRT，新文件须另选名称。

## 内部取消

桌面与 Worker 继续使用 v1 `transcription.cancel`。application 通过可选的
`CancellableTranscriptionEngine` 能力把当前任务探针传给 Qwen；它是单次运行控制，
不进入 preset、模型配置或历史参数。已安装 Transformers 5.17.0 的标准
`StoppingCriteria` 在 token 检查点停止，随后丢弃该窗口，不产生半截正式输出。
解码、前处理、单次 GPU forward 及对齐仍需到达安全检查点，不能保证即时抢占。
取消保持模型可复用，后续任务不继承旧取消信号。

显式真实 CUDA 验收：
`python -m tests.benchmark.run_qwen_cancel_validation --model-dir models/huggingface --output-dir tests/benchmark/runs/<new-run>`。
两档模型各连续三次生成中取消，再执行一例三格式任务。可追加 `--media <long-recording> --require-batch` 验证多窗生成。测试专用触发条件不进入产品。

## 模型与安装

采用官方 **原生 Transformers `-hf` 格式**。早期 `qwen-asr` Python 包的配置和权重键不同，不能仅改文件夹名称后使用。

| 工程 ID | 官方仓库 | 原接入验证 revision |
| --- | --- | --- |
| `qwen3-asr-1.7b` | `Qwen/Qwen3-ASR-1.7B-hf` | `bcd2b5b7f32b480ab5790554cfa8347f246a14f3` |
| `qwen3-asr-0.6b` | `Qwen/Qwen3-ASR-0.6B-hf` | `7f1569a48a89f3e3f4dc3a5c9d28bddd903bc76c` |
| `qwen3-forced-aligner-0.6b` | `Qwen/Qwen3-ForcedAligner-0.6B-hf` | `c07281df297b9905d24a508279258cccf987a064` |

源码环境按[安装说明](../../README.md#installation)设置。Torch、Transformers、Silero VAD 与
ONNX Runtime 已列为运行依赖。Windows CUDA 构建先安装与发布脚本相同的 PyTorch CUDA 12.8
wheel，再安装项目。运行时按需导入推理库。

开发模型根目录是 `models/huggingface`，便携版是 `_internal/models`。放置方式：

```text
模型根目录/
  qwen3-asr-1.7b/             # 完整 HF checkpoint
  qwen3-asr-0.6b/             # 轻量 ASR
  qwen3-forced-aligner-0.6b/   # 两档 ASR 共用
```

也支持注册仓库的 Hugging Face `hub/models--*/snapshots/*` 缓存。检查包含配置架构、
processor、tokenizer、聊天模板和全部 safetensors 分片。两个 ASR 都需要完整的共享对齐
模型才显示可用；对齐权重只在任务首次要求时间戳时加载到内存。对齐模型不能作为独立
识别模型选择。

应用只读本地目录，所有 `from_pretrained` 都使用 `local_files_only=True`，没有自动
联网下载或云端回退。下载是部署步骤，可使用 Hugging Face CLI 或 ModelScope 的对应
原生 HF 仓库；必须保持官方文件内容完整。

CLI 示例：

```powershell
.\whisper_env\Scripts\python.exe -m whisper_subtitle transcribe tests/fixtures/chinese_short.wav --preset cn --model qwen3-asr-1.7b --model-dir models/huggingface -o build/qwen-example --format txt,srt
```

## 共用边界

- `domain/models.py` 定义模型 ID、文件要求、后端标识和共享依赖。`domain/parameters.py`
  定义公开参数和语言，`domain/backend_parameters.py` 提供推理默认值和对齐语言。
  两个生成器同步 Web、Rust 目录和 IPC 枚举、参数定义。
- `infrastructure/engines.py` 通过 `TranscriptionEngine` 和 `BackendHardwareDetector`
  组合推理与硬件探测。应用层面向接口，缓存、队列、任务快照和原子输出独立于模型。
- `audio_chunks.py` 直接通过 PyAV 将首条音轨解码为 16 kHz 单声道浮点 PCM。
  进程复用 Silero VAD 6.3 的 ONNX 序列会话。VAD 选择语音区间，保持原媒体的采样偏移。
  单侧填充最多取有效窗口时长的四分之一。有效窗口取 `chunk_length` 与
  `max_speech_duration_s` 的较小值，避免短窗口被两侧填充占满。
  关闭 VAD 后按窗口处理完整音频。
- `qwen_engine.py` 分别执行单窗识别与强制对齐。模型推理和 VAD 导入在退出作用域时
  恢复原有 Torch 线程数。对齐权重在首次请求逐词时间戳时加载。
- `domain/transcription.py` 定义片段、词与识别信息。IPC v1 质量对象保留检测语言、
  片段数与术语核查信息。Qwen 不提供解码温度、压缩比与低置信片段诊断。必需数字
  字段中的占位值不代表质量评分，也不能证明文本无误。
- `domain/alignment.py` 将 ForcedAligner 时间戳映射回原文，保留标点、空格和英文词内符号。
  `domain/subtitles.py` 在毫秒精度处理碰撞，按行容量、时间间隔和总时长限制合并相邻短字幕。
  具体边界见[预设与字幕规则](transcription_calibration.md)。

## 参数和硬件

Qwen 页面提供 14 项设置，包括识别策略、语言、背景提示、术语、词级时间戳、token 上限、
窗口长度、VAD 开关及六项 VAD 参数。提示词应用到每个窗口。默认自动识别语言、确定性
解码、每窗口上限 440 token。达到上限且未自然结束时，丢弃本次不完整结果，优先在窗口中点附近
寻找连续 80 毫秒的低能量停顿。找不到满足条件的停顿则在中点拆分。两段依次重试，不重新跑 VAD。子窗口分别识别和真实对齐，保留
原媒体绝对时间偏移；正常结束的窗口不拆分。重试保留取消检查和线程恢复，最小子窗口
为 1 秒、最多拆分 5 层；仍无法完成时明确失败，不把截断文本作为正式输出。
对齐文字不匹配、真实时间戳无效或逐词对齐不完整也通过内部 `AlignmentError` 触发
同一套有界重试；不改变原校验条件、不修正或伪造时间戳。其他推理或对齐异常按原规则
传播。语言信息仅由成功窗口更新，日志区分触顶与对齐校验失败并记录范围和拆分层级。

CPU 使用 FP32。CUDA 自动优先 BF16，其次 FP16，以 PyTorch 检测能力为准。
需要手动指定时可选支持的 FP16、BF16 或 FP32。`system.environment` 可携带
`model_id` 查询能力，省略时使用默认模型。显式不支持的精度会在新任务上报错。
卸载时释放模型及该 CUDA 设备的缓存。

ASR 支持 30 种语言。SRT 逐词对齐支持中文、英语、粤语、法语、德语、意大利语、日语、
韩语、葡萄牙语、俄语、西班牙语；其他语言可使用 TXT/Markdown。对齐使用官方通用
CJK 字符／空格分词，避免引入平台相关的日／韩分词运行库。中文模式、英文模式继续
决定后处理与排版，不强制把音频翻译成该语言。

## 发布与验收

日常发布只保留最新完整目录和 SHA256；分发时运行 `corepack pnpm release:archive`。
成功构建默认清除发布中间态，需要复用 stage 时传 `-KeepBuild`，验收后再运行
`corepack pnpm workspace:finish`。本地权重和开发环境保留。

仅分发 Qwen3-ASR 1.7B 时，运行 `corepack pnpm release:archive -ModelId qwen3-asr-1.7b`。
该入口从已校验完整版派生 `dist/Whisper-qwen3-asr-1.7b.zip` 及独立 SHA256，
包含 1.7B 与必需的 ForcedAligner 0.6B。需要单独分发轻量版时使用
`-ModelId qwen3-asr-0.6b`，并确保在工作台或 CLI 显式选择该模型。
派生目录在 `build/release-selected/`，验收后随 `workspace:finish` 清理，分发 ZIP 保留。

标准便携构建使用 `buildStart.cmd` 或 `corepack pnpm release:build`。
`stage_models.py` 要求本地两档 ASR 和一个共享对齐模型均完整，缺少任一项时停止打包。
具体目录和构建步骤见[发布指南](../../tools/release/README.md)。

`-OutputRoot <工程 dist 下的子目录>` 可生成独立验收版本。若目标目录中的程序仍运行，
组装过程在替换前报错；先完成构建后再关闭旧版并重新组装。

```powershell
# 单元／架构／旧输出回归
.\whisper_env\Scripts\python.exe -m pytest -q
corepack pnpm check
corepack pnpm e2e

# 明确执行真实离线模型验证；可追加 --worker-executable 指向冻结 Worker
.\whisper_env\Scripts\python.exe tests/benchmark/run_backend_validation.py --model-dir models/huggingface --output-dir build/qwen-validation/worker-source

# 冻结 Worker 的双模型切换、取消与恢复
.\whisper_env\Scripts\python.exe -m tests.benchmark.run_backend_validation --worker-executable dist/Whisper/_internal/worker/whisper-worker.exe --model-dir dist/Whisper/_internal/models --output-dir build/qwen-validation/frozen --cancel-qwen --check-retry
```

真实验证在同一 Worker 内依次运行 1.7B → 0.6B → 1.7B，检查连续任务缓存复用、
中英文三种输出、超过 30 秒且含长静音的时间偏移和 cn/cn2 中文 golden。
`--check-retry` 在两句中文之间留 250 ms 停顿，末尾补 1.6 秒静音，使窗口中点偏到第二句内部。
两档模型都用 23 token 上限触发真实拆窗，验证两句完整保留及时间单调。
这些夹具验证接口与回归边界。实际质量还需要更多录音和参考文本，见[质量基准](quality_benchmark.md)。

官方资料：[Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR)、
[原生 Transformers 模型与对齐接口](https://huggingface.co/docs/transformers/v5.17.0/model_doc/qwen3_asr)。
