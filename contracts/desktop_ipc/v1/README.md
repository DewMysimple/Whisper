# Whisper Desktop IPC v1

Whisper uses version 1 with a matched desktop Host and Worker.

The Host exchanges one UTF-8 JSON object per line with the Worker (`python -m whisper_subtitle worker`). The Worker reserves stdout for the protocol and sends logs to stderr.

The [IPC schema](desktop_ipc.schema.json) defines the message format.

## Envelope types

### Command

```json
{
  "schema_version": 1,
  "type": "command",
  "request_id": "req-001",
  "method": "system.health",
  "params": {}
}
```

### Event

```json
{
  "schema_version": 1,
  "type": "event",
  "request_id": "req-002",
  "task_id": "task-001",
  "event": "task.queued",
  "data": {
    "position": 0,
    "input_count": 1,
    "effective_parameters": {}
  },
  "message": "任务已加入队列"
}
```

### Error

```json
{
  "schema_version": 1,
  "type": "error",
  "request_id": "req-003",
  "code": "request.invalid",
  "data": {
    "field": "params.inputs"
  },
  "message": "输入列表不能为空"
}
```

`message` may be localized and must not be parsed for state. `method`, `event`, `code`, identifiers and `data` are the machine contract.

## Commands

- `system.health`
- `system.environment`
- `system.metrics`
- `media.inspect`
- `model.load` (v1 compatibility; no hardware preference)
- `model.unload` (v1 compatibility)
- `transcription.start`
- `transcription.cancel`
- `subtitle.reflow`
- `subtitle.cache_clear`
- `worker.shutdown`

`transcription.cancel_start` is an optional preparation control. The Host uses it only after `system.health` reports `start_cancellation_version: 1`. It takes `start_request_id` and acknowledges whether the Worker registered cancellation. The original start request still resolves with `task.queued` if it has already been admitted, or a `request.invalid` error with `data.exception: "StartCancelled"` once an accepted cancellation reaches a safe boundary. Older Workers continue the original start flow. This capability is advertised in the extensible health result so older strict `worker.ready` decoders can connect to newer Workers.

### Subtitle reflow and local cache

Both subtitle commands complete through request-correlated
`command.completed` events. They run without loading a model, reading source
media, starting a transcription task or changing task history.

The optional subtitle commands are invoked by name by the paired Host. They
are omitted from the initial `worker.ready` methods to preserve startup with
older readers that validate the original method list strictly. They require
an idle Worker and do not load an ASR model.

`subtitle.reflow` accepts an existing absolute local SRT path in `source` and
all six `SubtitleParameters` fields in `subtitle`. The minimum cue duration must
be at most the maximum. The Host checks the SRT structure and rejects links,
network paths and non-files. The Worker verifies that the original SRT still
matches its cached word timings. On success, it creates a new SRT next to the
source and returns `{"path":"…"}` in `data.result`. The caller cannot supply a
destination. Missing, expired or mismatched entries produce an error and
leave existing subtitles unchanged.

`subtitle.cache_clear` takes `{}` and returns `{"removed":0}` or another
non-negative integer count in `data.result`. Only verified local timing cache
entries are eligible for removal. Media, exported SRTs, models and unrelated
files are preserved.

The Tauri bridge exposes `reflow_subtitle({source, subtitle})` and
`clear_subtitle_cache()`. It uses the same camelCase subtitle fields as
`start_transcription`, translates them to snake_case for IPC and returns the
result object directly.

### Media inspection

`system.health` may report `media_inspection_version: 1`. A matching Host may
then send `media.inspect` with `progressive: true`. That request yields
`media.inspection_progress` events containing indexed items in completion
order, followed by the existing `command.completed` with items in input
order. Diagnostics on these items include `error_code`, `cache_hit`,
`queue_ms` (relative to the start of media inspection in the Worker) and
`elapsed_ms` (including file identity checks and container probing). The
Worker also reports its queue wait and total inspection time separately.

`media.cancel_inspection` takes `inspection_request_id` and acknowledges
whether cancellation was registered. The original request still completes
after its active checks stop. Timeout and cancellation discard the running
probe child before that slot can start another child. The optional command
and event are absent from the strict legacy `worker.ready` capabilities.
Hosts that do not negotiate this capability keep the original
`media.inspect` shape and final-only response.

