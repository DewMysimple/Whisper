//! Reflow only an existing local SRT. The Worker chooses a new sibling path.

use std::fs;
use std::path::{Component, Path, PathBuf};
use std::time::Duration;

use serde_json::{Value, json};

use super::validation::validate_subtitle;
use super::{BridgeSubtitleParameters, HostError, WorkerManager};
use crate::{output_audit, protocol::event_code};

// A long transcript can take tens of seconds to reflow and publish.
const SUBTITLE_TIMEOUT: Duration = Duration::from_secs(120);

pub(super) fn protocol_parameters(subtitle: &BridgeSubtitleParameters) -> Value {
    json!({
        "max_characters_per_line": subtitle.max_characters_per_line,
        "max_lines_per_cue": subtitle.max_lines_per_cue,
        "min_cue_duration_ms": subtitle.min_cue_duration_ms,
        "max_cue_duration_ms": subtitle.max_cue_duration_ms,
        "max_characters_per_second": subtitle.max_characters_per_second,
        "cue_gap_ms": subtitle.cue_gap_ms,
    })
}

#[cfg(windows)]
fn local_drive(path: &Path) -> bool {
    use std::path::Prefix;
    use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;
    use windows_sys::Win32::System::WindowsProgramming::DRIVE_REMOTE;

    let Some(Component::Prefix(prefix)) = path.components().next() else {
        return false;
    };
    let Prefix::Disk(letter) = prefix.kind() else {
        return false;
    };
    let root = [
        letter as u16,
        b':' as u16,
        std::path::MAIN_SEPARATOR as u16,
        0,
    ];
    // SAFETY: root is a NUL-terminated UTF-16 drive root, valid for this call.
    unsafe { GetDriveTypeW(root.as_ptr()) != DRIVE_REMOTE }
}

#[cfg(windows)]
fn single_link(path: &Path) -> bool {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, GetFileInformationByHandle,
    };
    let Ok(file) = fs::File::open(path) else {
        return false;
    };
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: file owns the live handle and info is writable for this call.
    unsafe {
        GetFileInformationByHandle(file.as_raw_handle(), &mut info) != 0 && info.nNumberOfLinks == 1
    }
}

fn regular_srt(path: &Path) -> Result<PathBuf, HostError> {
    let invalid = || HostError::new("request.invalid", "请选择本机已有的常规 SRT 字幕文件");
    if !path.is_absolute()
        || !path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("srt"))
        || path.components().any(|part| match part {
            Component::ParentDir => true,
            Component::Normal(name) => {
                let name = name.to_string_lossy();
                name.contains(':') || name.ends_with([' ', '.'])
            }
            _ => false,
        })
    {
        return Err(invalid());
    }
    #[cfg(windows)]
    if !local_drive(path) {
        return Err(invalid());
    }
    for part in path.ancestors() {
        let metadata = fs::symlink_metadata(part).map_err(|_| invalid())?;
        if metadata.is_symlink() || (part == path && (!metadata.is_file() || metadata.len() == 0)) {
            return Err(invalid());
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;
            if metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
                return Err(invalid());
            }
        }
    }
    #[cfg(windows)]
    if !single_link(path) {
        return Err(invalid());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if fs::metadata(path).map_err(|_| invalid())?.nlink() != 1 {
            return Err(invalid());
        }
    }
    output_audit::validate(path).map_err(|message| HostError::new("request.invalid", message))?;
    fs::canonicalize(path).map_err(|_| invalid())
}

fn completed(method: &str, mut response: Value) -> Result<Value, HostError> {
    if event_code(&response) != Some("command.completed") || response["data"]["method"] != method {
        return Err(HostError::new(
            "host.protocol_mismatch",
            "字幕命令回执不匹配",
        ));
    }
    Ok(response["data"]["result"].take())
}

fn reflow_result(source: &Path, response: Value) -> Result<Value, HostError> {
    let result = completed("subtitle.reflow", response)?;
    let mismatch = || {
        HostError::new(
            "host.protocol_mismatch",
            "重排结果必须是原字幕旁的新 SRT 文件",
        )
    };
    let path = result["path"].as_str().ok_or_else(mismatch)?;
    let output = regular_srt(Path::new(path)).map_err(|_| mismatch())?;
    if output == source || output.parent() != source.parent() {
        return Err(mismatch());
    }
    Ok(result)
}

impl WorkerManager {
    pub fn reflow_subtitle(
        &self,
        source: &str,
        subtitle: &BridgeSubtitleParameters,
    ) -> Result<Value, HostError> {
        validate_subtitle(subtitle)?;
        let original = regular_srt(Path::new(source))?;
        // Keep the original drive path for Python's cache key. Windows
        // canonicalization introduces a verbatim prefix rejected by the Worker.
        let response = self.send_generated_command(
            "subtitle.reflow",
            json!({"source": source, "subtitle": protocol_parameters(subtitle)}),
            SUBTITLE_TIMEOUT,
        )?;
        reflow_result(&original, response)
    }

