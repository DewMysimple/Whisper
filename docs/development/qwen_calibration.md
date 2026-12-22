# Qwen 识别校准

## 准备独立输入

用工程 Python 环境从仓库根运行。媒体、转录正文、逐词时间、词表和逐窗报告保存在用户指定的本机独立目录。命令中的输出均须使用新目录。识别在离线模式下进行。

1. 按[真人普通话校准集](calibration_cn.md)生成 `$cn`，不同说话人分为调参与验收两组。
2. 按[质量基准](quality_benchmark.md)生成 `$recordings` 和 `$synthetic`。保留同目录 `$raw` 中的 [LibriSpeech test-clean](https://www.openslr.org/12/) 朗读者 6930 的 75918、76324、81414 三章原始标注与 FLAC。第一章用于调参，后两章为留出章节，朗读者相同。[CS-Dialogue](https://huggingface.co/datasets/BAAI/CS-Dialogue) 录音及配乐衍生仅用于本地非商业评测。中英混说、配乐、无声、器乐与强调重复等对照均来自前述两份清单。
3. 生成两种语言各两段词级压力输入。每个词独立合成，时间以实际插入位置为准。加固定种子的低幅噪声，减少能量停顿。另两段保留词汇用于验收。与真人结果分开报告。

```powershell
python -m tests.benchmark.prepare_calibration_controls --raw $raw --recordings $recordings --synthetic $synthetic --output-dir $probes
$inputs = @("$cn/quality_corpus.json", "$probes/quality_corpus.json")
python -m tests.benchmark.run_calibration --corpus $inputs --output-dir "$runs/base"
python -m tests.benchmark.run_calibration --corpus $inputs --glossary --output-dir "$runs/hints"
python -m tests.benchmark.run_cut_pairs --corpus $inputs --windows 3 5 --output-dir "$runs/cuts"
```

## 比较方法

- 两档使用同一批音频与任务参数。每档单独加载模型，在独立夹具预热后执行生产转录路径并写出 TXT、Markdown、SRT，入口与结束均同步 CUDA。评估在计时范围外。记录硬件、依赖、模型与输入摘要、运行代码及评分脚本摘要。禁止在不同机器、输入、标注或计分版本间直接比较。
- `--split tune` 限定调参集。冻结候选后才比较留出集。`--glossary` 仅提交预先编选的项目候选提示，含未说出的词。中文提示只涉及部分目标，英文朗读与技术对照的词表含已知拼写，必须分开统计。`entities` 只参与计分，逐次计算正确、漏识、指定的同音混淆与错误增加的词。混淆同时记一次未命中和一次多出，不应把两个数量相加当作总错误。
- 评分同时检查原始识别、重叠处理后、TXT 与 SRT。独立的短语标注只在横跨实际切点时纳入，字幕取前后各半秒。独立词标注用输出词时间及邻词核对。没有覆盖的指标为空。实际强切、停顿、VAD 间隙、触顶或对齐重试在独立轨迹中区分。生产默认不采集逐窗正文。
- `run_cut_pairs` 用完全相同的短音频，关闭 VAD，在一次完整识别与 3、5 秒强切窗口间配对。以每个切点前后各 400 ms 内的参考词为范围，对比原本正确的混合单位，记录新增删除、替换和额外插入。切换窗口也改变了上下文，不能将全部差异都归因于物理截断。中文每字共用所属合成词的时间。序列匹配存在多解，混合替换须人工核对。
- 如需按新版规则重算，`python -m tests.benchmark.rescore_calibration --corpus $inputs --reports <报告路径列表> --output-dir <新目录>` 对照音频、参考、三格式和逐窗文件哈希。保留原报告和原计分脚本标识。无原始轨迹摘要的旧版不能重算。

## 两档参数对照

准备上述对照组时可以追加 `--reserve-dir $reserve`，获得同一 CS-Dialogue 录音中未用于调参的三个片段，分别覆盖句内混说、混合生成配乐及振幅缩小到 8% 的轻声。它们用于检查未见片段的表现，不是未见说话人测试。固定词时间、模型精度和生成预算，分别检查识别窗口、语言、显式术语提示、强切重叠及 VAD。每个轴独立使用匹配的默认对照，不累加单因素的收益。

```powershell
python -m tests.benchmark.screen_calibration_vad --corpus $inputs[0] --corpus $inputs[1] --output "$runs/vad-screen.json"
python -m tests.benchmark.run_calibration_grid --corpus $inputs --output-dir "$runs/grid"
python -m tests.benchmark.run_calibration_grid --corpus $inputs --vad --output-dir "$runs/vad-grid"
python -m tests.benchmark.rank_calibration "$runs/grid/qwen3-asr-1.7b/report.json"
```

- 首轮用 10 份输入筛查 21 组语音检测配置，每组检查所有实际采样范围。完全相同的范围归成一组。这里只能判断提供给识别器的语音是否相同，区间覆盖不同也不能直接证明漏字。二轮在两档模型上实跑入选的起点、终点、填充和组合设置。
- 窗口试验取 15、20、25 和 30 秒。中英纯语种各对照自动与指定语言，混说另测指定中文。硬切压力输入对照 0、120、240、360、480 毫秒重叠。重叠只在试验调用期间改变，退出作用域即恢复。SRT 保持真实词时间。
- 词表实验保留同一组有效提示，再填充到 5、10、20、50、100 项。新增项是格式相同的无关词，仅用于压力测试，不能用来推断自然词表的最优长度。无提示组单列，主题短词表使用第一阶段的对照。
- 默认候选与每个实验组合均实际转录。文本和字幕中任一项出现新增识别错误、指定实体漏识或误插，均不自动推荐。只有实测切点与标注一致才比较局部重复及漏词。耗时只作描述。留出验收使用 `--plan <已冻结的JSON> --validate`，每种条件仅允许一个候选，禁止再次排名。

留出验证时将下列内容保存为 1.7B 的独立方案。0.6B 用同一结构，把 `hint_count` 改为 5、`overlap_ms` 改为 480。两组有提示的情况代表已知部分姓名，不能解释成无词表效果。起点 0.10 是减少静音误选的独立候选。所有留出结果仅用于通过或否决，不能利用同一组音频反复筛选新值。

```json
{
  "terms": {"ids": ["cn-combat", "cn-appliances", "cn-actors", "cn-press"], "variants": {"sized": {"hint_count": 20}}},
  "overlap": {"ids": ["cut-zh-extra", "cut-en-extra"], "variants": {"selected": {"overlap_ms": 120}}},
  "vad-start": {"ids": ["reserve-mixed", "reserve-music", "reserve-quiet", "cn-finance"], "variants": {"candidate": {"vad_threshold": 0.1}}}
}
```

```powershell
python -m tests.benchmark.run_calibration_grid --corpus $inputs "$reserve/quality_corpus.json" --models qwen3-asr-1.7b --plan $plan --validate --output-dir "$runs/check-1.7"
```

## 基线与单因素实测

本轮在 Windows 11、RTX 5070 Ti、BF16 上执行。通用对照沿用默认自动语言、30 秒窗口、440 token 与 240 ms 条件重叠。生成时保留了带本机摘要的独立报告。结果限于这些样本，不能保证在其他录音中取得同等效果。

| 普通话 15 段，按出现计 | 1.7B 无提示 | 1.7B 主题提示 | 0.6B 无提示 | 0.6B 主题提示 |
| --- | ---: | ---: | ---: | ---: |
| 人名 / 20 | 9 | 16 | 7 | 13 |
| 术语 / 33 | 33 | 33 | 32 | 32 |
| 同音项 / 9 | 7 | 7 | 7 | 7 |
| 标注的混淆次数 | 7 | 1 | 7 | 3 |
| 20 个未说出干扰词的误插 | 0 | 0 | 0 | 0 |
| 全文混合编辑错误 / 568 | 21 | 14 | 28 | 16 |

两档模型的 15 份普通话重复运行均得到相同的三格式内容。技术词已接近这个小集合的计分上限。只按无提示基线报告词表收益会混入用户提供的知识，因此应用功能也需与原有的有提示基线配对。

| 每档独立的调参试验，TXT 混合编辑错误 | 1.7B | 0.6B |
| --- | ---: | ---: |
| 4 段长录音，窗口 15 / 20 / 25 / 30 秒 | 12 / 13 / 11 / 10 | 14 / 15 / 15 / 13 |
| 3 段姓名素材，提示 0 / 5 / 10 / 20 / 50 / 100 项 | 13 / 10 / 10 / 6 / 6 / 10 | 19 / 13 / 13 / 13 / 13 / 13 |
| 两段强切探针，重叠 0 / 120 / 240 / 360 / 480 ms | 2 / 0 / 1 / 4 / 0 | 3 / 4 / 4 / 6 / 1 |

中文、英文、中英混说三个对照轴中，固定语言均未减少识别错误。保留自动和 30 秒。提示实验中的同分按较短提示优先，重叠同分时排序规则选择了 120 ms，不能据此推定它显著优于 480 ms。不同轴使用各自的输入，不能相加。

### 留出验证

| 冻结的条件，各组同输入配对 | 1.7B 默认 → 候选 | 0.6B 默认 → 候选 |
| --- | ---: | ---: |
| 4 段独立中文姓名，有限已知提示加干扰 | 6 → 3 | 8 → 3 |
| 2 段词级拼接，强制 5 秒窗，重叠 120 / 480 ms | 3 → 1 | 4 → 2 |

上述数字是混合编辑错误数。VAD 起点 0.10 使 1.7B 的低幅语音多一处错误，0.6B 在另三个样本减少填充至 300 ms 的验证为 0 → 0，保留现有检测参数。不同候选重叠还需真人验证。

## 强制切窗与局部复听

```powershell
python -m tests.benchmark.prepare_cut_recordings --raw-cn $rawCN --raw-en $raw --output-dir $forced
$cutInputs = @("$probes/quality_corpus.json", "$forced/quality_corpus.json")
$selected = "cut-zh cut-en cut-zh-extra cut-en-extra cut-cn-cloud cut-cn-mortgage cut-cn-repeat cut-en-dialogue cut-en-square dialogue-music intentional-repetition dialogue-code-switch".Split(" ")
python -m tests.benchmark.run_calibration --corpus $cutInputs[1] --overrides '{"chunk_length":30}' --output-dir "$runs/uncut"
python -m tests.benchmark.run_boundary_recovery --corpus $cutInputs --ids $selected --compare-overlap --output-dir "$runs/boundary"
```

- 5 段由真人完整语句加固定轻噪声构成，3 或 4 秒窗，包含两次独立说出的相同人名。只按完整句标注，不能定位单个词的漏字。1.7B 从 240 ms 改成 120 ms，在其中一个英语片段从 2 增至 6 处错误。0.6B 改成 480 ms，在重复人名片段从 13 增至 16 处。**两档均维持有词时间时 240 ms、无词时间时不重叠**。合成探针上的最优结果不够稳定。
- 极致精度开启词时间时，只在真实硬切或重试硬切两侧都存在对齐依据时复听前后各至多 3 秒。复听不附带提示。每个文件按已经过的每分钟最多一次分配额度，最多 12 次。每边至少两枚独立匹配的词作为锚点，只接受有时间余量的 1–2 词补全或有明显同时间冲突的冗余。保留正常重复、标点及原有时间范围。复听结果不会用作下一窗的提示。
- 故障注入在常规重叠处理后，对中英文调参样本的第一个 5 秒切点分别去掉左末或右首的一词，再由真实 ASR 与对齐器局部复听。英文用正式 240 ms，中文因该配置在这里已有多余字，使用各自压力试验的 120 / 480 ms 并保留独立控制组。只统计确实少了一个混合单位的干预，恢复要求全文混合单位序列与干预前完全一致。它验证恢复能力，不能估计日常漏字率。

- 最终两档各 33 次真实推理，输入、三格式、轨迹摘要与时间线逐项核验。每档 12 段、28 次强切，10 次复听，均只去掉词级探针的多余“则”，TXT 与 SRT 总错各为 25→24、38→37。5 段真人加噪的 3–4 秒强切对照仍有 13、20 个错，30 秒整句输入为 4、8 个错，复听没有改写这五段。各 4 次独立人工漏词均有效，各完整恢复 3 次，英语左侧因时间证据不足未修复，其余内容没有改动。短窗压力为主的 12 段单次合计，1.7B 从 20.45 到 26.39 秒，0.6B 从 20.67 到 26.12 秒，超过预期的 25% 增量，限主动精度策略，常规窗口另测。

## 人名与专业词复核

```powershell
python -m tests.benchmark.prepare_project_glossary --corpus $inputs[0] --output-dir $shared
python -m tests.benchmark.run_calibration --corpus "$shared/quality_corpus.json" --glossary --output-dir "$runs/shared-base"
python -m tests.benchmark.run_calibration --corpus "$shared/quality_corpus.json" --glossary --overrides '{"recognition_profile":"precision"}' --output-dir "$runs/shared-review"
python -m tests.benchmark.prepare_dynamic_terms --output-dir $dynamic
python -m tests.benchmark.run_dynamic_recovery --corpus "$dynamic/quality_corpus.json" --output-dir "$runs/dynamic"
```

把原有各主题预先编写的词表取并集，按字符顺序排列，15 段都使用相同的 41 项。在对照组与复核组中都给首轮识别提供同一词表。每段的未说出项目只用于验收。该试验考查混杂项目词表的干扰，不代表用户通常使用这么多词。

| 41 项项目词表 | 1.7B 标准 → 极致精度 | 0.6B 标准 → 极致精度 |
| --- | ---: | ---: |
| 20 次人名命中 | 11 → 13 | 10 → 11 |
| 33 次专业词命中 | 33 → 33 | 32 → 32 |
| 指定混淆 | 6 → 4 | 5 → 4 |
| 未说出项目的误插 | 0 → 0 | 0 → 0 |
| 混合编辑错误 | 17 → 15 | 20 → 19 |

新增命中都来自调参片段。1.7B 确认了“邓泽惠”和“黄欣”，0.6B 确认了“邓泽惠”。8 段留出录音没有新增命中，也没有退步。两档均未能确认“佟健”。用户提供的准确拼写对同音姓名很重要，局部复听仍会受到该提示影响。建议为每个项目使用简短的相关词表。主题短表在同样 15 段中已命中 56、52 个实体，仍然高于大词表复核后的 53、50 个。

动态对照的三个合成句分别从 0、6.312、13.032 秒进入实际窗口。第三次在首轮识别后把“识”改成“时”，不向模型传入任何词表。两档均只复听一次，三格式与无干预组的文件摘要相同。自然识别时原本全对，因此这项实验无法推断自然错误的恢复率。

## 识别策略与双模型可行性

```powershell
python -m tests.benchmark.compare_recognition_profiles --corpus "$shared/quality_corpus.json" "$probes/quality_corpus.json" --glossary --ids cn-finance dialogue-music cn-internship cut-zh --output-dir "$runs/profiles"
python -m tests.benchmark.run_dual_review --corpus "$shared/quality_corpus.json" --output-dir "$runs/dual"
```

两档 ASR 在测试进程内同时驻留，复用同一对齐模型。两档分别对完整 15 段带 41 项提示录音做一次推理，按文件交替顺序，再独立用 1.7B 首轮、0.6B 局部复听。离线评分时才读取参考标签。完整选稿仅在第二稿保留首稿所有命中词且增加命中项时选用。每个文件都采用相同规则，没有根据正确答案在两档中选优。

| 候选 | 15 段混合编辑错误 | 8 段留出错误 | 62 次实体命中 |
| --- | ---: | ---: | ---: |
| 1.7B 首稿 | 17 | 4 | 51 |
| 0.6B 首稿 | 20 | 6 | 49 |
| 完整双稿按提示词选稿 | 18 | 4 | 51 |
| 1.7B 首稿，0.6B 复听疑点 | 15 | 4 | 53 |
| 1.7B 首稿，1.7B 自行复听 | 15 | 4 | 53 |

在 6 段混合单位有分歧的录音中，第二稿只有一次胜出，该段净增 1 处错误。双稿串行单次合计 56.03 秒，同进程 1.7B 首稿为 28.51 秒。局部切换额外执行三次短复听，15 段三格式与单模型复核完全相同。单模型预热和双模型预热的 PyTorch 峰值分配显存约为 5698 和 7194 MiB，双模型转录时最高约 7538 MiB。耗时含当时机器负载，不用于精确比较小幅差异。第二个模型增加了约 1496 MiB 的预热占用，没有提供额外准确率收益。双模型只保留评测脚本，产品继续按用户选择单档工作。

### 三档策略轮换

每档模型用独立录音预热，再对每份输入依次轮换三种策略的起始位置。每格为三次端到端热跑的中位秒数，含文件输出与 CUDA 同步。录音只代表对应场景，不能当作硬件速度承诺。

| 输入 | 1.7B 标准 / 智能 / 极致 | 0.6B 标准 / 智能 / 极致 | 复听情况 |
| --- | ---: | ---: | --- |
| 金融口播 | 3.256 / 3.256 / 3.118 | 1.732 / 1.641 / 1.670 | 没有可复核项 |
| 40.1 秒配乐对话 | 4.954 / 4.971 / 5.792 | 4.638 / 4.813 / 5.493 | 极致复听一次，文字相同 |
| 9.65 秒实习生姓名 | 0.998 / 1.635 / 1.598 | 1.075 / 1.749 / 1.708 | 两种可选策略均纠正一个人名 |
| 强切中文合成探针 | 3.405 / 4.957 / 4.904 | 3.631 / 5.155 / 5.260 | 两种可选策略均清除一个冗余字 |

共 72 次，三种输出在各组内部重复一致，未发现重叠、越界和非正时长。同期还有其他开发检查，个别耗时波动较大，不能把小幅差异归为加速。长窗的两种输入里，智能耗时增量均低于 5%，极致低于 25%。姓名和密集强切的短输入均超出这两个期望值。保留标准为默认。

### 长音频补充对照

另以相同顺序轮换测试两份不带提示的较长音频。两者各 5 窗，都没有触发复听。36 次推理中，每档模型各自的三种策略与三次重复，TXT、Markdown 和 SRT 全部一致。录音包含停顿，不能据此推断高密度连续发言的耗时。

| 输入 | 1.7B 标准 / 智能 / 极致，秒 | 0.6B 标准 / 智能 / 极致，秒 |
| --- | ---: | ---: |
| 96 秒真人中英混说 | 2.828 / 2.785 / 2.818 | 2.697 / 2.687 / 2.698 |
| 131.87 秒合成讲解 | 4.745 / 4.802 / 4.917 | 4.479 / 4.423 / 4.442 |

沿用原合成语料清单中的 `long-media`，另存这一项并标注为 `tune`，其他字段和 WAV 保持原样。下例中 `$long` 为未使用的目录。

```powershell
$manifest = Get-Content (Join-Path $synthetic 'quality_corpus.json') -Raw -Encoding utf8 | ConvertFrom-Json
$clip = $manifest.samples | Where-Object id -eq 'long-media'
$clip | Add-Member -NotePropertyName split -NotePropertyValue tune -Force
$manifest.samples = @($clip)
New-Item -ItemType Directory -Path $long
Copy-Item -LiteralPath (Join-Path $synthetic $clip.path) -Destination $long
[IO.File]::WriteAllText((Join-Path $long 'quality_corpus.json'), ($manifest | ConvertTo-Json -Depth 20))
python -m tests.benchmark.compare_recognition_profiles --corpus "$long/quality_corpus.json" "$probes/quality_corpus.json" --ids long-media dialogue-code-switch --output-dir "$runs/long-warm"
```

### 验证便携版

使用同样的共享词表与探针。下面的命令同时检查两档模型的复核计数、词时间、切换、取消、复用、触顶重试与原有输出。

```powershell
python -m tests.benchmark.run_backend_validation --output-dir "$runs/portable" --model-dir dist/Whisper/_internal/models --worker-executable dist/Whisper/_internal/worker/whisper-worker.exe --check-retry --cancel-qwen --profile-probes "$shared/quality_corpus.json" "$probes/quality_corpus.json"
```
