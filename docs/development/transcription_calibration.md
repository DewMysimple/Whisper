# Qwen 四预设与字幕规则

## 识别与排版

两档 Qwen3-ASR 使用相同的默认识别设置。`cn`、`cn2`、`en` 和 `en2` 选择后处理与排版，默认自动识别语种。指定英文预设不会把其他语言翻译成英文。

| CLI | 预设 ID | 处理方式 |
| --- | --- | --- |
| `cn` | `cn` | 中文标点与文本清理 |
| `cn2` | `cn2` | 中文排版，额外清理短语、句内和跨行重复 |
| `en` | `en_v1` | 英文大小写和标点 |
| `en2` | `en_v2` | 英文排版，额外清理短语和跨行重复 |

“防幻觉”指上述重复清理策略。语音中的真实重复可能被误判，低信噪比音频也可能产生误识别。对逐字精度要求高的内容应保留原音频，分别核对标准模式与防幻觉模式输出。

## 参数来源

`domain/backend_parameters.py` 定义识别默认值，`domain/presets.py` 按模型与预设派生任务快照。实际编辑后运行两个目录生成器。完整参数见 `domain/parameters.py`，前端显示值来自生成的 `presetCatalog.generated.ts`。

| 参数 | 默认行为 |
| --- | --- |
| 语言、背景提示、术语 | 语言自动识别，提示和术语为空 |
| 逐词时间戳 | 默认关闭，启用 SRT 时强制开启 |
| 生成长度 | 每窗最多 440 token，确定性生成 |
| 识别窗口 | 最多 30 秒，保持媒体原始偏移 |
| VAD | 开启。起始阈值 0.05，结束阈值继承检测器 |
| 最短语音、最短静音、边缘补齐 | 0、2000、600 毫秒 |
| 最长语音 | 参数上限 999999 秒，运行时仍取与识别窗口更小的值 |

这些默认值适用于新配置。每个模型与预设可独立保存覆盖值。调整 VAD 时检查轻声旁白、配乐和纯静音。只比较解码文本无法识别在推理前就被过滤的语音。可以根据日志中 `selected_window_seconds` 和实际输出核对选中的媒体时长与遗漏位置。

## 对齐与字幕

SRT 使用本地 ForcedAligner 0.6B。语言范围与触顶重试规则见[本地后端说明](qwen_asr.md#参数和硬件)。无法匹配原文或时间戳无效时触发有界重试，重试耗尽会报告失败。

逐词排版先按标点、容量和时长选取分组，再按毫秒处理相邻字幕。极短字幕与相邻字幕足够接近时，只有合并后满足行数、每行字数与总时长限制才能合并。无法合并时优先保留字幕正文和顺序，必要时缩小间隔。最小时长是排版目标，密集语音仍可能产生短句，需要结合实际画面复核。

## 回归验收

先用 `python -m pytest -q` 验证四预设、14 项参数及逐词时间轴。真实 CUDA 基准从已安装项目的环境运行，使用独立输出路径避免改写基线。

```powershell
python -m tests.benchmark.run_benchmark --output tests/benchmark/runs/qwen-candidate.json
python -m tests.benchmark.run_worker_gpu_validation --model-dir models/huggingface --output-dir tests/benchmark/runs/qwen-worker
```

第一条命令按默认 1.7B 对相同英文夹具执行四预设、冷进程和暖系统缓存各三次，共 24 次。暖系统缓存仍然启动新进程。第二条命令验证同一常驻 Worker 复用模型并核对中文 golden。
`tests/benchmark/baseline.json` 及 `tests/golden/parameters.json` 仅在明确接受新基线时更新。历史引擎的耗时和识别结论不能套用到 Qwen。更多素材与 CER、WER、时间对齐误差见[质量回归](quality_benchmark.md)。