    pub fn clear_subtitle_cache(&self) -> Result<Value, HostError> {
        let method = "subtitle.cache_clear";
        completed(
            method,
            self.send_generated_command(method, json!({}), SUBTITLE_TIMEOUT)?,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::validate_worker_message;

    fn response(method: &str, result: Value) -> Value {
        json!({
            "schema_version": 1,
            "request_id": "subtitle-1",
            "type": "event",
            "event": "command.completed",
            "data": {"method": method, "result": result},
        })
    }

    #[test]
    fn strict_subtitle_completion_results_and_method_correlation() {
        let clear = "subtitle.cache_clear";
        let reflow = "subtitle.reflow";
        for result in [json!({"removed": 0}), json!({"removed": 42})] {
            let event = response(clear, result.clone());
            validate_worker_message(&event).unwrap();
            assert!(completed(reflow, event.clone()).is_err());
            assert_eq!(completed(clear, event).unwrap(), result);
        }
        validate_worker_message(&response(reflow, json!({"path":"C:/字幕/导出.SRT"}))).unwrap();
        for invalid in [
            response(clear, json!({"removed": -1})),
            response(clear, json!({"removed": 1.5})),
            response(clear, json!({"removed": true})),
            response(clear, json!({"removed": 0, "extra":0})),
            response(reflow, json!({})),
            response(reflow, json!({"path":""})),
            response(reflow, json!({"path":"wrong.txt"})),
            response(reflow, json!({"path":"test.srt", "source":"original.srt"})),
        ] {
            assert!(validate_worker_message(&invalid).is_err(), "{invalid}");
        }
    }

    #[test]
    fn subtitle_bridge_uses_all_six_existing_limits_and_wire_names() {
        let params = json!({
            "maxCharactersPerLine": 36, "maxLinesPerCue": 2,
            "minCueDurationMs": 800, "maxCueDurationMs": 6000,
            "maxCharactersPerSecond": 19.5, "cueGapMs": 80,
        });
        let mut options: BridgeSubtitleParameters = serde_json::from_value(params.clone()).unwrap();
        validate_subtitle(&options).unwrap();
        assert_eq!(
            protocol_parameters(&options),
            json!({
                "max_characters_per_line": 36, "max_lines_per_cue": 2,
                "min_cue_duration_ms": 800, "max_cue_duration_ms": 6000,
                "max_characters_per_second": 19.5, "cue_gap_ms": 80,
            })
        );
        for field in params.as_object().unwrap().keys() {
            let mut missing = params.clone();
            missing.as_object_mut().unwrap().remove(field);
            assert!(serde_json::from_value::<BridgeSubtitleParameters>(missing).is_err());
        }
        options.min_cue_duration_ms = 4000;
        options.max_cue_duration_ms = 2000;
        assert!(validate_subtitle(&options).is_err());
        options.max_cue_duration_ms = 5000;
        options.max_characters_per_second = f64::NAN;
        assert!(validate_subtitle(&options).is_err());
    }

    #[test]
    fn subtitle_reflow_only_accepts_a_new_local_regular_sibling() {
        let root = std::env::temp_dir().join(format!("whisper-reflow-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let source = root.join("原字幕.SRT");
        let sibling = root.join("原字幕.reflow.srt");
        let folder = root.join("directory.srt");
        let outside = folder.join("unrelated.srt");
        let wrong = root.join("wrong.txt");
        let broken = root.join("broken.srt");
        fs::create_dir(&folder).unwrap();
        for file in [&source, &sibling, &outside, &wrong] {
            fs::write(file, "1\n00:00:00,000 --> 00:00:01,000\n正文\n").unwrap();
        }
        fs::write(&broken, "invalid").unwrap();
        let original = regular_srt(&source).unwrap();
        for file in [
            &folder,
            &wrong,
            &broken,
            &root.join("missing.srt"),
            &root.join("directory.srt/../原字幕.SRT"),
        ] {
            assert!(regular_srt(file).is_err());
        }
        let reply = |path: &Path| response("subtitle.reflow", json!({"path": path}));
        assert!(reflow_result(&original, reply(&source)).is_err());
        assert!(reflow_result(&original, reply(&outside)).is_err());
        assert_eq!(
            reflow_result(&original, reply(&sibling)).unwrap(),
            json!({"path": sibling})
        );
        let alias = root.join("link.srt");
        fs::hard_link(&sibling, &alias).unwrap();
        assert!(regular_srt(&alias).is_err());
        #[cfg(windows)]
        if std::os::windows::fs::symlink_file(&source, root.join("alias.srt")).is_ok() {
            assert!(regular_srt(&root.join("alias.srt")).is_err());
        }
        fs::remove_dir_all(root).unwrap();
    }
}
