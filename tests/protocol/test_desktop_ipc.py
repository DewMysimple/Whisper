"""Contract tests for the versioned desktop IPC without starting a Worker."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from whisper_subtitle.domain.contracts import ProgressEvent
from whisper_subtitle.domain.presets import EDITABLE_PARAMETER_RULES
from whisper_subtitle.domain.parameters import LANGUAGE_CODES, RECOGNITION_PROFILES, SPECIAL_PARAMETERS
from whisper_subtitle.presentation.console import progress_event_payload
from whisper_subtitle.protocol import (
    PROTOCOL_SCHEMA_VERSION,
    CommandMessage,
    CommandMethod,
    ErrorCode,
    ErrorMessage,
    EventCode,
    EventMessage,
    MessageType,
    ProtocolValidationError,
    TaskStage,
    encode_protocol_message,
    parse_protocol_line,
    protocol_error_from_exception,
    validate_task_event_sequence,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = (
    PROJECT_ROOT
    / "contracts"
    / "desktop_ipc"
    / "v1"
    / "desktop_ipc.schema.json"
)


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def start_params(*, overrides=None, mode="compatibility") -> dict:
    output = {
        "mode": mode,
        "txt": {"enabled": True},
        "markdown": {"enabled": False},
        "preserve_source_txt": True,
        "conflict_policy": "overwrite",
    }
    if mode == "custom":
        output["root_directory"] = "D:/Transcripts"
    return {
        "inputs": [
            {
                "path": '"C:/Media Folder/中文文件.mp4"',
                "kind": "file",
                "origin": "paste",
            },
            {
                "path": "D:/Batch",
                "kind": "directory",
                "origin": "dialog",
            },
        ],
        "profile": {
            "base_preset_id": "cn2",
            "overrides": overrides or {},
        },
        "output": output,
    }


def test_media_inspect_accepts_nonempty_local_paths():
    message = CommandMessage(
        "req-media-inspect",
        CommandMethod.MEDIA_INSPECT,
        {"paths": ["C:/Media/one.mp4", "D:/Batch/two.wav"]},
    )

    assert message.params["paths"] == ("C:/Media/one.mp4", "D:/Batch/two.wav")


@pytest.mark.parametrize("mode", ["source", "folders", "custom", "compatibility"])
def test_output_locations_are_accepted_by_protocol_and_schema(mode):
    message = CommandMessage("req-output-location", CommandMethod.TRANSCRIPTION_START, start_params(mode=mode))
    assert message.params["output"]["mode"] == mode
    assert mode in load_schema()["$defs"]["OutputPolicy"]["properties"]["mode"]["enum"]


def test_media_inspect_rejects_empty_path_list():
    with pytest.raises(ProtocolValidationError):
        CommandMessage("req-media-inspect", CommandMethod.MEDIA_INSPECT, {"paths": []})


def test_execution_schema_and_domain_share_supported_values_and_bounds():
    from whisper_subtitle.domain.execution import (
        EXECUTION_COMPUTE_TYPES, EXECUTION_DEVICES, EXECUTION_INTEGER_LIMITS,
    )

    definition = load_schema()["$defs"]["ExecutionSettings"]
    assert definition["additionalProperties"] is False
    rules = definition["properties"]
    assert rules["device"]["enum"] == list(EXECUTION_DEVICES)
    assert rules["compute_type"]["enum"] == list(EXECUTION_COMPUTE_TYPES)
    for key, bounds in EXECUTION_INTEGER_LIMITS.items():
        assert (rules[key]["minimum"], rules[key]["maximum"]) == bounds


@pytest.mark.parametrize(
    "execution",
    [None, [], {"device": "metal"}, {"compute_type": "default"}, {"compute_type": "int8"},
     {"cpu_threads": -1}, {"cpu_threads": 257}, {"cpu_threads": True},
     {"cpu_threads": 1.5}, {"device_index": -1}, {"device_index": 32},
     {"device_index": False}, {"parallel_workers": 2}],
)
def test_start_rejects_invalid_execution_settings(execution):
    params = start_params()
    params["execution"] = execution
    with pytest.raises(ProtocolValidationError, match="execution"):
        CommandMessage("req-execution", CommandMethod.TRANSCRIPTION_START, params)


def test_execution_settings_are_partial_and_frozen():
    for settings in ({}, {"cpu_threads": 0}, {"device": "cuda", "compute_type": "bfloat16", "device_index": 1}):
        params = start_params()
        original = dict(settings)
        params["execution"] = settings
        command = CommandMessage("req-execution", CommandMethod.TRANSCRIPTION_START, params)
        settings["cpu_threads"] = 200
        assert dict(command.params["execution"]) == original


def queued(task_id="task-1") -> EventMessage:
    return EventMessage(
        EventCode.TASK_QUEUED,
        {
            "position": 0,
            "input_count": 2,
            "effective_parameters": {"language": "zh", "chunk_length": 30},
        },
        request_id="req-1",
        task_id=task_id,
        message="任务已加入队列",
    )


def progress(task_id="task-1", current=1, total=2) -> EventMessage:
    return EventMessage(
        EventCode.TASK_PROGRESS,
        {
            "stage": TaskStage.TRANSCRIPTION_RUNNING.value,
            "current": current,
            "total": total,
            "input_path": "C:/Media/input.wav",
            "media_index": current,
            "media_progress_percent": 42.5,
            "media_elapsed_seconds": 12.25,
            "task_elapsed_seconds": 14.0,
            "media_status": "running",
            "output_paths": ["C:/Media/Text/input.txt"],
        },
        task_id=task_id,
        message="正在转录",
    )


def completed(task_id="task-1") -> EventMessage:
    return EventMessage(
        EventCode.TASK_COMPLETED,
        {
            "success_count": 2,
            "failure_count": 0,
            "outputs": ["C:/Media/Text/a.txt", "C:/Media/Text/b.txt"],
        },
        task_id=task_id,
        message="任务完成",
    )


def test_schema_is_v1_and_python_codes_match_the_source_of_truth():
    schema = load_schema()
    definitions = schema["$defs"]

    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert definitions["SchemaVersion"]["const"] == PROTOCOL_SCHEMA_VERSION
    assert definitions["CommandMethod"]["enum"] == [
        item.value for item in CommandMethod
    ]
    assert definitions["EventCode"]["enum"] == [item.value for item in EventCode]
    assert definitions["TaskStage"]["enum"] == [item.value for item in TaskStage]
    assert definitions["ErrorCode"]["enum"] == [item.value for item in ErrorCode]
    assert set(schema["oneOf"][index]["$ref"] for index in range(3)) == {
        "#/$defs/CommandMessage",
        "#/$defs/EventMessage",
        "#/$defs/ErrorMessage",
    }


def test_schema_is_self_contained_and_has_no_unresolved_local_refs():
    schema = load_schema()
    references = []

    def visit(value):
        if isinstance(value, dict):
            if "$ref" in value:
                references.append(value["$ref"])
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(schema)
    assert references
    for reference in references:
        assert reference.startswith("#/$defs/")
        assert reference.removeprefix("#/$defs/") in schema["$defs"]

    output_policy = schema["$defs"]["OutputPolicy"]
    assert output_policy["allOf"][0]["anyOf"]
    assert output_policy["allOf"][1]["if"]["properties"]["mode"]["const"] == "custom"

    assert "HardwarePreference" not in schema["$defs"]
    assert "hardware" not in schema["$defs"]["TranscriptionStartParams"]["properties"]
    assert "hardware" not in schema["$defs"]["ModelLoadParams"]["properties"]
    assert (
        schema["$defs"]["TaskQueuedData"]["properties"]["hardware"]["$ref"]
        == "#/$defs/ResolvedHardware"
    )


def test_schema_parameter_boundaries_match_worker_domain_validation():
    properties = load_schema()["$defs"]["ParameterOverrides"]["properties"]

    assert set(properties) == set(EDITABLE_PARAMETER_RULES) | SPECIAL_PARAMETERS
    for name, (expected_type, minimum, maximum) in EDITABLE_PARAMETER_RULES.items():
        rule = properties[name]
        rule = rule.get("anyOf", [rule])[0]
        if expected_type is bool:
            assert rule["type"] == "boolean"
            continue
        assert rule["minimum"] == minimum
        assert rule["maximum"] == maximum
    assert "task" not in properties
    assert properties["language"]["anyOf"][0]["enum"] == list(LANGUAGE_CODES)
    assert properties["initial_prompt"]["anyOf"][0]["maxLength"] == 4000
    assert properties["hotwords"]["anyOf"][0]["maxLength"] == 4000
    assert properties["recognition_profile"] == {
        "type": "string", "enum": list(RECOGNITION_PROFILES),
    }


@pytest.mark.parametrize("profile", ["standard", "smart", "precision"])
def test_v1_recognition_profile_is_an_optional_frozen_override_only(profile):
    definitions = load_schema()["$defs"]
    assert "recognition_profile" not in definitions["ParameterOverrides"].get("required", [])
    assert "recognition_profile" not in definitions["TranscriptionStartParams"]["properties"]
    assert "recognition_profile" not in definitions["TranscriptionProfile"]["properties"]
    params = start_params(overrides={"recognition_profile": profile})
    params["recognition_strategy"] = "stable_primary"
    message = CommandMessage("req-profile", CommandMethod.TRANSCRIPTION_START, params)
    params["profile"]["overrides"].clear()
    parsed = parse_protocol_line(encode_protocol_message(message))
    assert parsed.params["profile"]["overrides"] == {"recognition_profile": profile}
    assert parsed.params["recognition_strategy"] == "stable_primary"
    for location in (params, params["profile"]):
        location["recognition_profile"] = profile
        with pytest.raises(ProtocolValidationError):
            CommandMessage("req-invalid", CommandMethod.TRANSCRIPTION_START, params)
        del location["recognition_profile"]
    params["recognition_strategy"] = profile
    with pytest.raises(ProtocolValidationError, match="recognition_strategy"):
        CommandMessage("req-invalid", CommandMethod.TRANSCRIPTION_START, params)


@pytest.mark.parametrize("invalid", [None, False, 1, [], {}, "", " smart ", "Smart", "stable_primary"])
def test_v1_rejects_invalid_recognition_profile_overrides(invalid):
    params = start_params(overrides={"recognition_profile": invalid})
    with pytest.raises(ProtocolValidationError, match="recognition_profile"):
        CommandMessage("req-invalid", CommandMethod.TRANSCRIPTION_START, params)


def test_schema_execution_boundaries_match_worker_domain_validation():
    from whisper_subtitle.domain.execution import (
        EXECUTION_DEVICES,
        EXECUTION_COMPUTE_TYPES,
        EXECUTION_INTEGER_LIMITS,
    )

    properties = load_schema()["$defs"]["ExecutionSettings"]["properties"]
    assert set(properties) == {"device", "compute_type", *EXECUTION_INTEGER_LIMITS}
    assert properties["device"]["enum"] == list(EXECUTION_DEVICES)
    assert properties["compute_type"]["enum"] == list(EXECUTION_COMPUTE_TYPES)
    for name, (minimum, maximum) in EXECUTION_INTEGER_LIMITS.items():
        assert properties[name] == {"type": "integer", "minimum": minimum, "maximum": maximum}


def test_transcription_start_round_trips_structured_paths_and_custom_overrides():
    message = CommandMessage(
        "req-001",
        CommandMethod.TRANSCRIPTION_START,
        start_params(
            overrides={
                "chunk_length": 8,
                "vad_threshold": 0.2,
                "word_timestamps": False,
            },
            mode="custom",
        ),
    )

    line = encode_protocol_message(message)
    parsed = parse_protocol_line(line)

    assert isinstance(parsed, CommandMessage)
    assert parsed.to_payload() == message.to_payload()
    assert parsed.params["inputs"][0]["path"] == '"C:/Media Folder/中文文件.mp4"'
    assert parsed.params["profile"]["base_preset_id"] == "cn2"
    assert parsed.params["output"]["markdown"]["enabled"] is False
    with pytest.raises(TypeError):
        parsed.params["profile"]["overrides"]["chunk_length"] = 10


def test_transcription_start_accepts_english_guidance_overrides():
    overrides = {"language": "en", "initial_prompt": "Qwen\nWebView2", "hotwords": "Whisper"}
    params = start_params(overrides=overrides)
    params["profile"]["base_preset_id"] = "en_v2"
    params["model_id"] = "qwen3-asr-1.7b"
    parsed = CommandMessage("req-guidance", CommandMethod.TRANSCRIPTION_START, params)
    assert dict(parsed.params["profile"]["overrides"]) == overrides


@pytest.mark.parametrize("preset", ["cn", "cn2", "en_v1", "en_v2"])
def test_transcription_start_rejects_translation_for_all_presets(preset):
    params = start_params(overrides={"task": "translate"})
    params["profile"]["base_preset_id"] = preset
    with pytest.raises(ProtocolValidationError):
        CommandMessage("req-invalid-translation", CommandMethod.TRANSCRIPTION_START, params)


def test_transcription_model_id_is_optional_and_restricted_to_local_catalog():
    legacy = CommandMessage(
        "req-legacy-model", CommandMethod.TRANSCRIPTION_START, start_params()
    )
    assert "model_id" not in legacy.params

    params = start_params()
    params["model_id"] = "qwen3-asr-0.6b"
    selected = CommandMessage(
        "req-light-model", CommandMethod.TRANSCRIPTION_START, params
    )
    assert selected.params["model_id"] == "qwen3-asr-0.6b"

    params["model_id"] = "unknown-model"
    with pytest.raises(ProtocolValidationError):
        CommandMessage("req-invalid-model", CommandMethod.TRANSCRIPTION_START, params)


def test_v1_model_commands_remain_compatible_without_hardware_preferences():
    model_load = CommandMessage(
        "req-model-load",
        CommandMethod.MODEL_LOAD,
        {"model_id": "qwen3-asr-1.7b"},
    )
    assert model_load.params["model_id"] == "qwen3-asr-1.7b"
    assert CommandMessage("req-model-unload", CommandMethod.MODEL_UNLOAD, {}).params == {}

    with pytest.raises(ProtocolValidationError):
        CommandMessage(
            "req-model-hardware",
            CommandMethod.MODEL_LOAD,
            {"model_id": "qwen3-asr-1.7b", "hardware": {"mode": "auto"}},
        )


def test_task_queued_may_echo_the_frozen_model_id():
    event = EventMessage(
        EventCode.TASK_QUEUED,
        {
            "position": 0,
            "input_count": 1,
            "model_id": "qwen3-asr-0.6b",
            "effective_parameters": {"language": "en"},
        },
        request_id="req-model-event",
        task_id="task-model-event",
    )
    assert event.data["model_id"] == "qwen3-asr-0.6b"


@pytest.mark.parametrize("model_id", ["tiny", "base", "small", "medium", "large-v3",
                                      "large-v3-turbo", "qwen3-forced-aligner-0.6b"])
def test_retired_models_and_aligner_cannot_be_requested(model_id):
    for method in (CommandMethod.SYSTEM_ENVIRONMENT, CommandMethod.MODEL_LOAD,
                   CommandMethod.TRANSCRIPTION_START):
        params = start_params() if method is CommandMethod.TRANSCRIPTION_START else {}
        params["model_id"] = model_id
        with pytest.raises(ProtocolValidationError, match="model_id"):
            CommandMessage("req-unsupported", method, params)


def test_only_stable_recognition_can_be_requested_and_queued():
    params = start_params()
    params["recognition_strategy"] = "stable_primary"
    command = CommandMessage("req-stable", CommandMethod.TRANSCRIPTION_START, params)
    assert command.params["recognition_strategy"] == "stable_primary"
    data = {"position": 0, "input_count": 1, "recognition_strategy": "stable_primary",
            "effective_parameters": {"language": "zh"}}
    queued = EventMessage(EventCode.TASK_QUEUED, data, request_id="req-stable", task_id="task")
    assert queued.data["recognition_strategy"] == "stable_primary"

    for strategy in ("mixed_zh_en", "zh_detail_review"):
        params["recognition_strategy"] = data["recognition_strategy"] = strategy
        with pytest.raises(ProtocolValidationError, match="recognition_strategy"):
            CommandMessage("req-unsupported", CommandMethod.TRANSCRIPTION_START, params)
        with pytest.raises(ProtocolValidationError, match="recognition_strategy"):
            EventMessage(EventCode.TASK_QUEUED, data, request_id="req-stable", task_id="task")


def test_worker_resolves_task_hardware_without_accepting_a_preference():
    command = CommandMessage(
        "req-auto-hardware", CommandMethod.TRANSCRIPTION_START, start_params()
    )
    assert "hardware" not in command.params

    params = start_params()
    params["hardware"] = {"mode": "cpu"}
    with pytest.raises(ProtocolValidationError):
        CommandMessage("req-retired-hardware", CommandMethod.TRANSCRIPTION_START, params)

    event = EventMessage(
        EventCode.TASK_QUEUED,
        {
            "position": 0,
            "input_count": 1,
            "model_id": "qwen3-asr-1.7b",
            "hardware": {
                "device": "cuda",
                "device_index": 1,
                "compute_type": "bfloat16",
                "cpu_threads": 0,
            },
            "effective_parameters": {"language": "en"},
        },
        request_id="req-auto-hardware",
        task_id="task-hardware",
    )
    assert event.data["hardware"]["device_index"] == 1


def test_srt_output_accepts_complete_user_controlled_subtitle_parameters():
    params = start_params()
    params["output"].update(
        {
            "txt": {"enabled": False},
            "srt": {"enabled": True},
            "preserve_source_txt": False,
            "subtitle": {
                "max_characters_per_line": 18,
                "max_lines_per_cue": 2,
                "min_cue_duration_ms": 800,
                "max_cue_duration_ms": 7000,
                "max_characters_per_second": 20,
                "cue_gap_ms": 80,
            },
        }
    )

    message = CommandMessage("req-srt", CommandMethod.TRANSCRIPTION_START, params)

    assert message.params["output"]["srt"]["enabled"] is True
    assert message.params["output"]["subtitle"]["max_characters_per_line"] == 18


def test_markdown_source_copy_is_an_optional_boolean_v1_extension():
    params = start_params(mode="custom")
    params["output"]["markdown"] = {"enabled": True}
    params["output"]["preserve_source_markdown"] = True

    message = CommandMessage("req-md-copy", CommandMethod.TRANSCRIPTION_START, params)

    assert message.params["output"]["preserve_source_markdown"] is True
    params["output"]["preserve_source_markdown"] = "yes"
    with pytest.raises(ProtocolValidationError):
        CommandMessage("req-md-invalid", CommandMethod.TRANSCRIPTION_START, params)


@pytest.mark.parametrize(
    ("method", "params"),
    [
        (CommandMethod.SYSTEM_HEALTH, {}),
        (CommandMethod.SYSTEM_ENVIRONMENT, {}),
        (CommandMethod.TRANSCRIPTION_CANCEL, {"task_id": "task-1"}),
        (CommandMethod.WORKER_SHUTDOWN, {}),
    ],
)
def test_each_non_start_command_has_a_stable_round_trip(method, params):
    message = CommandMessage("req-1", method, params)
    assert parse_protocol_line(encode_protocol_message(message)) == message


@pytest.mark.parametrize(
    "overrides",
    [
        {"unknown_option": 1},
        {"chunk_length": 0},
        {"chunk_length": True},
        {"vad_threshold": 1.1},
        {"word_timestamps": 1},
        {"min_silence_duration_ms": -1},
    ],
)
def test_start_rejects_unsupported_or_out_of_range_overrides(overrides):
    with pytest.raises(ProtocolValidationError) as captured:
        CommandMessage(
            "req-1",
            CommandMethod.TRANSCRIPTION_START,
            start_params(overrides=overrides),
        )

    assert captured.value.code is ErrorCode.REQUEST_INVALID


def test_custom_output_requires_a_resolvable_directory_for_enabled_targets():
    params = start_params(mode="custom")
    params["output"].pop("root_directory")

    with pytest.raises(ProtocolValidationError) as captured:
        CommandMessage("req-1", CommandMethod.TRANSCRIPTION_START, params)

    assert captured.value.code is ErrorCode.REQUEST_INVALID
    assert "directory" in str(captured.value)


@pytest.mark.parametrize(
    ("line", "expected_code"),
    [
        ("not-json", ErrorCode.PROTOCOL_INVALID_JSON),
        ("[]", ErrorCode.PROTOCOL_INVALID_MESSAGE),
        (
            '{"schema_version":2,"type":"command","request_id":"req-1",'
            '"method":"system.health","params":{}}',
            ErrorCode.PROTOCOL_UNSUPPORTED_VERSION,
        ),
        (
            '{"schema_version":1,"type":"command","request_id":"req-1",'
            '"method":"unknown","params":{}}',
            ErrorCode.PROTOCOL_UNKNOWN_METHOD,
        ),
        (
            '{"schema_version":1,"type":"command","request_id":"req-1",'
            '"method":"system.health","params":{},"extra":true}',
            ErrorCode.PROTOCOL_INVALID_MESSAGE,
        ),
    ],
)
def test_parser_maps_bad_lines_to_stable_error_codes(line, expected_code):
    with pytest.raises(ProtocolValidationError) as captured:
        parse_protocol_line(line)

    assert captured.value.code is expected_code


def test_validation_failure_converts_to_a_separate_machine_error_and_message():
    try:
        parse_protocol_line("not-json")
    except ProtocolValidationError as error:
        response = protocol_error_from_exception(error, request_id="req-1")
    else:
        raise AssertionError("invalid JSON should fail")

    assert isinstance(response, ErrorMessage)
    assert response.code is ErrorCode.PROTOCOL_INVALID_JSON
    assert response.request_id == "req-1"
    assert response.message == "protocol line is not valid JSON"
    assert response.to_payload()["data"] == {}
    assert parse_protocol_line(encode_protocol_message(response)) == response


def test_worker_and_model_events_do_not_require_task_identity():
    ready = EventMessage(
        EventCode.WORKER_READY,
        {
            "pid": 1234,
            "capabilities": {
                "methods": [item.value for item in CommandMethod],
                "events": [item.value for item in EventCode],
            },
        },
        message="Worker ready",
    )
    loading = EventMessage(
        EventCode.MODEL_LOADING,
        {"model_id": "qwen3-asr-1.7b"},
    )
    model_ready = EventMessage(
        EventCode.MODEL_READY,
        {
            "model_id": "qwen3-asr-1.7b",
            "device": "cuda",
            "compute_type": "float16",
        },
    )

    assert ready.task_id is None
    assert loading.task_id is None
    assert model_ready.task_id is None
    for event in (ready, loading, model_ready):
        assert parse_protocol_line(encode_protocol_message(event)) == event


def test_command_completed_is_request_correlated_and_machine_readable():
    completed_command = EventMessage(
        EventCode.COMMAND_COMPLETED,
        {
            "method": CommandMethod.SYSTEM_HEALTH.value,
            "result": {"status": "ok", "model_loaded": False},
        },
        request_id="req-health",
    )

    assert parse_protocol_line(encode_protocol_message(completed_command)) == completed_command
    with pytest.raises(ProtocolValidationError, match="requires request_id"):
        EventMessage(
            EventCode.COMMAND_COMPLETED,
            {"method": "system.health", "result": {}},
        )


@pytest.mark.parametrize(
    "capabilities",
    [
        {"methods": ["unknown.method"], "events": []},
        {"methods": [], "events": ["unknown.event"]},
        {"methods": ["system.health", "system.health"], "events": []},
        {"methods": [], "events": ["worker.ready", "worker.ready"]},
    ],
)
def test_worker_ready_rejects_unknown_or_duplicate_capabilities(capabilities):
    with pytest.raises(ProtocolValidationError) as captured:
        EventMessage(
            EventCode.WORKER_READY,
            {"pid": 1234, "capabilities": capabilities},
        )

    assert captured.value.code is ErrorCode.PROTOCOL_INVALID_MESSAGE


@pytest.mark.parametrize(
    "terminal",
    [
        completed(),
        EventMessage(
            EventCode.TASK_FAILED,
            {"error_code": "transcription.failed", "details": {"input": "a.wav"}},
            task_id="task-1",
        ),
        EventMessage(
            EventCode.TASK_CANCELLED,
            {"reason": "user"},
            task_id="task-1",
        ),
    ],
)
def test_valid_task_event_sequences_end_in_exactly_one_terminal_event(terminal):
    validate_task_event_sequence([queued(), progress(), progress(current=2), terminal])


@pytest.mark.parametrize(
    "events",
    [
        [],
        [progress(), completed()],
        [queued(), progress()],
        [queued(), completed(), progress()],
        [queued(), completed("task-2")],
    ],
)
def test_invalid_task_event_sequences_are_rejected(events):
    with pytest.raises(ProtocolValidationError) as captured:
        validate_task_event_sequence(events)

    assert captured.value.code is ErrorCode.PROTOCOL_INVALID_MESSAGE


def test_task_events_require_task_id_and_queued_also_requires_request_id():
    with pytest.raises(ProtocolValidationError, match="requires task_id"):
        EventMessage(
            EventCode.TASK_PROGRESS,
            {"stage": "input.validating", "current": 0, "total": 1},
        )
    with pytest.raises(ProtocolValidationError, match="requires request_id"):
        EventMessage(
            EventCode.TASK_QUEUED,
            {"position": 0, "input_count": 1, "effective_parameters": {}},
            task_id="task-1",
        )


def test_task_progress_accepts_optional_output_paths_and_rejects_invalid_values():
    event = progress()
    assert event.data["output_paths"] == ("C:/Media/Text/input.txt",)

    with pytest.raises(
        ProtocolValidationError, match="output_paths must be an array"
    ):
        EventMessage(
            EventCode.TASK_PROGRESS,
            {
                "stage": TaskStage.OUTPUT_WRITING.value,
                "current": 1,
                "total": 1,
                "output_paths": "C:/Media/Text/input.txt",
            },
            task_id="task-1",
        )


def test_task_progress_accepts_structured_quality_diagnostics():
    diagnostics = {
        "detected_language": "zh",
        "language_probability": 0.92,
        "segment_count": 2,
        "fallback_segment_count": 1,
        "max_temperature": 0.4,
        "low_confidence_count": 1,
        "recognition_strategy": "stable_primary",
        "hotword_audit": {
            "term_count": 2,
            "matched_count": 1,
            "missing_count": 1,
            "matched_terms": ["Walter Lippmann"],
            "missing_terms": ["simulacra-self"],
            "omitted_term_count": 0,
        },
        "segments": [
            {
                "index": 1,
                "start": 3.0,
                "end": 5.0,
                "text": "需要复核",
                "temperature": 0.4,
                "avg_logprob": -1.2,
                "compression_ratio": 2.5,
                "no_speech_prob": 0.1,
                "reasons": ["fallback_temperature", "low_log_probability"],
            }
        ],
    }
    event = EventMessage(
        EventCode.TASK_PROGRESS,
        {
            "stage": TaskStage.TRANSCRIPTION_RUNNING.value,
            "current": 1,
            "total": 1,
            "quality_diagnostics": diagnostics,
        },
        task_id="task-1",
    )

    assert event.to_payload()["data"]["quality_diagnostics"] == diagnostics

    invalid = {**diagnostics, "low_confidence_count": 2}
    with pytest.raises(ProtocolValidationError, match="must match segments"):
        EventMessage(
            EventCode.TASK_PROGRESS,
            {
                "stage": TaskStage.TRANSCRIPTION_RUNNING.value,
                "current": 1,
                "total": 1,
                "quality_diagnostics": invalid,
            },
            task_id="task-1",
        )


def test_qwen_language_term_carrier_round_trips_through_strict_v1():
    fixture = PROJECT_ROOT / "tests" / "fixtures" / "qwen_quality_progress.json"
    payload = json.loads(fixture.read_text(encoding="utf-8"))
    parsed = parse_protocol_line(json.dumps(payload, ensure_ascii=False))
    assert json.loads(encode_protocol_message(parsed)) == payload
    assert payload["data"]["quality_diagnostics"]["language_probability"] is None
    assert payload["data"]["quality_diagnostics"]["hotword_audit"]["matched_terms"] == ["拟态"]

    for invalid_metrics in (
        {"max_temperature": None}, {"supported": False}, {"language_regions": []},
        {"detail_candidates": []}, {"secondary_pass_count": 1},
    ):
        invalid = json.loads(json.dumps(payload))
        invalid["data"]["quality_diagnostics"].update(invalid_metrics)
        with pytest.raises(ProtocolValidationError):
            parse_protocol_line(json.dumps(invalid))


def test_human_message_is_optional_and_machine_data_drives_state():
    event = completed()
    without_message = EventMessage(
        event.event,
        event.to_payload()["data"],
        task_id=event.task_id,
    )

    assert without_message.message is None
    assert without_message.event is EventCode.TASK_COMPLETED
    assert without_message.data["success_count"] == 2


def test_legacy_cli_jsonl_shape_remains_unchanged_and_is_not_desktop_ipc():
    payload = progress_event_payload(
        ProgressEvent(
            "file_started",
            "开始处理",
            current=1,
            total=2,
            preset_id="cn",
            input_path="input.wav",
        )
    )

    assert payload == {
        "type": "progress",
        "stage": "file_started",
        "message": "开始处理",
        "current": 1,
        "total": 2,
        "preset_id": "cn",
        "input_path": str(Path("input.wav")),
    }
    with pytest.raises(ProtocolValidationError) as captured:
        parse_protocol_line(json.dumps(payload, ensure_ascii=False))
    assert captured.value.code is ErrorCode.PROTOCOL_INVALID_MESSAGE


def test_message_type_values_are_explicit_and_stable():
    assert [item.value for item in MessageType] == ["command", "event", "error"]
