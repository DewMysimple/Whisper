from types import SimpleNamespace

from whisper_subtitle.domain.quality import build_recognition_quality_diagnostics
from whisper_subtitle.domain.models import DECODING_DIAGNOSTIC_MODEL_IDS, MODELS_BY_ID


def test_quality_diagnostics_tolerates_legacy_segment_stubs():
    diagnostics = build_recognition_quality_diagnostics(
        [SimpleNamespace(start=0.0, end=1.0, text="hello")],
        SimpleNamespace(language="en", language_probability=0.99),
    )

    assert diagnostics["segment_count"] == 1
    assert diagnostics["low_confidence_count"] == 0
    assert diagnostics["segments"] == []


def test_qwen_v1_carrier_preserves_language_without_evaluating_whisper_metrics():
    for model_id in ("qwen3-asr-0.6b", "qwen3-asr-1.7b"):
        assert model_id not in DECODING_DIAGNOSTIC_MODEL_IDS
        assert not MODELS_BY_ID[model_id].decoding_diagnostics
        diagnostics = build_recognition_quality_diagnostics(
            [SimpleNamespace(start=0, end=1, text="hello", temperature=0.4,
                             avg_logprob=-2, compression_ratio=3, no_speech_prob=0.9)],
            SimpleNamespace(language="en", language_probability=None),
        )
        assert diagnostics["detected_language"] == "en"
        assert diagnostics["language_probability"] is None
        assert diagnostics["segment_count"] == 1
        assert diagnostics["segments"] == []
