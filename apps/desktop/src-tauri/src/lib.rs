mod output_audit;
mod power;
mod protocol;
mod protocol_quality;
#[cfg(windows)]
mod windows_notification;
mod worker_host;

use std::path::PathBuf;
use std::process::Command;
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
use std::time::Duration;

use power::{PowerActionStatus, PowerCapabilities, PowerManager};
use serde::Serialize;
use serde_json::Value;
use tauri::{Emitter, Manager, State};

#[cfg(windows)]
use std::os::windows::process::CommandExt;
use worker_host::{
    BridgeSubtitleParameters, EventSink, HostError, HostStatus, InputInspectionProgress,
    InspectedInput, LocalModelDescriptor, StartDraft, StartResult, WorkerManager,
};

struct HostState(Arc<WorkerManager>);
struct PowerState(Arc<PowerManager>);

const OUTPUT_PREVIEW_LIMIT: usize = 128 * 1024;

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct OutputPreview {
    path: String,
    content: String,
    truncated: bool,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct OutputPathStatus {
    path: String,
    exists: bool,
    valid: bool,
    reason: Option<String>,
}

#[tauri::command]
fn get_host_status(state: State<'_, HostState>) -> HostStatus {
    state.0.status()
}

#[tauri::command]
fn get_host_build() -> Value {
    serde_json::json!({
        "version": env!("CARGO_PKG_VERSION"),
        "revision": option_env!("WHISPER_SUBTITLE_BUILD_REVISION"),
        "builtAt": option_env!("WHISPER_SUBTITLE_BUILD_TIME"),
        "ipcVersion": protocol::SCHEMA_VERSION,
    })
}

#[tauri::command]
fn get_worker_logs(state: State<'_, HostState>) -> Vec<String> {
    state.0.logs()
}

#[tauri::command]
fn clear_worker_logs(state: State<'_, HostState>) {
    state.0.clear_logs();
}

#[tauri::command]
fn get_power_capabilities(state: State<'_, PowerState>) -> PowerCapabilities {
    state.0.capabilities()
}

#[tauri::command]
fn get_power_action_status(state: State<'_, PowerState>) -> PowerActionStatus {
    state.0.status()
}

#[tauri::command]
fn cancel_power_action(state: State<'_, PowerState>) -> PowerActionStatus {
    state.0.cancel()
}

#[tauri::command]
fn write_worker_log_export(path: String, content: String) -> Result<String, HostError> {
    let requested = PathBuf::from(path);
    let is_txt = requested
        .extension()
        .and_then(|value| value.to_str())
        .is_some_and(|value| value.eq_ignore_ascii_case("txt"));
    if !is_txt {
        return Err(HostError::new(
            "host.log_export_invalid",
            "Worker logs must be exported as a .txt file",
        ));
    }
    let file_name = requested.file_name().ok_or_else(|| {
        HostError::new("host.log_export_invalid", "Worker log filename is missing")
    })?;
    let parent = requested.parent().ok_or_else(|| {
        HostError::new("host.log_export_invalid", "Worker log directory is missing")
    })?;
    let canonical_parent = std::fs::canonicalize(parent).map_err(|error| {
        HostError::new(
            "host.log_export_invalid",
            format!("Worker log directory cannot be opened: {error}"),
        )
    })?;
    let destination = canonical_parent.join(file_name);
    std::fs::write(&destination, content.as_bytes()).map_err(|error| {
        HostError::new(
            "host.log_export_failed",
            format!("Worker log could not be written: {error}"),
        )
    })?;
    Ok(destination.to_string_lossy().into_owned())
}

#[cfg(windows)]
fn play_notification_sound(kind: String) -> Result<(), String> {
    use windows_sys::Win32::System::Diagnostics::Debug::MessageBeep;
    use windows_sys::Win32::UI::WindowsAndMessaging::{MB_ICONASTERISK, MB_ICONEXCLAMATION};

    let sound = if kind == "completed" {
        MB_ICONASTERISK
    } else {
        MB_ICONEXCLAMATION
    };
    let succeeded = unsafe { MessageBeep(sound) };
    if succeeded == 0 {
        return Err("Windows system notification sound could not be played".to_owned());
    }
    Ok(())
}

#[cfg(not(windows))]
fn play_notification_sound(_kind: String) -> Result<(), String> {
    Ok(())
}

#[tauri::command]
fn show_app_notification(
    app: tauri::AppHandle,
    status: String,
    title: String,
    detail: String,
) -> Result<(), String> {
    let _ = play_notification_sound(status.clone());
    #[cfg(windows)]
    {
        windows_notification::show_task_notification(&app, &status, &title, &detail)
    }
    #[cfg(not(windows))]
    {
        let _ = (status, title, detail);
        Ok(())
    }
}

#[cfg(windows)]
fn confirm_close_with_active_tasks(window: &tauri::Window) -> bool {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        IDYES, MB_DEFBUTTON2, MB_ICONWARNING, MB_SETFOREGROUND, MB_YESNO, MessageBoxW,
    };

    let message = std::ffi::OsStr::new(
        "转录任务仍在执行或排队。\r\n\r\n关闭软件将终止当前任务和全部等待任务；已生成的输出文件会保留。\r\n\r\n确定关闭 Whisper 吗？",
    )
    .encode_wide()
    .chain(std::iter::once(0))
    .collect::<Vec<_>>();
    let title = std::ffi::OsStr::new("Whisper · 确认关闭")
        .encode_wide()
        .chain(std::iter::once(0))
        .collect::<Vec<_>>();
    let owner = window
        .hwnd()
        .map(|handle| handle.0 as _)
        .unwrap_or(std::ptr::null_mut());
    unsafe {
        MessageBoxW(
            owner,
            message.as_ptr(),
            title.as_ptr(),
            MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND,
        ) == IDYES
    }
}