### `system.metrics` result

`system.metrics` remains a read-only command with empty parameters. Its
`command.completed.data.result` always retains the original v1 fields and may
include the additive nullable telemetry fields below. Older consumers can
ignore the additions; unavailable sensors are returned as `null` rather than
invented values.

| Group | Fields |
| --- | --- |
| Existing utilization | `timestamp_ms`, `cpu_percent`, `memory_percent`, `memory_used_gib`, `memory_total_gib`, `gpu_percent`, `vram_used_gib`, `vram_total_gib`, `gpu_name` |
| CPU / system | `cpu_name`, `cpu_frequency_mhz`, `cpu_physical_cores`, `cpu_logical_cores`, `system_process_count`, `system_uptime_seconds` |
| Memory / Worker | `memory_available_gib`, `swap_used_gib`, `swap_total_gib`, `worker_rss_gib`, `worker_thread_count`, `worker_handle_count` |
| NVIDIA NVML | `gpu_memory_controller_percent`, `gpu_temperature_c`, `gpu_clock_mhz`, `gpu_memory_clock_mhz`, `gpu_power_watts`, `gpu_power_limit_watts`, `gpu_fan_percent`, `gpu_driver_version`, `gpu_performance_state` |

CPU temperature, motherboard voltage/fans, DRAM frequency/timings and shared
GPU memory are not part of v1 because the packaged runtime has no reliable,
vendor-independent source for them. `cpu_frequency_mhz` is explicitly the
frequency reported by the operating system and may differ from a momentary
Boost clock shown by vendor utilities.

`transcription.start` carries an `InputSource[]`, a base preset plus validated
overrides, an output policy and an optional local `model_id`. Omitting
`model_id` selects `qwen3-asr-1.7b`. The other selectable model is
`qwen3-asr-0.6b`. Both models use the same local ForcedAligner for word timing.
The Worker rejects unsupported model IDs and recognition strategies. The
only accepted explicit strategy is `stable_primary`. The model and hardware
are frozen at submission and returned in `task.queued.data`.

When `execution` is omitted, the Worker selects CUDA device 0 if available,
using BF16 where supported, then FP16. CPU execution uses FP32.

For output confirmation, the desktop first submits the existing Worker
`fail` conflict policy. An `output.failed` error whose data contains
`exception: "OutputConflictError"` and a non-empty `paths` array represents
the exact disk or queued-reservation conflicts. Only explicit user
confirmation causes the desktop to resubmit the same frozen draft once with
the existing `overwrite` policy. Other output errors are not treated as
overwrite confirmation.

SRT is an additive v1 output capability. Existing clients may omit `srt` and
`subtitle`; that is identical to `srt.enabled = false`. When SRT is enabled,
the request must include all subtitle layout parameters:

```json
{
  "srt": { "enabled": true, "directory": null },
  "subtitle": {
    "max_characters_per_line": 18,
    "max_lines_per_cue": 1,
    "min_cue_duration_ms": 800,
    "max_cue_duration_ms": 7000,
    "max_characters_per_second": 20,
    "cue_gap_ms": 80
  }
}
```

The desktop's `source` mode writes every enabled format directly beside each
expanded input media. `folders` writes TXT and Markdown together under `Text`
and SRT under `SRT` beside each media; only directories required by enabled
formats are created. These media-relative modes use no custom root, per-target
directory overrides, or additional source copies. `custom` writes all formats
directly into the selected root. Conflict handling applies to all modes.
The additive `source`/`folders` values require a matching Host and Worker; do not
send them to older frozen Workers. `compatibility` and CLI paths stay unchanged.
The current UI migrates legacy workspace preferences to `folders`, disables
extra copies, and preserves historical task drafts.

`preserve_source_markdown` is also an additive optional v1 field. It defaults
to `false`. In custom-root mode, `preserve_source_txt` and
`preserve_source_markdown` independently request an additional copy beside
each source media under `Text` and `Markdown` respectively. In compatibility
mode the primary outputs already use those media-adjacent folders, so no
duplicate copy is planned.

