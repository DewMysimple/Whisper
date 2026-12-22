# 本机批量转录与 Codex

完整便携目录里的 `Whisper-CLI.exe` 可直接从 PowerShell 或 CMD 启动，无需安装 Python 或打开桌面窗口。保留同级 `_internal` 整体，两个入口使用同一份模型和运行库。下文是示例路径，请只选择已授权的本机目录。先在隔离目录预演。

## 预演、运行与恢复

```powershell
$cli = 'D:\Apps\Whisper\Whisper-CLI.exe'
& $cli check
$batch = @('transcribe','D:\待转录','--output','D:\转录结果','--preserve-tree',
           '--model','qwen3-asr-1.7b','--preset','cn2','--format','md,srt',
           '--skip-existing','--progress','jsonl')
& $cli @batch --dry-run
& $cli @batch
# 仅在需要恢复时运行下一行
& $cli @batch --resume
```

从源码运行时请使用安装了本工程的 Python，按需设置 `$env:WHISPER_SUBTITLE_MODEL_DIR = "$PWD\models\huggingface"`。`python -m whisper_subtitle` 与 `whisper` 可替换上述 EXE。旧调用如 `transcribe input.wav -o out` 保留英文 `en`、TXT 及源旁 Text 副本规则，可能覆盖同名文件。旧 `--desktop` 与新选项互斥。中文防幻觉请显式用 `cn2`，其他预设为 `cn`、`en2`。`worker` 仅用于原有 Desktop IPC v1。

CLI、目录监听和 MCP 默认使用 `qwen3-asr-1.7b`。需要小模型时传 `--model qwen3-asr-0.6b`。两档均需本地 ForcedAligner。自动识别语言超出逐词对齐支持范围时，改用 `--format md,txt`。详见[模型能力](development/qwen_asr.md)和[升级指南](migration/legacy_entrypoints.md)。

