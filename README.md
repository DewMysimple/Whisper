# Whisper

Whisper creates TXT, Markdown and SRT files from local audio or video on Windows 11 x64. It uses **Qwen3-ASR 1.7B** by default. Choose **Qwen3-ASR 0.6B** for a smaller model. Both use a shared ForcedAligner for word timing. The desktop runs locally without an account or network service.

**Upgrading from WhisperSubtitle?** The six OpenAI Whisper model variants have retired. See the [migration guide](docs/migration/legacy_entrypoints.md) for settings, task history and script changes. The Python package remains `whisper_subtitle` for compatibility.

[中文说明](#中文说明) · [Architecture](#architecture) · [Installation](#installation) · [Development](#development) · [Documentation](#documentation)

## What it does

- Transcribes a single media file or a folder from the command line or the desktop application.
- Keeps named glossaries locally. Apply selected terms to recognition hints in the model settings.
- Batches long recordings on CUDA when memory permits and prefetches one audio file at a time.
- Provides four shared Chinese/English presets, with the Python registry as the single source of truth.
- Produces TXT, Markdown, and timestamp-based SRT output. Choose standard, film, course, short-video or custom subtitle layouts.
- Exports a new subtitle file from cached word timings without decoding the media again. The desktop and explicit CLI SRT jobs retain local, unencrypted transcript data for up to seven days of reuse. See [cache limits and cleanup](docs/development/qwen_asr.md).
- Keeps the inference model warm in a persistent Worker, with task queueing, cancellation, progress events, and idle model release.
- Supports both an interactive Tauri desktop workflow and a headless JSON-lines Worker for controlled integration.
- Performs bounded output previews and keeps the production WebView disconnected from arbitrary network endpoints.
- Keeps model, profile and hardware settings fixed for queued and running tasks.
- Supports folder watching, resumable batches and restricted local MCP tools. See the [automation guide](docs/automation.md).

## Presets

| CLI alias | Mode | Intended use |
| --- | --- | --- |
| `cn` | Chinese standard | Standard Chinese formatting |
| `cn2` | Chinese anti-hallucination | Chinese formatting with repetition cleanup |
| `en` | English standard | Standard English formatting |
| `en2` | English anti-hallucination | English formatting with trailing repetition cleanup |

The recognition profile defaults to `standard`. Select `smart` to check strong timing conflicts and suspected glossary errors, or `precision` to also review possible omissions and terms repeated across the file. These checks use aligned words. SRT enables alignment automatically. See [measurements and limits](docs/development/qwen_calibration.md).

The default CLI preset is `en`. All four presets use automatic speech language detection. They control formatting and cleanup. Translation is unavailable. Desktop preset selection and Worker requests are derived from the same Python registry in `src/whisper_subtitle/domain/presets.py`. Supported model identities are maintained separately in `src/whisper_subtitle/domain/models.py` and projected into TypeScript and Rust by `tools/codegen/generate_model_catalog.py`. The desktop model/parameter workbench offers the settings supported by the selected backend, saved independently for each model/preset. Local model validation and frozen task snapshots remain enforced. See [Qwen setup and capabilities](docs/development/qwen_asr.md).

## Architecture

```text
React / TypeScript WebView
          │ typed DesktopBridge
          ▼
Tauri 2 / Rust Host
          │ validated Desktop IPC v1
          ▼
persistent Python Worker
          │
          ▼
TranscriptionService → PyAV + Silero VAD → Qwen3-ASR + optional alignment → TXT / Markdown / SRT
```

- `apps/web` owns the desktop workbench, settings, task history, metrics, and presentation state.
- `apps/desktop/src-tauri` owns the native window, exact Tauri commands, Worker lifecycle, and protocol validation.
- `src/whisper_subtitle` owns model and preset catalogs, transcription orchestration, media discovery, runtime checks, post-processing, and output storage.
- `contracts/desktop_ipc/v1` defines the cross-language Desktop IPC contract.
- The production desktop loads local compiled assets and starts a controlled Worker process. It does not open a browser or listen on localhost.

## Installation

### Portable desktop and CLI

Keep the complete `Whisper` folder together. Open `Whisper.exe` for the desktop or run `.\Whisper-CLI.exe check` in PowerShell inside that folder. The portable build includes model weights and runtimes. Windows 11 x64 and WebView2 are required. Use a compatible NVIDIA driver for GPU inference. CPU execution uses FP32.

### Set up the source tree

Use Python 3.10 or newer, Node.js 24.x, Corepack and the pinned Rust toolchain. From a PowerShell session with Windows C++ Build Tools available, run the following commands. The Torch install shown targets the CUDA build used by the Windows packaging scripts. For a CPU development environment, skip that line.

```powershell
git clone <repository-url> Whisper
cd Whisper
py -3 -m venv whisper_env
.\whisper_env\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install torch==2.11.0 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -e ".[dev]"
corepack enable
corepack pnpm install --frozen-lockfile
```

Git excludes model weights. Set up the [local models and shared aligner](docs/development/qwen_asr.md) before running inference. Point the CLI at the directory containing all model folders. Keep the environment variable name even after upgrading.

```powershell
$env:WHISPER_SUBTITLE_MODEL_DIR = "$PWD\models\huggingface"
python -m whisper_subtitle check
```

The check verifies import availability and local model structure. Test real media to confirm GPU readiness.

## Usage

### Command line

For a protected folder batch, preview first, then remove `--dry-run`. Use `--resume` with the same settings after an interruption. The portable CLI accepts the same options as `whisper` in the project environment.

```powershell
.\dist\Whisper\Whisper-CLI.exe transcribe "D:\media" -o "D:\results" --format md,srt --preserve-tree --preset cn2 --skip-existing --dry-run

# In an activated project environment
whisper transcribe "D:\media\lecture.mp4" --preset cn2 --format txt,srt -o "D:\results"
whisper transcribe "D:\media\interview.wav" --model qwen3-asr-0.6b --preset en --format txt --progress jsonl
python -m whisper_subtitle transcribe "input.mp4" --preset en2 --format md
```

Using `--format` opts into explicit batch output policies. Older calls such as `whisper transcribe input.wav` can overwrite files and keep an additional source-side TXT copy.

See the [automation guide](docs/automation.md) for foreground `watch`, local stdio `mcp`, output policies, permissions and troubleshooting.

Desktop output offers **source** (beside each media file), **folders** (TXT/Markdown in `Text`, subtitles in `SRT`), or **custom** (directly in the chosen folder). Overwrite confirmation applies to old files on disk. Different media in one batch and queued/running tasks cannot reserve the same output, even with overwrite enabled. Choose automatic renaming or a different destination. Automatic renaming avoids both existing files and reserved targets, using the same suffix across a media file's formats. Skip records skipped media without counting old files as generated output.

Qwen provides language and terminology checks. It does not report decoding probabilities or temperature fallback metrics. SRT timing is supported for 11 of the 30 recognition languages. See [model capabilities](docs/development/qwen_asr.md#参数和硬件).

### Desktop application

Build the WebView assets and launch the Tauri development application:

```powershell
corepack pnpm desktop:dev
```

To build the local desktop executable without creating an installer:

```powershell
corepack pnpm desktop:build
```

This command produces a developer acceptance executable at:

```text
apps/desktop/src-tauri/target/release/whisper-desktop.exe
```

That Cargo path is not the final application package. A complete user-facing build is always assembled directly under `dist/` as described below.

## Development

Useful commands from the repository root:

```powershell
# Browser/mock UI with Vite HMR on http://127.0.0.1:1420
corepack pnpm web:dev
# Windows shortcut that also opens the browser
.\runStart.cmd

# Real Tauri desktop + Worker with the same Vite HMR server
corepack pnpm desktop:dev
# Equivalent root shortcut: npm run dev

# Frontend build
corepack pnpm build

# Repository and frontend checks: generated catalogs, hygiene, memory, format,
# lint, types, and browser unit tests
corepack pnpm check

# Python tests (use an interpreter where this project is installed)
.\whisper_env\Scripts\python.exe -m pytest -q

# Rust host checks
Push-Location apps/desktop/src-tauri
cargo fmt --check
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
Pop-Location

# Browser end-to-end tests
corepack pnpm e2e
```

The frontend's Vite/Playwright loopback server exists only for development and tests. It is not part of the production runtime. The Tauri host keeps `connect-src 'none'` in its production CSP, and the Worker communicates over controlled stdin/stdout JSON-lines rather than an HTTP endpoint.

GitHub Actions runs repository/catalog/style checks, Web checks/build, model-free Python tests (including Python 3.10), Rust Host checks on Windows, and browser E2E on push/PR/manual dispatch. Hosted CI does not certify Windows 11 desktop behavior, GPU/model inference, or frozen releases. See [CI and real acceptance commands](docs/development/continuous_integration.md).

## Windows packaging

Build the complete portable directory (ZIP is optional):

```powershell
corepack pnpm release:build
```

The portable build produces these entries.

```text
dist/Whisper/Whisper.exe
dist/Whisper/Whisper-CLI.exe
dist/Whisper/_internal/
dist/Whisper.sha256
```

The directory contains the complete runtime. Generate a ZIP for distribution with `corepack pnpm release:archive`, or build both with `corepack pnpm release:build:archive`. Successful builds remove their temporary environments and staged copies. `corepack pnpm workspace:finish` clears remaining build caches and old releases after task verification. Technical Worker, CUDA, model, manifest, and SBOM files are grouped below `Whisper/_internal/`. Do not distribute the raw executable from Cargo `target/`. To additionally create the offline current-user NSIS medium under `dist/installer/`, run `corepack pnpm release:build:installer`. Target machines do not need Python, Node.js or Rust. See [the release guide](tools/release/README.md).

## Repository layout

```text
src/whisper_subtitle/       Python domain, application, Worker, CLI, and infrastructure
apps/web/                   React/TypeScript desktop workbench and browser tests
apps/desktop/src-tauri/     Tauri 2 / Rust host and Worker supervisor
contracts/                  Versioned Desktop IPC schemas
tests/                      Python, protocol, architecture, UI, and integration tests
docs/                       Current architecture, development, migration, and packaging docs
tools/codegen/              Generated catalog projection tools
tools/maintenance/          Repository policy and hygiene tools
tools/release/              Windows portable ZIP and optional installer pipeline
wiki-memory/                Current engineering memory and historical audit records
AGENTS.md                   Agent startup, validation, memory, and delivery gates
```

Local models, virtual environments, caches, generated build output, and local Agent/tool state are intentionally outside the product source boundary. They are ignored, and periodic maintenance must not delete them without explicit authorization.

## Documentation

- [Current architecture](docs/architecture/current_architecture.md)
- [Extension guide](docs/development/extension_guide.md)
- [Periodic maintenance guide](docs/development/maintenance_guide.md)
- [Windows packaging](tools/release/README.md)
- [Repository policy](docs/repository_policy.md)
- [Project documentation index](docs/README.md)
- [Engineering memory](wiki-memory/README.md)

## 中文说明

[本机批量转录指南](docs/automation.md)介绍便携 CLI、只读预演、断点恢复、目录监听与 Codex MCP 配置。[课程整理模板](docs/codex-course-notes.md)仅在获得正文授权后分段读取结果，由客户端另存笔记。

Whisper 面向 Windows 11 x64，在本机将音视频转成 TXT、Markdown 和 SRT。完整便携版直接打开 `dist/Whisper/Whisper.exe`，命令行入口为同目录下的 `Whisper-CLI.exe`。复制时保留整个目录。

默认识别模型是 Qwen3-ASR 1.7B，也可选较小的 0.6B。两档共享 ForcedAligner 0.6B。识别支持 30 种语言，SRT 逐词对齐支持其中 11 种。CPU 使用 FP32，兼容的 NVIDIA 显卡可使用 CUDA。详见[本地模型与推理说明](docs/development/qwen_asr.md)。

四种预设为 `cn` 中文标准、`cn2` 中文防幻觉、`en` 英文标准和 `en2` 英文防幻觉。各预设默认自动识别语言，区别在于后处理和排版。桌面可选“跟随／文件夹／自定义”。覆盖只允许替换磁盘旧文件，不能绕过批内或活跃任务的输出占用。

升级前请阅读[迁移指南](docs/migration/legacy_entrypoints.md)。旧模型已下线，旧任务不会自动切换模型重跑。安装了本机 Codex 插件后，输入 `@Whisper` 并选中带应用图标的候选项，即可要求扫描目录或转录文件。向外部 AI 客户端提供转录正文前，请核对其数据处理方式。

在「模型与参数 → 参数调节 → 识别与对齐」选择识别策略。默认使用标准。智能场景按需复核切窗冲突和术语，极致精度额外检查漏字和文件内重复出现的专名。复听需要真实词时间，选择 SRT 会自动开启。详见[校准方法与实测](docs/development/qwen_calibration.md)。

字幕工作台可选标准、影视、课程、短视频和自定义风格。在任务详情中点「字幕重排 → 重排并另存」可复用本机词时间缓存。原稿须保留在原位置且未编辑。缓存为本机明文，七天有效，设置页可清理，也可用 `WHISPER_SUBTITLE_CACHE_DIR=off` 停用。见[中文使用说明](tools/release/user_guide.zh-CN.md)。

开发者可先运行 `python -m whisper_subtitle check` 检查依赖和模型路径，再用 `corepack pnpm desktop:dev` 启动桌面开发环境。普通 CI 与真实 GPU、冻结 Worker、正式 EXE 验收分别执行，见[持续集成说明](docs/development/continuous_integration.md)。

## License

This repository currently does not include a license file. Redistribution and reuse are not granted unless the maintainer provides separate permission.