#[cfg(not(windows))]
fn confirm_close_with_active_tasks(_window: &tauri::Window) -> bool {
    true
}

#[tauri::command]
async fn inspect_inputs(
    state: State<'_, HostState>,
    webview: tauri::Webview,
    paths: Vec<String>,
    origin: String,
    import_id: Option<String>,
    on_progress: Option<tauri::ipc::JavaScriptChannelId>,
) -> Result<Vec<InspectedInput>, HostError> {
    let manager = Arc::clone(&state.0);
    let on_progress = on_progress.map(|id| id.channel_on::<_, InputInspectionProgress>(webview));
    tauri::async_runtime::spawn_blocking(move || {
        manager.inspect_import(paths, origin, import_id, move |progress| {
            if let Some(channel) = &on_progress {
                let _ = channel.send(progress);
            }
        })
    })
    .await
    .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

#[tauri::command]
fn cancel_input_inspection(state: State<'_, HostState>, import_id: String) -> bool {
    state.0.cancel_import(&import_id)
}

#[tauri::command]
async fn inspect_output_paths(paths: Vec<String>) -> Result<Vec<OutputPathStatus>, HostError> {
    tauri::async_runtime::spawn_blocking(move || audit_output_paths(paths))
        .await
        .map_err(|e| HostError::new("host.output_audit_failed", e.to_string()))
}

fn audit_output_paths(paths: Vec<String>) -> Vec<OutputPathStatus> {
    paths
        .into_iter()
        .map(|path| {
            let target = PathBuf::from(&path);
            let audit = output_audit::validate(&target);
            OutputPathStatus {
                exists: target.is_file(),
                valid: audit.is_ok(),
                reason: audit.err(),
                path,
            }
        })
        .collect()
}

#[tauri::command]
fn reveal_output(path: String) -> Result<(), HostError> {
    let canonical = std::fs::canonicalize(&path).map_err(|error| {
        HostError::new(
            "host.output_not_found",
            format!("output path cannot be opened: {error}"),
        )
    })?;
    if !canonical.is_file() && !canonical.is_dir() {
        return Err(HostError::new(
            "host.output_not_found",
            "output path is not a file or directory",
        ));
    }

    let mut command = Command::new("explorer.exe");
    if canonical.is_file() {
        command.arg("/select,");
    }
    command.arg(canonical);
    #[cfg(windows)]
    command.creation_flags(0x0800_0000);
    command
        .spawn()
        .map(|_| ())
        .map_err(|error| HostError::new("host.output_open_failed", error.to_string()))
}

fn existing_output_directory(path: &str) -> Result<PathBuf, HostError> {
    let canonical = std::fs::canonicalize(path).map_err(|error| {
        HostError::new(
            "host.output_not_found",
            format!("output path cannot be opened: {error}"),
        )
    })?;
    if canonical.is_dir() {
        return Ok(canonical);
    }
    if canonical.is_file() {
        return canonical.parent().map(PathBuf::from).ok_or_else(|| {
            HostError::new(
                "host.output_open_failed",
                "output file does not have a parent directory",
            )
        });
    }
    Err(HostError::new(
        "host.output_not_found",
        "output path is not a file or directory",
    ))
}

#[tauri::command]
fn open_output_directory(path: String) -> Result<(), HostError> {
    let directory = existing_output_directory(&path)?;
    let mut command = Command::new("explorer.exe");
    command.arg(directory);
    #[cfg(windows)]
    command.creation_flags(0x0800_0000);
    command
        .spawn()
        .map(|_| ())
        .map_err(|error| HostError::new("host.output_open_failed", error.to_string()))
}

#[tauri::command]
fn read_output_preview(path: String) -> Result<OutputPreview, HostError> {
    let canonical = std::fs::canonicalize(&path).map_err(|error| {
        HostError::new(
            "host.output_not_found",
            format!("output path cannot be previewed: {error}"),
        )
    })?;
    if !canonical.is_file() {
        return Err(HostError::new(
            "host.output_not_found",
            "output preview requires an existing file",
        ));
    }
    let supported = canonical
        .extension()
        .and_then(|value| value.to_str())
        .is_some_and(|value| matches!(value.to_ascii_lowercase().as_str(), "txt" | "md" | "srt"));
    if !supported {
        return Err(HostError::new(
            "host.output_preview_unsupported",
            "only TXT, Markdown and SRT outputs can be previewed",
        ));
    }
    let bytes = std::fs::read(&canonical)
        .map_err(|error| HostError::new("host.output_read_failed", error.to_string()))?;
    let truncated = bytes.len() > OUTPUT_PREVIEW_LIMIT;
    let visible = &bytes[..bytes.len().min(OUTPUT_PREVIEW_LIMIT)];
    Ok(OutputPreview {
        path: canonical.to_string_lossy().into_owned(),
        content: String::from_utf8_lossy(visible).into_owned(),
        truncated,
    })
}

#[tauri::command]
async fn reflow_subtitle(
    state: State<'_, HostState>,
    source: String,
    subtitle: BridgeSubtitleParameters,
) -> Result<Value, HostError> {
    let manager = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || manager.reflow_subtitle(&source, &subtitle))
        .await
        .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

#[tauri::command]
async fn clear_subtitle_cache(state: State<'_, HostState>) -> Result<Value, HostError> {
    let manager = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || manager.clear_subtitle_cache())
        .await
        .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

#[tauri::command]
async fn restart_worker(state: State<'_, HostState>) -> Result<HostStatus, HostError> {
    let manager = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || manager.restart())
        .await
        .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

#[tauri::command]
async fn worker_environment(
    state: State<'_, HostState>,
    model_id: Option<String>,
) -> Result<Value, HostError> {
    let manager = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || match model_id {
        Some(id) => manager.environment_for_model(&id),
        None => manager.environment(),
    })
    .await
    .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

#[tauri::command]
async fn worker_health(state: State<'_, HostState>) -> Result<Value, HostError> {
    let manager = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || manager.health())
        .await
        .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

#[tauri::command]
async fn worker_metrics(state: State<'_, HostState>) -> Result<Value, HostError> {
    let manager = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || manager.metrics())
        .await
        .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

#[tauri::command]
fn list_local_models(state: State<'_, HostState>) -> Vec<LocalModelDescriptor> {
    state.0.local_models()
}

#[tauri::command]
fn open_model_directory(model_id: String, state: State<'_, HostState>) -> Result<(), HostError> {
    let directory = state
        .0
        .model_directory_target(&model_id)
        .ok_or_else(|| HostError::new("host.model_unknown", "model is not in the local catalog"))?;
    std::fs::create_dir_all(&directory)
        .map_err(|error| HostError::new("host.model_directory_failed", error.to_string()))?;
    let canonical = std::fs::canonicalize(directory)
        .map_err(|error| HostError::new("host.model_directory_failed", error.to_string()))?;
    let mut command = Command::new("explorer.exe");
    command.arg(canonical);
    #[cfg(windows)]
    command.creation_flags(0x0800_0000);
    command
        .spawn()
        .map(|_| ())
        .map_err(|error| HostError::new("host.model_directory_failed", error.to_string()))
}

#[tauri::command]
async fn start_transcription(
    state: State<'_, HostState>,
    power_state: State<'_, PowerState>,
    mut draft: StartDraft,
) -> Result<StartResult, HostError> {
    let finish_action = draft.finish_action.take();
    let manager = Arc::clone(&state.0);
    let result = tauri::async_runtime::spawn_blocking(move || manager.start_transcription(draft))
        .await
        .map_err(|error| HostError::new("host.task_failed", error.to_string()))??;
    if let Some(action) = finish_action {
        let _ = power_state.0.arm(&result.task_id, action);
    }
    Ok(result)
}

#[tauri::command]
async fn cancel_transcription(
    state: State<'_, HostState>,
    task_id: String,
) -> Result<(), HostError> {
    let manager = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || manager.cancel_transcription(&task_id))
        .await
        .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

#[tauri::command]
async fn cancel_start(
    state: State<'_, HostState>,
    start_request_id: String,
) -> Result<bool, HostError> {
    let manager = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || manager.cancel_start(&start_request_id))
        .await
        .map_err(|error| HostError::new("host.task_failed", error.to_string()))?
}

