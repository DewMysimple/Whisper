# 升级到 Whisper

## 桌面与命令行

原 WhisperSubtitle 已更名为 **Whisper**。识别模型统一为 Qwen3-ASR。升级前先结束旧版正在执行的任务和监听进程，保留原始媒体、结果、设置及自动化清单。整体部署新版便携目录，避免混用不同版本的 Host、Worker 和模型。

| 入口 | 升级后的用法 |
| --- | --- |
| 桌面 | 从 `dist/Whisper/Whisper.exe` 启动，更新指向旧便携目录的快捷方式 |
| 便携 CLI | 在脚本中改为 `dist/Whisper/Whisper-CLI.exe`，先执行 `check` |
| Python CLI | 激活项目环境后用 `whisper`，兼容别名 `whisper-subtitle` 和模块 `python -m whisper_subtitle` 继续可用 |
| MCP | 保留原输入、输出授权根，配置中的命令改为新版 CLI。个人插件的展示名称是 `@Whisper`，标识仍为 `whisper-subtitle@local` |
| 模型目录 | 原环境变量 `WHISPER_SUBTITLE_MODEL_DIR` 继续生效，指向包含 Qwen 识别和对齐模型的根目录 |

若本机已有其他软件提供同名 `whisper` 命令，用便携版的完整路径或项目解释器下的 `python -m whisper_subtitle` 避免误调。

## 模型、参数和历史

- Tiny、Base、Small、Medium、Large V3 和 Large V3 Turbo 已退出模型目录。旧模型 ID 不再接受新请求。脚本可省略 `--model` 使用默认 `qwen3-asr-1.7b`，或改成 `--model qwen3-asr-0.6b`。两者都需要共享对齐模型，详见[部署说明](../development/qwen_asr.md)。
- 升级时桌面提示旧选择迁到 1.7B，旧量化精度改为自动。桌面从本机加载这两类旧设置时，会尝试在本地存储 `whisper-subtitle.desktop-state.v1.pre-qwen-preferences` 下保存一份原始偏好，保留首次备份。Qwen 自身有效的覆盖值按模型与预设保留。旧解码参数、翻译任务、复杂中英混合和中文细节复核均已退役。
- 历史记录保留原模型，不会自动改用 Qwen 重跑。需要新版结果时新建任务、选择输入与输出位置。旧结果仍在原位置，建议使用新目录复验。
- 自动化清单继续使用 `%LOCALAPPDATA%\WhisperSubtitle\automation.sqlite3`。模型或参数变化时不能按旧批次续跑。使用新计划预演，在核对了目标路径后再提交，参见[自动化指南](../automation.md)。

## 更早的入口

| 旧入口 | 新入口 |
| --- | --- |
| `core.WhisperProject` | `whisper transcribe INPUT --preset en` |
| `core.WhisperProject2` | `whisper transcribe INPUT --preset en2` |
| `core.WhisperProjectCN` | `whisper transcribe INPUT --preset cn` |
| `core.WhisperProjectCN2` | `whisper transcribe INPUT --preset cn2` |
| `gui.WhisperPyQtGUI` | 批次 7 后使用安装快捷方式或完整便携版 `dist/Whisper/Whisper.exe` |
| 旧模块后处理函数 | `whisper_subtitle.domain.postprocess` |
| 旧模块 `process_video/main` | `TranscriptionRequest` + `TranscriptionService` |
| `core.presets` 字典 | `whisper_subtitle.domain.presets` 类型化注册表 |
| `utils.test_env` | `infrastructure.environment_check`，旧路径暂保留转发 |

旧 `Preset.module/script` 元数据已删除。preset 现在只包含业务身份、显示信息、推理参数和后处理策略。

新架构批次 7 已退役 `python -m whisper_subtitle gui` / `whisper-subtitle gui` 和 VBS 启动器。当前 CLI 提供 `transcribe`、`check`、`worker`、`watch` 和 `mcp`。桌面界面由 Tauri EXE 承担。
