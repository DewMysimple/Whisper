# WhisperSubtitle

WhisperSubtitle is a local, offline-first subtitle transcription application for Windows 11 x64. It combines a Tauri 2 desktop shell, a React/TypeScript workbench, and a persistent Python Worker powered by `faster-whisper`/CTranslate2 or Qwen3-ASR/PyTorch.

It is designed for people who want to transcribe their own audio and video files without uploading media to a web service. The application has no account system, no backend server, and no production localhost service. A compatible local Whisper model and NVIDIA runtime are external prerequisites for the packaged Windows workflow.

> Current status: active development, version `0.1.0`. The repository contains the source and the reproducible Windows packaging pipeline; generated release directories are not committed.

[中文说明](#中文说明) · [Architecture](#architecture) · [Installation](#installation) · [Development](#development) · [Documentation](#documentation)

## What it does

- Transcribes a single media file or a folder from the command line or the desktop application.
- Provides four shared Chinese/English presets, with the Python registry as the single source of truth.
- Produces TXT, Markdown, and timestamp-based SRT output.
- Keeps the inference model warm in a persistent Worker, with task queueing, cancellation, progress events, and idle model release.
- Supports both an interactive Tauri desktop workflow and a headless JSON-lines Worker for controlled integration.
- Performs bounded output previews and keeps the production WebView disconnected from arbitrary network endpoints.
- Provides model/parameter and hardware workbenches; settings apply to the next task while queued/running tasks keep their frozen configuration.
- Supports local Qwen3-ASR 1.7B/0.6B models with a shared ForcedAligner, alongside the existing Whisper models and default Large V3 Turbo.

## Presets

| CLI alias | Mode | Intended use |
| --- | --- | --- |
| `cn` | Chinese standard | Chinese speech with the standard context and post-processing strategy |
| `cn2` | Chinese anti-hallucination | Chinese speech with stricter thresholds, disabled previous-text context, and repetition cleanup |
| `en` | English standard | English speech with the standard context and post-processing strategy |
| `en2` | English anti-hallucination | English speech with stricter thresholds and trailing hallucination cleanup |

The default CLI preset is `en`. Desktop preset selection and Worker requests are derived from the same Python registry in `src/whisper_subtitle/domain/presets.py`. Supported model identities are maintained separately in `src/whisper_subtitle/domain/models.py` and projected into TypeScript and Rust by `tools/codegen/generate_model_catalog.py`. The desktop model/parameter workbench offers the settings supported by the selected backend, saved independently for each model/preset. Local model validation and frozen task snapshots remain enforced. See [Qwen setup and capabilities](docs/development/qwen_asr.md).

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
TranscriptionService → faster-whisper / CTranslate2 or Qwen / PyTorch → TXT / Markdown / SRT
```

The runtime boundary is deliberate:

- `apps/web` owns the desktop workbench, settings, task history, metrics, and presentation state.
- `apps/desktop/src-tauri` owns the native window, exact Tauri commands, Worker lifecycle, and protocol validation.
- `src/whisper_subtitle` owns model and preset catalogs, transcription orchestration, media discovery, runtime checks, post-processing, and output storage.
- `contracts/desktop_ipc/v1` defines the cross-language Desktop IPC contract.
- The production desktop loads local compiled assets and starts a controlled Worker process; it does not open a browser or listen on localhost.

## Installation

### Runtime prerequisites

- Windows 11 x64
- Python 3.10 or newer for source development
- Node.js 24.x and Corepack/pnpm for the React/Tauri development toolchain
- A compatible NVIDIA driver/GPU for the intended packaged workflow
- A local Whisper model, normally `large-v3-turbo`

### Set up the source tree

From PowerShell:

```powershell
git clone <repository-url>
cd WhisperSubtitle

py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

corepack enable
corepack pnpm install
```

The model is not stored in Git. For source CLI usage, point the process at a compatible local model snapshot:

```powershell
$env:WHISPER_SUBTITLE_MODEL_DIR = "D:\models\large-v3-turbo"
```

The packaged desktop resolves its model from the packaged resource layout; the environment variable above is primarily for source CLI and Worker development. The environment check reports missing Python packages and model path problems before transcription starts. Inference hardware is selected automatically when a task starts and the resolved device is recorded with the task:

```powershell
python -m whisper_subtitle check
```

## Usage

### Command line

```powershell
# Transcribe one file using the Chinese anti-hallucination preset
whisper-subtitle transcribe "D:\media\lecture.mp4" --preset cn2

# Transcribe a folder and write results below a chosen output directory
whisper-subtitle transcribe "D:\media\course" --preset en2 --output "D:\transcripts"

# Emit machine-readable JSON-lines progress
whisper-subtitle transcribe "D:\media\interview.wav" --preset en --progress jsonl

# Also create the desktop-oriented Markdown output
whisper-subtitle transcribe "D:\media\interview.wav" --preset en --desktop
```

The same commands can be invoked without installing the console script:

```powershell
python -m whisper_subtitle transcribe "input.mp4" --preset en2
```

Legacy CLI calls can overwrite files and keep a source-side TXT copy. For protected folder batches use the portable console executable or the same flags with Python. Preview first, then remove `--dry-run`. Use `--resume` with the same settings after an interruption.

```powershell
.\dist\WhisperSubtitle\WhisperSubtitle-CLI.exe transcribe "D:\media" -o "D:\results" --format md,srt --preserve-tree --preset cn2 --skip-existing --dry-run
```

See the [automation guide](docs/automation.md) for foreground `watch`, local stdio `mcp`, output policies, permissions and troubleshooting.

Desktop output offers **source** (beside each media file), **folders** (TXT/Markdown in `Text`, subtitles in `SRT`), or **custom** (directly in the chosen folder). Overwrite confirmation applies to old files on disk. Different media in one batch and queued/running tasks cannot reserve the same output, even with overwrite enabled; choose automatic renaming or a different destination. Automatic renaming avoids both existing files and reserved targets, using the same suffix across a media file's formats. Skip records skipped media without counting old files as generated output.

Whisper decoding diagnostics identify segments that trigger review rules; zero flagged segments means the rules were evaluated, not that recognition is guaranteed correct. Qwen does not provide these Whisper probability/temperature metrics, so its task details show that the metrics are unavailable, including for older Qwen history with zero-valued diagnostic objects. Language and terminology checks remain available independently.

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
apps/desktop/src-tauri/target/release/whisper-subtitle-desktop.exe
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

GitHub Actions runs repository/catalog/style checks, Web checks/build, model-free Python tests (including Python 3.10), Rust Host checks on Windows, and browser E2E on push/PR/manual dispatch. Hosted CI does not certify Windows 11 desktop behavior, GPU/model inference, or frozen releases; see [CI and real acceptance commands](docs/development/continuous_integration.md).

## Windows packaging

Build the complete portable directory (ZIP is optional):

```powershell
corepack pnpm release:build
```

The two user-facing artifacts are deliberately shallow:

```text
dist/WhisperSubtitle/WhisperSubtitle.exe
dist/WhisperSubtitle.sha256
```

The directory contains the complete runtime. Generate a ZIP for distribution with `corepack pnpm release:archive`, or build both with `corepack pnpm release:build:archive`. Successful builds remove their temporary environments and staged copies; `corepack pnpm workspace:finish` clears remaining build caches and old releases after task verification. Technical Worker, CUDA, model, manifest, and SBOM files are grouped below `WhisperSubtitle/_internal/`; do not distribute the raw executable from Cargo `target/`. To additionally create the offline current-user NSIS medium under `dist/installer/`, run `corepack pnpm release:build:installer`. Target machines do not need Python, Node.js, or Rust, but they still need Windows 11, WebView2, and a compatible NVIDIA GPU/driver. See [the release guide](tools/release/README.md).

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

WhisperSubtitle 是面向 Windows 11 x64 的本地离线字幕转录工具。它使用 Tauri 2 + React/TypeScript 构建桌面界面，使用常驻 Python Worker 调用 `faster-whisper`/CTranslate2 或 Qwen3-ASR/PyTorch 推理，并输出 TXT、Markdown 和带真实片段时间戳的 SRT。

程序在本机转录，生产桌面不启动 localhost 服务，也不依赖账号或后端。授权 AI 客户端读取结果时需另行确认其数据处理方式。运行时需要本地 Whisper 模型；目标发布环境还需要兼容的 NVIDIA 驱动/GPU。

四种预设为：`cn` 中文标准、`cn2` 中文防幻觉、`en` 英文标准、`en2` 英文防幻觉。CLI、桌面界面和 Web 参数展示都从 `src/whisper_subtitle/domain/presets.py` 的同一注册表派生，避免界面参数与实际推理参数漂移。

桌面提供模型与参数、硬件优化工作台，支持原有 Whisper 和本地 Qwen3-ASR 两档，默认仍为 Turbo。旧 CLI 保留原目录布局；桌面可选“跟随／文件夹／自定义”。覆盖只允许替换磁盘旧文件，不能绕过批内或活跃任务的输出占用。Qwen 未提供 Whisper 解码质量指标，详情明确说明不适用，保留语言与术语核查信息。

开发者可以先运行 `python -m whisper_subtitle check` 检查依赖、CUDA 和模型路径，再使用 `corepack pnpm desktop:dev` 启动桌面开发环境。普通 CI 与真实 GPU／冻结 Worker／正式 EXE 验收分别执行，见[持续集成说明](docs/development/continuous_integration.md)。

## License

This repository currently does not include a license file. Redistribution and reuse are not granted unless the maintainer provides separate permission.
