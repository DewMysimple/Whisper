"""Composable post-processing pipelines selected by typed presets."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from .chinese import ensure_chinese_punctuation
from .english import ensure_proper_case, ensure_punctuation
from .multilingual import sanitize_and_simplify
from .repetition import (
    clean_inner_repetition,
    clean_phrase_repetition,
    repetition_mask,
)


TextTransform = Callable[[str], str]
TimeSpans = Sequence[tuple[float, float]]


@dataclass(frozen=True, slots=True)
class PostprocessStrategy:
    id: str
    label: str
    text_transforms: tuple[TextTransform, ...] = ()
    suppress_loops: bool = False

    def process_text(self, text: str) -> str:
        for transform in self.text_transforms:
            text = transform(text)
        return text

    def keep_lines(
        self, normalized: Sequence[str], spans: TimeSpans | None = None
    ) -> list[bool]:
        if self.suppress_loops:
            return repetition_mask(normalized, spans)
        return [True] * len(normalized)

    def process_lines(
        self, lines: Iterable[str], *, spans: TimeSpans | None = None
    ) -> list[str]:
        processed = [self.process_text(line) for line in lines]
        mask = self.keep_lines(processed, spans)
        return [line for line, keep in zip(processed, mask) if keep]


STRATEGIES = MappingProxyType(
    {
        "english_standard": PostprocessStrategy(
            id="english_standard",
            label="无",
            text_transforms=(
                sanitize_and_simplify,
                ensure_proper_case,
                ensure_punctuation,
            ),
        ),
        "english_anti_hallucination": PostprocessStrategy(
            id="english_anti_hallucination",
            label="clean_repetition()",
            text_transforms=(
                sanitize_and_simplify,
                clean_phrase_repetition,
                ensure_proper_case,
                ensure_punctuation,
            ),
            suppress_loops=True,
        ),
        "chinese_standard": PostprocessStrategy(
            id="chinese_standard",
            label="无",
            text_transforms=(sanitize_and_simplify, ensure_chinese_punctuation),
        ),
        "chinese_anti_hallucination": PostprocessStrategy(
            id="chinese_anti_hallucination",
            label="中文标点 + clean_inner_repetition + clean_repetition",
            text_transforms=(
                sanitize_and_simplify,
                clean_inner_repetition,
                clean_phrase_repetition,
                ensure_chinese_punctuation,
            ),
            suppress_loops=True,
        ),
    }
)

STRATEGY_LABELS = MappingProxyType(
    {strategy_id: strategy.label for strategy_id, strategy in STRATEGIES.items()}
)


def get_strategy(strategy_id: str) -> PostprocessStrategy:
    try:
        return STRATEGIES[strategy_id]
    except KeyError as exc:
        raise KeyError(f"未知后处理策略: {strategy_id}") from exc


def apply_strategy(
    strategy_id: str, lines: Iterable[str], *, spans: TimeSpans | None = None
) -> list[str]:
    return get_strategy(strategy_id).process_lines(lines, spans=spans)
