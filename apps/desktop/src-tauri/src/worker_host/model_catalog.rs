//! Generated model catalog shared by the Rust Host.
//! Edit `src/whisper_subtitle/domain/models.py` and run the generator.

pub(super) const DEFAULT_MODEL_ID: &str = "qwen3-asr-1.7b";

pub(crate) const SUPPORTED_MODEL_IDS: &[&str] = &["qwen3-asr-1.7b", "qwen3-asr-0.6b"];

pub(super) struct ModelAsset {
    pub id: &'static str,
    pub repositories: &'static [&'static str],
    pub required_files: &'static [&'static str],
    pub config_model_type: Option<&'static str>,
    pub config_architecture: Option<&'static str>,
    pub companion_id: Option<&'static str>,
}

pub(super) const MODEL_ASSETS: &[ModelAsset] = &[
    ModelAsset {
        id: "qwen3-asr-1.7b",
        repositories: &["models--Qwen--Qwen3-ASR-1.7B-hf"],
        required_files: &[
            "config.json",
            "processor_config.json",
            "tokenizer_config.json",
            "tokenizer.json",
            "chat_template.jinja",
        ],
        config_model_type: Some("qwen3_asr"),
        config_architecture: Some("Qwen3ASRForConditionalGeneration"),
        companion_id: Some("qwen3-forced-aligner-0.6b"),
    },
    ModelAsset {
        id: "qwen3-asr-0.6b",
        repositories: &["models--Qwen--Qwen3-ASR-0.6B-hf"],
        required_files: &[
            "config.json",
            "processor_config.json",
            "tokenizer_config.json",
            "tokenizer.json",
            "chat_template.jinja",
        ],
        config_model_type: Some("qwen3_asr"),
        config_architecture: Some("Qwen3ASRForConditionalGeneration"),
        companion_id: Some("qwen3-forced-aligner-0.6b"),
    },
    ModelAsset {
        id: "qwen3-forced-aligner-0.6b",
        repositories: &["models--Qwen--Qwen3-ForcedAligner-0.6B-hf"],
        required_files: &[
            "config.json",
            "processor_config.json",
            "tokenizer_config.json",
            "tokenizer.json",
            "chat_template.jinja",
        ],
        config_model_type: Some("qwen3_asr"),
        config_architecture: Some("Qwen3ASRForTokenClassification"),
        companion_id: None,
    },
];

pub(super) const MODEL_CATALOG: &[(&str, &str, &[&str])] = &[
    (
        "qwen3-asr-1.7b",
        "Qwen3-ASR 1.7B",
        &["models--Qwen--Qwen3-ASR-1.7B-hf"],
    ),
    (
        "qwen3-asr-0.6b",
        "Qwen3-ASR 0.6B",
        &["models--Qwen--Qwen3-ASR-0.6B-hf"],
    ),
];