fn repository_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(3)
        .map(PathBuf::from)
        .expect("desktop crate must live at apps/desktop/src-tauri")
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let close_authorized = Arc::new(AtomicBool::new(false));
    let close_authorized_for_window = Arc::clone(&close_authorized);
    let app = tauri::Builder::default()
        .on_window_event(move |window, event| {
            if window.label() != "main"
                || close_authorized_for_window.load(Ordering::SeqCst)
                || !matches!(event, tauri::WindowEvent::CloseRequested { .. })
            {
                return;
            }
            let has_active_tasks = window
                .try_state::<HostState>()
                .is_some_and(|state| state.0.has_active_tasks());
            if !has_active_tasks {
                return;
            }
            if confirm_close_with_active_tasks(window) {
                close_authorized_for_window.store(true, Ordering::SeqCst);
            } else if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
            }
        })
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .invoke_handler(tauri::generate_handler![
            get_host_status,
            get_worker_logs,
            get_host_build,
            clear_worker_logs,
            get_power_capabilities,
            get_power_action_status,
            cancel_power_action,
            write_worker_log_export,
            show_app_notification,
            inspect_inputs,
            cancel_input_inspection,
            inspect_output_paths,
            reveal_output,
            open_output_directory,
            read_output_preview,
            reflow_subtitle,
            clear_subtitle_cache,
            restart_worker,
            worker_environment,
            worker_health,
            worker_metrics,
            list_local_models,
            open_model_directory,
            start_transcription,
            cancel_transcription,
            cancel_start,
        ])
        .setup(|app| {
            #[cfg(windows)]
            {
                let _ = windows_notification::ensure_app_identity();
            }
            let handle = app.handle().clone();
            let power_sink_handle = app.handle().clone();
            let power_sink: EventSink = Arc::new(move |channel, payload| {
                let _ = power_sink_handle.emit(channel, payload);
            });
            let power_notice_handle = app.handle().clone();
            let power_notice_sink = Arc::new(move |remaining_seconds| {
                let _ = show_app_notification(
                    power_notice_handle.clone(),
                    "power".to_owned(),
                    format!("系统将在 {remaining_seconds} 秒后关机"),
                    "点击通知返回 Whisper，可取消本次关机。".to_owned(),
                );
            });
            let power = PowerManager::new(power_sink, power_notice_sink);
            let power_observer = Arc::clone(&power);
            let sink: EventSink = Arc::new(move |channel, payload| {
                if channel == worker_host::WORKER_MESSAGE_EVENT {
                    power_observer.observe_worker_message(&payload);
                }
                let _ = handle.emit(channel, payload);
            });
            let manager = WorkerManager::new(repository_root(), Arc::clone(&sink));
            app.manage(HostState(Arc::clone(&manager)));
            app.manage(PowerState(power));
            tauri::async_runtime::spawn_blocking(move || {
                let _ = manager.start();
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Whisper desktop host");

    let shutdown_started = AtomicBool::new(false);
    let shutdown_complete = Arc::new(AtomicBool::new(false));
    app.run(move |handle, event| {
        if let tauri::RunEvent::ExitRequested { api, code, .. } = event {
            if shutdown_complete.load(Ordering::SeqCst) {
                return;
            }
            api.prevent_exit();
            if shutdown_started.swap(true, Ordering::SeqCst) {
                return;
            }
            if let Some(state) = handle.try_state::<PowerState>() {
                state.0.cancel();
            }
            let manager = handle
                .try_state::<HostState>()
                .map(|state| Arc::clone(&state.0));
            let exit_handle = handle.clone();
            let complete = Arc::clone(&shutdown_complete);
            // Keep the Tauri event loop responsive while the Worker releases
            // GPU resources, including when the driver delays process exit.
            tauri::async_runtime::spawn_blocking(move || {
                if let Some(manager) = manager {
                    manager.shutdown(Duration::from_secs(15));
                }
                complete.store(true, Ordering::SeqCst);
                exit_handle.exit(code.unwrap_or(0));
            });
        }
    });
}

#[cfg(test)]
mod tests {
    use std::time::{SystemTime, UNIX_EPOCH};

    use super::{
        audit_output_paths, existing_output_directory, read_output_preview, repository_root,
        write_worker_log_export,
    };

    #[cfg(windows)]
    #[test]
    #[ignore = "plays one audible Windows system sound"]
    fn plays_windows_notification_sound() {
        super::play_notification_sound("completed".to_owned()).expect("system sound");
    }

    #[test]
    fn previews_only_bounded_text_outputs() {
        let path = repository_root()
            .join("tests")
            .join("golden")
            .join("cn_real_output.txt");
        let preview = read_output_preview(path.to_string_lossy().into_owned()).expect("preview");
        assert!(!preview.content.is_empty());
        assert!(!preview.truncated);
    }

    #[test]
    fn rejects_non_text_output_preview() {
        let path = repository_root()
            .join("tests")
            .join("fixtures")
            .join("chinese_short.wav");
        let error = read_output_preview(path.to_string_lossy().into_owned()).unwrap_err();
        assert_eq!(error.code, "host.output_preview_unsupported");
    }

    #[test]
    fn audits_existing_and_missing_output_paths() {
        let existing = repository_root()
            .join("tests")
            .join("golden")
            .join("cn_real_output.txt");
        let missing = repository_root()
            .join("tests")
            .join("golden")
            .join("missing-output.txt");
        let results = audit_output_paths(vec![
            existing.to_string_lossy().into_owned(),
            missing.to_string_lossy().into_owned(),
        ]);
        assert!(results[0].exists);
        assert!(!results[1].exists);
    }

    #[test]
    fn resolves_an_output_file_to_its_existing_directory() {
        let output = repository_root()
            .join("tests")
            .join("golden")
            .join("cn_real_output.txt");
        let directory =
            existing_output_directory(&output.to_string_lossy()).expect("output directory");
        assert_eq!(
            directory,
            std::fs::canonicalize(output.parent().expect("parent")).expect("canonical parent")
        );
    }

    #[test]
    fn exports_worker_logs_as_utf8_txt() {
        let root = std::env::temp_dir().join(format!(
            "whisper-log-export-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .expect("system clock")
                .as_nanos()
        ));
        std::fs::create_dir_all(&root).expect("temporary export directory");
        let destination = root.join("worker-log.txt");
        let content = "[2026-07-22 02:00:00] [WORKER] ready\r\n";
        let written = write_worker_log_export(
            destination.to_string_lossy().into_owned(),
            content.to_owned(),
        )
        .expect("export worker log");
        assert_eq!(
            std::fs::read_to_string(written).expect("read export"),
            content
        );
        assert!(
            write_worker_log_export(
                root.join("worker-log.json").to_string_lossy().into_owned(),
                content.to_owned()
            )
            .is_err()
        );
        std::fs::remove_dir_all(root).expect("remove temporary export directory");
    }
}