SRT requests enable word timestamps at execution time and use the real word
`start` and `end` values from the local ForcedAligner. Subtitle settings
control cue splitting and layout. They do not alter the canonical presets.

## Events

- `worker.ready`
- `command.completed`
- `model.loading`
- `model.ready`
- `task.queued`
- `task.progress`
- `task.completed`
- `task.failed`
- `task.cancelled`

Task lifecycle is:

```text
task.queued
  -> task.progress*
  -> task.completed | task.failed | task.cancelled
```

Model events report automatic loading performed for transcription tasks and are
not inserted into the task lifecycle sequence. `model.load` and `model.unload`
remain as v1 compatibility commands for older frozen Workers and hosts, but the
desktop UI does not call them. `model.load` accepts only an optional `model_id`;
retired hardware preferences are rejected.

`command.completed` is the request-correlated success acknowledgement for commands
that do not naturally create a task terminal event. Its `data` contains the original
`method` and a machine-readable `result` object. It was added as a minimal v1 runtime
amendment before any Tauri consumer existed; existing command, task and error shapes
remain unchanged.

## Compatibility

- `schema_version` is the integer `1` for every v1 message.
- Unknown fields are rejected to prevent accidental silent protocol drift.
- The optional SRT fields and `preserve_source_markdown` are accepted additive
  v1 extensions; the original TXT/Markdown request shape remains valid.
- Optional `model_id`, resolved task hardware and structured output-conflict
  paths are v1 extensions.
- Unknown methods produce `protocol.unknown_method`.
- Unsupported versions produce `protocol.unsupported_version`.
- The retained CLI JSONL shape with `type: progress` is not a v1 desktop IPC message. Its PyQt5 consumer was retired in batch 7; the CLI channel remains available independently.

## Public inference controls

`tools/codegen/generate_preset_catalog.py` projects the 13 options in
`domain/parameters.py` into `ParameterOverrides` and the Web catalog. They
cover language, guidance, VAD, window size, token budget and word alignment.
Omission inherits the preset or engine value. VAD fields are flattened in
IPC and nested under `vad_parameters` before inference. The four preset IDs
choose output formatting and postprocessing. Recognition defaults to
automatic language detection independently of that choice.

Python validates with the domain normalizer and Rust validates with the
embedded schema. A matched Host and Worker are required. Old decoding and
translation parameters, secondary recognition strategies and their optional
diagnostic fields are no longer accepted. Required v1 decoding fields in
`quality_diagnostics` remain placeholders for compatibility. Qwen supplies
language, segment counts and optional hotword audit data.

## Hardware execution settings

`transcription.start.params.execution` optionally references `ExecutionSettings`.
It is a partial object with no required keys; explicit `null` and unknown fields
are invalid. `model.load` does not accept this object.

| Field | Accepted values | Omitted behavior |
| --- | --- | --- |
| `device` | `auto`, `cuda`, `cpu` | automatic |
| `compute_type` | `auto`, `float16`, `float32`, `bfloat16` | existing automatic precision |
| `device_index` | integer 0–31 | 0 |
| `cpu_threads` | integer 0–256 | CPU 4, CUDA 0 |

Explicit zero threads delegates thread selection to the inference runtime;
omission retains the historical defaults. CPU requires index 0. Explicit CUDA,
device indices and precisions are checked against PyTorch and fail clearly
when unsupported, without silent fallback. The model cache compares the model
and resolved `HardwareInfo`, and each queued task retains its own configuration.

`system.environment` still accepts empty parameters and preserves its existing
result. Optional `hardware_capabilities` contains `cpu_threads` (logical CPU
count) and `devices`, whose entries contain `device`, `device_index`, `name`, and
`compute_types`. These are actual PyTorch capabilities; NVML only supplies
metadata. Probe failure returns optional `hardware_error` instead and does not
alter the original environment availability result. Older Workers may omit both
new fields; the UI then reports that capabilities are unavailable.

Web and Rust validate the shared schema; Python uses `domain/execution.py`.
The new fields are an authorized v1 expansion requiring a matching Host/Worker,
without new commands or changes to task events and lifecycle.
