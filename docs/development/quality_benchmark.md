# 固定音频质量回归

本轮两档 Qwen 的实测、对照口径和已知限制见[专项验收记录](qwen_optimization_results.md)。

保留原 `tests/benchmark/run_benchmark.py` 的四预设 golden 门禁。新增语料模式位于同目录，复用既有固定夹具、Worker 命令编码、进程树 RSS／NVML 采样和 Windows HANDLE 退出检查，不改变预设或识别逻辑。

在已安装项目的 Python 环境从仓库根运行（以下用该环境的 `python`）：

```powershell
python -m tests.benchmark.run_quality_benchmark --model-dir models/huggingface --output-dir tests/benchmark/runs/quality-before
python -m tests.benchmark.run_quality_benchmark --model-dir models/huggingface --output-dir tests/benchmark/runs/quality-after --baseline tests/benchmark/runs/quality-before/quality.json
```

每次使用新的输出目录，拒绝覆盖旧结果。可用 `--models qwen3-asr-0.6b qwen3-asr-1.7b` 限定模型，`--worker-executable` 验收冻结 Worker。运行全程离线，所有输出写入显式目录，原媒体和旧 golden 只读。

Windows 控制台运行既有后端验收时先设置 `$env:PYTHONIOENCODING='utf-8'`，避免控制台GBK不能输出Worker诊断中的字符。
`python -m tests.benchmark.run_backend_validation --output-dir tests/benchmark/runs/<new-run> --model-dir models/huggingface --worker-executable dist/Whisper/_internal/worker/whisper-worker.exe --cancel-qwen`
会在两档 Qwen 切换和中文 golden 检查后执行三次取消及下一次正常任务。正常退出须等待 Windows 进程 HANDLE 完成。

## 语料及参考

`tests/benchmark/quality_corpus.json` 提供八类固定清单。现有两段语音夹具及来源见 `tests/fixtures/README.md`；120 秒静音由精确零 PCM 生成。其他五类缺少可提交的授权音频和逐字参考，`path: null` 会产生 blocked 记录，绝不冒充已测试。长媒体、真实音乐和混合语音不能由重复短夹具代替验收。

复制清单到本地后填写相对该清单的 `path`、`reference_text`（缺失写 null，确认无语音写空串），可选 `reference_spans: [{"start":1.0,"end":2.5,"text":"..."}]`。将私人清单和结果放入被忽略的 runs 目录，不提交私人音频或绝对路径。固定输入后通过内容 SHA256 判断是否能比较。

## Qwen 双模型专项基准

日常质量测试使用两个独立清单。固定同一组文件比较，避免每轮重新合成。运行下列命令时用新目录。

```powershell
$run = "tests/benchmark/runs/qwen"
python -m tests.benchmark.generate_qwen_corpus --output-dir "$run/synthetic"
python -m tests.benchmark.prepare_qwen_recordings --source-dir "$run/raw" --output-dir "$run/recordings"
foreach ($set in "synthetic","recordings") {
    python -m tests.benchmark.run_quality_benchmark --manifest "$run/$set/quality_corpus.json" --model-dir models/huggingface --output-dir "$run/$set-before" --reuse-worker --strict
    if ($LASTEXITCODE) { throw "Baseline failed" }
}
```