`transcribe` 和 `watch` 支持 `--recognition-profile standard|smart|precision`。默认标准与旧调用共用配置指纹。两种复听策略各有独立指纹，切换策略后请使用新的输出目录或明确冲突处理方式。需要局部复听时请包含 `srt`。仅生成文本且无词时间时跳过这些复听。MCP 继续沿用原默认行为。更多触发条件见[识别策略](development/qwen_asr.md#选择识别策略)。

```powershell
& $cli transcribe "D:\录音\采访.wav" -o "D:\字幕" --preset cn2 --format txt,srt --recognition-profile precision
```

指定 `--format`、`--preserve-tree`、`--skip-existing`、`--on-conflict`、`--dry-run`、`--resume` 或 `--report json-v1` 即进入自动化模式。

- `--dry-run` 递归扫描，使用有超时的容器探测器，不建输出、数据库或持久任务，不加载权重。返回的预演 ID 仅用于本次报告。`duration_seconds` 为可探测时长之和，`unknown_duration` 单列。预演不锁定未来目标。
- `--format` 支持 txt、md、srt 的非重复逗号组合，默认 txt。SRT 使用 ForcedAligner 对齐的逐词时间戳。只生成选中格式。默认写当前目录。`--preserve-tree` 要求指定 `--output`，单文件直接写根目录，目录按相对路径展开。避免把输入根设成输出根。跳过嵌套输出目录、隐藏前缀和临时下载文件。
- 新模式默认 `fail`。冲突项不推理，其他独立项继续。`--skip-existing` 等同 `--on-conflict skip`，有效文件保留，仅生成缺失格式。已记录的结果按来源、文件指纹、配置和 SHA-256 复核。无清单的旧 TXT/MD 要求非空 UTF-8 且无 NUL，SRT 另查序号、时间和正文。仅能确认这类旧文件的结构，无法证明内容或原模型。已记录且哈希一致的静音空结果可以复用。
- `auto_rename` 为所有格式统一追加 ` (2)` 等后缀。即使保留目录，同一级的 `01.mp3` 与 `01.mp4` 也会撞名。选自动改名或拆分目录。`overwrite` 仅限 CLI 显式指定的磁盘旧目标，发布前重验原哈希。批内冲突、其他来源已有归属和其他自动化任务的预留不允许覆盖。MCP 禁用覆盖。
- `%LOCALAPPDATA%\WhisperSubtitle\automation.sqlite3` 存储路径、模型位置、预设参数、逐文件尝试和逐格式摘要，不存转录正文。每个用户的自动化进程共享预留。每个进程单路推理，MCP 会话和监听进程各维护独立的 Worker 模型缓存，空闲约 900 秒释放。桌面、旧 CLI 与新自动化不共享内存、队列和锁。避免多个进程同时占用 GPU 或写同一目录。
- `--resume` 查找 CLI 相同配置的最新批次，保留任务 ID。输入列表、模型路径、预设、参数或输出选项不匹配时先重新预演。媒体指纹由大小、纳秒修改时间和文件标识组成。旧结果失效时按冲突策略处理。修改文件时若刻意保留这些属性，或直接替换同路径模型权重，请使用新输出根。不要手改清单。原子发布前记录预期哈希，进程崩溃后只信任与落盘文件相符的记录。缺少一种格式时允许重新推理该文件。
- `--progress jsonl` 保留逐行 UTF-8 的 `type=progress` 和原字段，日志及最终 v1 清单走 stderr。批处理脚本建议使用 `--report json-v1`，stdout 只含最终一个 JSON 对象，进度改走 stderr。清单含 `task_id`、`counts`、`files`、`elapsed_seconds`、`model_loads` 等。`targets` 是计划，`outputs` 为已确认路径，`reason` 解释失败或跳过，`conflicts` 也列出自动改名前或已跳过的旧目标。计数省略零项。预演成功、正常成功或全跳过返回 0，失败或待确认冲突返回 1，参数错误返回 2，协作中断返回 130。单个失败不抹掉已落盘的其他格式。

## 调整字幕风格

`transcribe` 显式输出 SRT 时可指定 `--subtitle-style`。`reflow` 可对原字幕离线重排，默认使用 `standard`。两项都支持 `custom` 与 `--subtitle-options` JSON 对象。未传风格的旧 `transcribe --format srt` 保留原来 18 字单行默认值。显式选择 `standard` 时，英文预设与桌面一样使用每行 42 字。

| 风格 | 中文／英文每行字数 | 行数 | 时长范围 | 每秒字数 | 间隔 |
| --- | --- | --- | --- | --- | --- |
| `standard` 标准 | 18／42 | 1 | 0.8–7 秒 | 20 | 80 ms |
| `film` 影视 | 20／40 | 2 | 1–6 秒 | 17 | 80 ms |
| `course` 课程 | 24／48 | 2 | 1.2–8 秒 | 18 | 100 ms |
| `short` 短视频 | 12／24 | 1 | 0.6–3 秒 | 22 | 50 ms |
| `custom` 自定义 | 未填字段使用当前排版语言的标准值 | | | | |

```powershell
& $cli transcribe 'D:\课件\第一课.mp4' --format srt --preset cn2 --subtitle-style course -o 'D:\字幕'
& $cli reflow 'D:\字幕\第一课.srt' --style film
& $cli reflow 'D:\字幕\第一课.srt' -o 'D:\字幕\第一课.教学.srt' --style custom --subtitle-options '{"max_characters_per_line":24,"max_lines_per_cue":2}'
```

新文件默认在原字幕旁，名为 `第一课.reflow.srt`，重名时使用 `第一课.reflow-2.srt` 等。指定 `-o` 时请使用新文件名和已有的本机目录。源字幕必须仍在原位置且未修改。`reflow` 不读取媒体，不启动模型，不替换已有文件，也不改原转录清单。要尝试更多风格，请继续使用原始 SRT。

桌面和 `transcribe` 成功写出非空、完整逐词时间的 SRT 后才会缓存。跳过既有输出、预演、MCP 及 `watch` 不会新增缓存。缓存含转录明文和命中术语，七天后失效。运行 `& $cli clear-subtitle-cache` 可以清除当前用户的重排缓存，保留导出的文件。详细限制与停用方法见[逐词排版与本地缓存](development/qwen_asr.md)。

## 前台监听

```powershell
& $cli watch 'D:\待转录' -o 'D:\转录结果' --preserve-tree --format md,srt --preset cn2 --skip-existing --stable-seconds 10 --interval 2
```

不注册服务。每轮最多处理 32 条，大小、修改时间与文件标识在稳定窗口内保持一致并可读取后入队。复制很慢时请加长窗口，或先使用 `.part` 扩展名，完成后再改名。锁定文件等待后续轮询。失败项再等一个窗口后重试一次，同一指纹最多尝试两次。监测到变化时重新等待，若目标已失效会报告冲突。改名后的路径按新来源处理。Ctrl+C 停止，重启补扫并复核已完成输出。已取消项需主动对原监听命令加 `--resume`。同一输入输出对只允许一个监听者。恢复、重试和取消均以文件为粒度，已进入原生推理时需要等到下个取消检查点。

## 本机 Codex 配置

### 已安装本地插件时

在桌面输入框键入 `@Whisper`，从候选中选择带应用图标的 **Whisper**。出现蓝色插件标签后，接着输入「扫描待转录目录，先告诉我文件数和总时长」或「将待转录目录批量转录为 Markdown 和 SRT，跳过已有结果」。只输入名称不会提交任务。

个人插件 `whisper-subtitle@local` 由本机插件市场管理。用 `codex plugin list --marketplace local --json` 查看安装和启用状态。插件通过 Node.js 启动固定的便携 CLI，使用 `whisper_local` 提供八个工具。个人插件的配置和路径留在本机，其他机器仅下载便携版时可使用下方直连方式。避免同时启用两种连接。

### 直接连接 MCP

将下面一段放入本机 Codex 的 `config.toml`，替换路径，先确认输入目录存在并重新启动客户端。仅支持有权启动本机进程及访问这些目录的客户端，远程沙箱不会自动获得本机磁盘访问权限。

```toml
[mcp_servers.whisper_subtitle]
command = 'D:\Apps\Whisper\Whisper-CLI.exe'
args = ['mcp', '--input-root', 'D:\待转录', '--output-root', 'D:\转录结果']
startup_timeout_sec = 90
tool_timeout_sec = 300
```

用 `codex mcp get whisper_subtitle --json` 核对。卸载可执行 `codex mcp remove whisper_subtitle` 或删除对应 TOML 段并重启。不会删除媒体和结果。仅在用户允许客户端接收正文后，才可在启动参数数组末尾加入 `'--allow-text'` 并重启。会话重启后需再用相同路径、格式和预设、`policy="skip"` 提交以核验并重新取得任务 ID。每次实际读取还需要 `consent=true`。该标志表达客户端已取得同意，程序无法代替用户核验这一点。启动参数无法由工具扩大。不要把整个磁盘、配置目录或敏感文件夹设为授权根。

服务使用 MCP SDK 的 stdio 传输。stdout 专供协议。无 HTTP、任意命令、通用文件读取或删除工具。拒绝相对路径、父级、符号链接、目录联接、硬链接、UNC 和映射网络驱动器。请选择由本人控制的普通本地目录，不要在运行期间交换目录链接。进程内 Worker 随会话退出，媒体探测子进程超时或取消后关闭。队列最多等待 16 批。`--timeout` 是开始执行后请求协作取消的秒数，默认 86400，客户端调用超时另计。

### 工具输入与返回示例

`tools/list` 给出实时 JSON Schema。下表为节选，ID 和目录仅作示例。`scan_media`、`transcribe`、`batch_transcribe` 共用可选参数 `output:string`（默认授权根）、`formats:string="md,srt"`、`preserve_tree:boolean=true`、`policy:fail|skip|auto_rename`、`model:string="qwen3-asr-1.7b"`、`preset:string="en"`。扫描和结果支持 `offset:int=0`、`limit:int=50`（1–100）。文件序号、分页和字符偏移均从 0 开始。路径用本地绝对路径。

| 工具 | 输入示例 | 返回节选 | 失败时 |
| --- | --- | --- | --- |
| list_models | `{}` | `{"models":[{"model":"qwen3-asr-1.7b","registered":true,"installed":true,"available":true,"reason":null}]}` | 依据 reason 检查模型、对齐目录和运行库。可用性是预检，显存不足仍会导致加载失败。 |
| scan_media | `{"path":"D:\\待转录","policy":"skip","preset":"cn2","limit":10}` | `{"total":3,"duration_seconds":19.34,"unknown_duration":0,"files":[{"status":"pending"}]}` | 检查路径和逐项 reason，未知时长不推算。 |
| transcribe | `{"path":"D:\\待转录","preset":"cn2","policy":"skip","idempotency_key":"course1"}` | `{"task_id":"a","reused":false}` | 队满后使用同一键重试。 |
| batch_transcribe | `{"paths":["D:\\待转录\\一.wav"],"idempotency_key":"one"}` | `{"task_id":"b","reused":false}` | 传一个目录或 1–1000 个文件，共同父目录为相对根。换请求须换键。 |
| get_status | `{"task_id":"a"}` | `{"status":"running","queue_position":0,"current":"D:\\待转录\\一.wav","progress":0.2,"eta_seconds":null}` | 仅支持当前会话 ID。等待位置从 1 开始，进度按文件计。 |
| cancel_task | `{"task_id":"a"}` | `{"status":"running","cancel_requested":true}` | 重复调用安全，继续轮询直至终态。 |
| retry_failed | `{"task_id":"b"}` | `{"task_id":"c","reused":false}` | 仅接受终态原任务中的 failed，重复调用复用子任务，禁止递归重试。 |
| get_results | `{"task_id":"b","offset":0,"limit":10}` | `{"counts":{"success":1},"files":[{"outputs":{"md":"D:\\转录结果\\一.md"}}]}` | 默认无正文。被篡改或未经程序验证归属的旧文件拒绝读取。 |

幂等键是同一会话的可选字符串，最长 128 字符。提交后轮询 `queued → preparing → running → completed/failed/cancelled`。部分成功也会进入 failed。失败重试任务在状态中带 `parent_id`。合并原批次和子任务清单时按来源取最后结果，冲突单独列为待确认。

经授权的 `get_results` 例子为 `{"task_id":"b","file_index":0,"format":"srt","consent":true,"start":0,"length":4000}`。单次取 1–8000 个字符，格式为 md、txt 或 srt，返回 `{"text":"…","next":4000}`，下次从 next 继续，null 表示结束。每次核验磁盘内容哈希。使用[中文工作流模板](codex-course-notes.md)完成后续整理。

## 排障与复验

- `check` 失败时检查完整便携目录及模型。源码运行可设置 `WHISPER_SUBTITLE_MODEL_DIR`。专用分发包请指定实际安装的模型。
- 输入被占用或输出损坏时保留原件，关闭占用程序，重新预演，选择新目录或自动改名。未经确认不要覆盖。清单写入失败时先检查本地应用数据目录和输出盘空间。任务中断后保留数据库，避免无依据认定成功。
- `python -m pytest -q` 运行无 GPU 契约测试。安装 FFmpeg、开发依赖和真实模型后，在仓库根目录执行 `python tests/benchmark/run_automation_validation.py --exe dist/Whisper/Whisper-CLI.exe`。使用临时夹具、真实客户端与模拟笔记，不会修改 Codex 全局配置。省略 `--exe` 验证源码。
- 回滚时先退出监听、客户端与桌面，移除 MCP 配置。使用先前版本的完整目录，或回退本次提交后按[发布流程](../tools/release/README.md)重新构建。单独保留媒体、结果、笔记和自动化数据库，旧版本不会消费新清单。