- 第一条在 Windows 上使用离线 SAPI 普通话与英语音色、两段既有夹具、固定种子噪声和生成的器乐声。11 例覆盖静音、配乐、混说、快速术语、长语音、切片边界和有意重复。合成时间来自片段拼接与振幅边界，不能外推真人录音。
- 第二条读取已获使用权的本地语料。北京智源人工智能研究院 [CS-Dialogue](https://huggingface.co/datasets/BAAI/CS-Dialogue) 按数据卡的 CC BY-NC-SA 4.0 用于本地非商业评测。将 long_wav 中的 `SCRIPT/ZH-CN_U0001_S0.TextGrid` 与 `WAVE/C0/ZH-CN_U0001_S0.wav` 放入 raw，后者按脚本输入名保存为 `cs-audio.bin`。保留 WAV 头且完整覆盖所选区间即可。使用第一个标注层，保留原录音片段边界。另取 Panayotov 等人的 [LibriSpeech test-clean](https://www.openslr.org/12/) 中 `6930/75918` 整章的全部 FLAC 和 `6930-75918.trans.txt` 放入同一目录，按原顺序拼接。五项分别涵盖连续普通话、中英转换、句内混说、真人声混合生成配乐和真人英语。标注只用于离线打分。转写、音频与含正文的报告不入库。
- 复测使用新的输出目录，加 `--baseline "$run/$set-before/quality.json"`。`--strict` 要求清单、模型、参考和时序完整，拒绝不具可比性的对照。`--reuse-worker` 在每档内复用模型，首个样本计入加载，后续文件不重复加载。默认仍是每例独立进程。两种模式的时间不能直接对比。
- 混合错误率按汉字和英文词的混合单元编辑距离计算。旧版术语命中率按去重后的独立参考词表计。测量版本 3 起，`boundary_spans` 可显式标记跨窗短语。缺少标注或实测切点时不再用名义网格推算漏字，网格只显示语料覆盖量。短语级诊断受 ASR 替换和时间误差影响，不能证明音频丢失。逐次实体命中和实际切点的评估见[识别校准](qwen_calibration.md)。字幕按实际毫秒时间、字符数及输出配置统计过短、阅读速度过高、间隔过短和重叠。
- 速度测试独占 GPU，输入文件、模型和运行条件一致才计算加速比。RTF 为墙钟耗时除以音频时长，越低越好。模型加载与首次文件分开记录，包含对齐器首次使用的首轮单独报告，热跑看中位数和极差。显存记录该进程 Torch 分配与保留峰值。

```powershell
python -m tests.benchmark.run_qwen_performance --device cuda --media "$run/synthetic/mandarin.wav" "$run/synthetic/long-media.wav" --warm-runs 2 --output-dir "$run/perf-before"
python -m tests.benchmark.run_qwen_performance --device cuda --media "$run/synthetic/mandarin.wav" "$run/synthetic/long-media.wav" --warm-runs 2 --output-dir "$run/perf-after"
python -m tests.benchmark.run_qwen_performance --compare "$run/perf-before/report.json" "$run/perf-after/report.json" --output-dir "$run/comparison"
```

## 指标语义

- CER/WER：NFKC、忽略标点、大小写归一后精确 Levenshtein；WER 使用空白分词，中文主要参考 CER。保留原始转录便于人工复核。
- 静音／音乐：参考为空时统计意外文本字符数量，不将 CER 分母设成假值。此数量是可复现的幻觉代理指标，不代表实际幻觉事件数。
- 漏识别：报告整段空输出和缺失的有时间参考短句；没有逐字对齐时不声称具备完整漏字率。
- 时间偏移：仅对唯一、归一化后完全匹配的字幕与参考短句计算起止边界绝对误差；模糊或多重匹配不伪造对齐。参考覆盖与匹配数同时报告。
- 每例冷 Worker，耗时含启动和模型加载至任务终态，速率为媒体时长／耗时。50ms 采样进程树 RSS，包括 Windows Python launcher；短峰值可能未捕获。NVML 进程显存不可用时为 null；设备显存峰值包含其他程序，单独标注，不冒称 Worker 专属。
- 模型与共享对齐模型记录本地配置和权重 SHA256；同时记录代码版本、dirty 标记、依赖版本、GPU／驱动、实际 SRT 所需字级时间戳参数。
- JSON 和 Markdown 同时生成。对比逐素材逐模型列出候选减基线的指标差值（正误差表示退化），输入／参考／参数改变则不比较；模型权重与环境变化需人工识别，不能将两次单次运行的速度波动称为优化收益。

真实设备缺失、模型缺失或任务失败时保留诊断；失败停止后续推理，避免累积异常 Worker。真实验收与单元测试明确分开。

## 独立性能探测

`python -m tests.benchmark.run_media_inspection_benchmark --baseline-worker <旧Worker.exe> --worker-executable <新Worker.exe>`
交替测量两版 Worker 的 stdio 往返。每版启动 30 个新进程，每次使用 5.32263 秒中文 WAV 及 32 份不同路径的副本。采集 Worker 就绪、首个容器检查、同进程缓存命中、批内首项和整批完成时间。两版共享操作系统文件缓存。记录原始样本，按 30 次门槛报告 P95。省略候选 EXE 参数可测源码，结果需注明物料类型。指令也测量探测子进程已启动时一个与两个并发槽的耗时。该基准的时钟从发出 Worker 命令起算，窗口反馈与 Host 路径发现需要分别测量。

桌面日志以导入 ID 关联 Host 和 Worker。Host 的 `path_check_ms` 累计顶层路径元数据检查，`directory_walk_ms` 累计递归遍历，`directory_sort_ms` 累计各目录的排序。`discovery_ms` 还包括准备来源数据和发出进度事件。`worker_elapsed_ms` 记录 Worker 批次检查时钟，`max_probe_ms` 记录最慢单项，两者与 Host 的 `ipc_ms` 所覆盖的时间重叠。

使用相同中文夹具测相邻任务的准备、首段进度和完整交付。每轮运行会启动一个新 Worker，默认由首任务加载模型，随后任务验证驻留复用及相同 golden。可加 `--preload` 单独计时预先加载同一模型的成本。支持启动取消的 Worker 可用 `--cancel-first-start` 核对取消确认、加载安全边界和后续模型复用。使用 `--worker-executable` 指定保留的基线 Worker，在同一台机器上交替测量基线和候选，每次使用新的输出目录。

```powershell
python -m tests.benchmark.run_worker_gpu_validation --model-dir models/huggingface --model-id qwen3-asr-1.7b --repeat-cn 2 --output-dir tests/benchmark/runs/task-timing-after
```

`request_to_observed_event_seconds` 从发送启动命令算起，包含调用方至 Worker 的传输时间。`task.queued` 表示真实受理，`first_segment_progress` 是首次收到非零媒体片段进度。新 Worker 另在 stderr 中记录每个成功文件的 `transcription.file`，以请求和任务 ID 关联。`first_nonempty_segment_seconds` 从调用推理引擎到第一段非空文本交给应用层，`inference_seconds` 包含解码、VAD、推理、对齐和必要的拆窗重试。`inference_rtf` 用该值除以已知媒体时长。`retry_attempts` 与生成、对齐耗时重叠，`audio_decode` 和 `alignment` 分别含调用内触发的依赖或对齐模型首次加载。Qwen 的 `first_generate_host` 和 `later_generate_host` 是生成调用的主机墙钟时间，生成结果的解析与剩余回读计入 `decode_generated`。`selected_window_seconds` 含 VAD 留白，关闭 VAD 时覆盖整个媒体。

小批量试验以同一个驻留 Qwen 实例交替运行 1／2／4，在每次完整文件测量的两端同步 CUDA，记录显存峰值、文本参考误差和输出哈希。生成语料来自仓库原有 WAV 的重复组合，`--srt` 打开真实对齐并汇总字幕结构。夹具脚本与桌面、CLI 共用生产引擎。CPU、短音频和显存不足时自动使用串行窗，桌面无需手动设定批量。大于 30 秒时按显存、初始提示长度、待加载对齐器、相邻窗口长度决定分组。自动模式下，如果最后一组未满且末窗长度不足组内最长窗的 40%，这个末窗单独识别。强制批量只在基准脚本中可用。

对任意本地文件做串行、固定批量和自动分组的同机对照。两档分别运行，替换命令中的模型名及输出目录。每个文件先完整串行预热，再交替正反序实测。`report.json` 逐次落盘。速度分母为实测串行中位数，哈希与串行预热结果对照。`normalized_edit_count_vs_serial` 将标点和大小写等差异归一化后比较混合字词，不代表相对人工标注的错误率。输出目录内有逐轮正文，应按原始媒体的隐私要求保管。

```powershell
python -m tests.benchmark.run_qwen_batch_sweep --model-dir models/huggingface --model-id qwen3-asr-1.7b --media <local-media> --preset cn2 --runs 2 --batch-sizes 1 2 4 8 auto --output-dir tests/benchmark/runs/new-sweep
```

- `actual_batch_sizes` 记录尝试的多窗批次，`batch_fallbacks` 记录整组失败后回退。`batch_prompt_retries` 为先前窗口产生专名提示时重新识别的窗口。生成次数可能多于成功的批次数。单行触及 token 上限或对齐失败仍只拆该行。
- `peak_allocated_mib` 仅统计 PyTorch 该设备的分配峰值。`peak_reserved_mib` 包含分配器保留空间。不同批量可能改变标点、拼写或时间戳，需要查看按相同语料配对的质量报告。
- 多文件 CUDA 任务仅预取下一个文件，预取达到 600 秒限制后退回正常解码。`audio_prefetch_hit` 说明是否复用预取，`audio_prefetch_seconds` 可与上一文件推理重叠，`audio_prefetch_wait_seconds` 是本文件实际等待时间。

对新 Worker 生成的质量报告做离线重排验收。质量采集和重排应使用相同的 `WHISPER_SUBTITLE_CACHE_DIR`，建议在启动 Worker 前指定独立评测目录。每个非空文件使用新进程，分别报告导入、首次重排和后续耗时。按实际 SRT 排除空白后逐字符检查大小写与标点，另验原稿未变、输出稳定、时间范围、重叠、加载的依赖。空白静音和器乐单列跳过。该检查适用于已有新版缓存的导出，不能直接比较历史版本按行补标点的旧 SRT。

```powershell
python -m tests.benchmark.run_qwen_reflow --suite <synthetic-run> <recordings-run> --runs 5 --options '{"max_characters_per_line":24,"max_lines_per_cue":2}' --output-dir tests/benchmark/runs/new-reflow
```

原有夹具对照命令仍可用。

```powershell
python -m tests.benchmark.run_qwen_window_benchmark --model-dir models/huggingface --output-dir tests/benchmark/runs/qwen-windows-txt
python -m tests.benchmark.run_qwen_window_benchmark --model-dir models/huggingface --fixture mandarin --repeat-fixture 8 --runs-per-batch 1 --srt --output-dir tests/benchmark/runs/qwen-windows-srt
```

`python -m tests.benchmark.run_decode_benchmark --output-dir tests/benchmark/runs/<new-decode-run>`
生成30／60／180分钟零PCM，在独立进程测生产解码的数组大小和峰值RSS；不加载识别模型，不能代替真实长语音、VAD或时间轴验收。

先 `corepack pnpm build`，再 `node tests/benchmark/run_persistence_benchmark.mjs tests/benchmark/runs/<new-storage-run>`，
用隔离Edge和临时loopback预览测100条任务的同步序列化／存储，包含常规模板与合成诊断上界。运行器关闭自己启动的服务和浏览器，不改变正式应用入口。结果不能外推为日常帧延时或优化收益。
