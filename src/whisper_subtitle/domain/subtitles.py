"""Pure SRT cue composition from timestamped transcription sentences."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from math import ceil, isfinite
import re

from .postprocess.multilingual import sanitize_and_simplify
from .postprocess.strategies import get_strategy
from .subtitle_layout import STRONG_END, TimedUnit as _TimedUnit, join_text, plan_cues, protect_phrases


@dataclass(frozen=True, slots=True)
class SubtitleOptions:
    """User-controlled subtitle layout constraints."""

    max_characters_per_line: int = 18
    max_lines_per_cue: int = 1
    min_cue_duration_ms: int = 800
    max_cue_duration_ms: int = 7000
    max_characters_per_second: float = 20.0
    cue_gap_ms: int = 80

    def __post_init__(self) -> None:
        rules = (
            ("max_characters_per_line", self.max_characters_per_line, 8, 84),
            ("max_lines_per_cue", self.max_lines_per_cue, 1, 3),
            ("min_cue_duration_ms", self.min_cue_duration_ms, 250, 5000),
            ("max_cue_duration_ms", self.max_cue_duration_ms, 1000, 15000),
            ("max_characters_per_second", self.max_characters_per_second, 5, 40),
            ("cue_gap_ms", self.cue_gap_ms, 0, 1000),
        )
        for name, value, minimum, maximum in rules:
            if type(value) not in {int, float} or not minimum <= value <= maximum:
                raise ValueError(f"invalid subtitle option {name}: {value!r}")
        if self.min_cue_duration_ms > self.max_cue_duration_ms:
            raise ValueError("min_cue_duration_ms cannot exceed max_cue_duration_ms")

    @classmethod
    def from_mapping(cls, value: Mapping[str, object] | None) -> "SubtitleOptions":
        if value is None:
            return cls()
        return cls(
            max_characters_per_line=int(value.get("max_characters_per_line", 18)),
            max_lines_per_cue=int(value.get("max_lines_per_cue", 1)),
            min_cue_duration_ms=int(value.get("min_cue_duration_ms", 800)),
            max_cue_duration_ms=int(value.get("max_cue_duration_ms", 7000)),
            max_characters_per_second=float(value.get("max_characters_per_second", 20)),
            cue_gap_ms=int(value.get("cue_gap_ms", 80)),
        )


@dataclass(frozen=True, slots=True)
class SubtitleCue:
    start: float
    end: float
    lines: tuple[str, ...]


_BREAK_AFTER = frozenset("。！？!?；;：:,，、")
_WHITESPACE = re.compile(r"\s+")
_ASCII_FRAGMENT = re.compile(r"[A-Za-z0-9'\u2019.,!?;:\-]+")
_UNSPACED_BOUNDARY = re.compile(
    r"[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff01-\uff65\U00020000-\U000323af]"
)


def _normalize_text(value: object) -> str:
    return _WHITESPACE.sub(" ", str(value)).strip()


def _word_value(word: object, name: str, default: object = None) -> object:
    if isinstance(word, Mapping):
        return word.get(name, default)
    return getattr(word, name, default)


def _is_ascii_fragment(text: str) -> bool:
    return bool(text) and _ASCII_FRAGMENT.fullmatch(text) is not None


def _extract_segment_units(segments: Iterable[object]) -> list[list[_TimedUnit]]:
    """Extract measured word boundaries and join English subword pieces."""
    segment_units: list[list[_TimedUnit]] = []
    for segment in segments:
        words = _word_value(segment, "words")
        if words is None:
            if _normalize_text(_word_value(segment, "text", "")):
                return []
            continue
        units: list[_TimedUnit] = []
        for word in words:
            raw = str(_word_value(word, "word", ""))
            # Normalize once at the measured word, never at a display break.
            # Case, punctuation and term spelling must survive every reflow.
            text = _normalize_text(sanitize_and_simplify(raw))
            start_value = _word_value(word, "start")
            end_value = _word_value(word, "end")
            if not text or start_value is None or end_value is None:
                continue
            start = max(0.0, float(start_value))
            end = max(start + 0.001, float(end_value))
            leading_space = bool(raw[:1].isspace())
            if (
                units
                and not leading_space
                and _is_ascii_fragment(units[-1].text)
                and _is_ascii_fragment(text)
            ):
                previous = units[-1]
                units[-1] = _TimedUnit(
                    previous.start,
                    max(previous.end, end),
                    previous.text + text,
                    previous.leading_space,
                )
                continue
            units.append(_TimedUnit(start, end, text, leading_space))
        if units:
            segment_units.append(units)
    return segment_units


def _split_oversized_unit(unit: _TimedUnit, limit: int) -> list[_TimedUnit]:
    if len(unit.text) <= limit:
        return [unit]
    # Only a token that cannot fit one line needs interpolated boundaries.
    # Prefer whole words and Han characters, then balance unavoidable slices.
    step = (unit.end - unit.start) / len(unit.text)
    result: list[_TimedUnit] = []
    for match in re.finditer(r"[\u3400-\u9fff][，。！？、；：]*|[^\s\u3400-\u9fff]+", unit.text):
        size = len(match[0])
        chunk = ceil(size / ceil(size / limit))
        for start in range(match.start(), match.end(), chunk):
            end = min(start + chunk, match.end())
            space = unit.leading_space if start == 0 else unit.text[start - 1].isspace()
            result.append(_TimedUnit(unit.start + step * start, unit.start + step * end,
                                     unit.text[start:end], space))
    return result


def _filter_word_loops(segments: list[list[_TimedUnit]], strategy_id: str) -> list[list[_TimedUnit]]:
    """Apply the repetition policy to timed phrases before choosing line breaks."""
    strategy = get_strategy(strategy_id)
    if not strategy.suppress_loops:
        return segments
    phrases = []
    for units in segments:
        first = 0
        for i, unit in enumerate(units, 1):
            if unit.text[-1] in STRONG_END or i == len(units):
                phrases.append(units[first:i])
                first = i
    mask = strategy.keep_lines(
        [join_text(phrase) for phrase in phrases],
        [(phrase[0].start, phrase[-1].end) for phrase in phrases],
    )
    return [phrase for phrase, keep in zip(phrases, mask, strict=True) if keep]


def build_word_timed_subtitle_cues(
    segments: Iterable[object],
    strategy_id: str,
    options: SubtitleOptions | Mapping[str, object] | None = None,
    *,
    protected_terms: tuple[str, ...] = (),
    media_duration: float | None = None,
) -> list[SubtitleCue]:
    """Build cues from actual word starts/ends instead of proportional sentence timing."""
    resolved = options if isinstance(options, SubtitleOptions) else SubtitleOptions.from_mapping(options)
    width = resolved.max_characters_per_line
    units = []
    for words in _filter_word_loops(_extract_segment_units(segments), strategy_id):
        # ASR strips whitespace at the start of each new recognition window.
        if units and not words[0].leading_space:
            edge = units[-1].text[-1] + words[0].text[0]
            if not _UNSPACED_BOUNDARY.search(edge) and edge[0] not in "-'’":
                first = words[0]
                words[0] = _TimedUnit(first.start, first.end, first.text, True)
        for unit in words:
            units.extend(_split_oversized_unit(unit, width))
    terms = tuple(sanitize_and_simplify(term) for term in protected_terms)
    units = protect_phrases(units, terms, resolved)
    cues = [SubtitleCue(*plan) for plan in plan_cues(units, resolved)]
    return _fit_word_cues(cues, resolved, media_duration)


def _fit_word_cues(
    cues: list[SubtitleCue], options: SubtitleOptions, media_duration: float | None = None,
) -> list[SubtitleCue]:
    """Use available silence first, then move a shared display edge at most 200 ms."""
    if not cues:
        return []
    if media_duration is not None and (not isfinite(media_duration) or media_duration < 0):
        raise ValueError("Invalid media duration")
    bound = int(media_duration * 1000 + 1e-9) if media_duration is not None else None
    if bound is not None and bound < len(cues):
        raise ValueError("Media is too short for non-overlapping millisecond subtitles")
    measured = [round(c.start * 1000) for c in cues]
    starts, ends, targets = [], [], []
    maximum = options.max_cue_duration_ms
    gap = options.cue_gap_ms
    for i, cue in enumerate(cues):
        # Every remaining cue needs at least one representable millisecond.
        start = max(starts[-1] + 1 if starts else 0, measured[i])
        if bound is not None:
            start = min(start, bound - (len(cues) - i))
        starts.append(start)
        end = max(start + 1, round(cue.end * 1000))
        ends.append(min(start + maximum, end, bound if bound is not None else end))
        reading = ceil(1000 * sum(map(len, cue.lines)) / options.max_characters_per_second)
        targets.append(min(maximum, max(options.min_cue_duration_ms, reading)))

    for i in range(len(cues) - 1):
        ends[i] = min(ends[i], starts[i + 1])
    if bound is not None:
        for i in range(len(cues)):
            after = starts[i + 1] if i + 1 < len(cues) else bound
            needed = max(0, targets[i] - (ends[i] - starts[i]))
            ends[i] += min(needed, 600, after - ends[i])
        for i in range(len(cues) - 1, -1, -1):
            before = ends[i - 1] if i else 0
            needed = max(0, targets[i] - (ends[i] - starts[i]))
            starts[i] -= min(needed, max(0, starts[i] - measured[i] + 200), starts[i] - before)
        # Dense speech sometimes leaves a short flash beside a long cue. Only
        # borrow the neighbor's surplus and leave its reading budget untouched.
        for i in range(len(cues) - 1):
            j = i + 1
            left = ends[i] - starts[i] - targets[i]
            right = ends[j] - starts[j] - targets[j]
            if left < 0 < right:
                shift = min(-left, right, max(0, measured[j] + 200 - starts[j]))
                starts[j] += shift
                ends[i] += shift
            elif right < 0 < left:
                shift = min(-right, left, max(0, starts[j] - measured[j] + 200))
                starts[j] -= shift
                ends[i] -= shift

    # Take optional separation from surplus on either side. A moving edge
    # may never force its own cue below the configured reading budget.
    for i in range(len(cues) - 1):
        j = i + 1
        needed = max(0, gap - (starts[j] - ends[i]))
        left = min(needed, max(0, ends[i] - starts[i] - targets[i]),
                   max(0, ends[i] - round(cues[i].end * 1000) + 200))
        ends[i] -= left
        if bound is not None and needed > left:
            right = min(needed - left, max(0, ends[j] - starts[j] - targets[j]),
                        max(0, measured[j] + 200 - starts[j]))
            starts[j] += right
    return [SubtitleCue(start / 1000, end / 1000, cue.lines)
            for cue, start, end in zip(cues, starts, ends, strict=True)]


def _postprocess_timed_sentences(
    sentences: Iterable[Mapping[str, float | str]], strategy_id: str
) -> list[dict[str, float | str]]:
    strategy = get_strategy(strategy_id)
    items = [
        {
            "start": float(sentence["start"]),
            "end": float(sentence["end"]),
            "text": _normalize_text(strategy.process_text(str(sentence["text"]))),
        }
        for sentence in sentences
        if _normalize_text(sentence.get("text", ""))
    ]
    mask = strategy.keep_lines(
        [str(item["text"]) for item in items],
        [(float(item["start"]), float(item["end"])) for item in items],
    )
    return [item for item, keep in zip(items, mask) if keep]


def _split_text(text: str, limit: int) -> list[str]:
    text = text.strip()
    chunks: list[str] = []
    while len(text) > limit:
        minimum = max(1, int(limit * 0.55))
        split_at = 0
        for index in range(limit - 1, minimum - 1, -1):
            character = text[index]
            if character.isspace():
                split_at = index
                break
            if character in _BREAK_AFTER:
                split_at = index + 1
                break
        if split_at == 0:
            split_at = limit
        chunks.append(text[:split_at].strip())
        text = text[split_at:].strip()
    if text:
        chunks.append(text)
    return chunks


def _split_sentence(
    sentence: Mapping[str, float | str], options: SubtitleOptions
) -> list[tuple[float, float, tuple[str, ...]]]:
    text = str(sentence["text"])
    start = max(0.0, float(sentence["start"]))
    end = max(start + 0.001, float(sentence["end"]))
    duration = end - start
    reading_limit = max(1, int(options.max_characters_per_second * options.max_cue_duration_ms / 1000))
    line_width = max(1, min(options.max_characters_per_line, reading_limit))
    chunks: list[tuple[str, ...]] = []
    current_lines: list[str] = []
    current_characters = 0
    for line in _split_text(text, line_width):
        line_characters = len(line)
        if current_lines and (
            len(current_lines) >= options.max_lines_per_cue
            or current_characters + line_characters > reading_limit
        ):
            chunks.append(tuple(current_lines))
            current_lines = []
            current_characters = 0
        current_lines.append(line)
        current_characters += line_characters
    if current_lines:
        chunks.append(tuple(current_lines))
    weights = [
        max(1, sum(len(line.replace(" ", "")) for line in lines))
        for lines in chunks
    ]
    total_weight = sum(weights)
    values = []
    cursor = start
    consumed = 0
    for index, (lines, weight) in enumerate(zip(chunks, weights)):
        consumed += weight
        chunk_end = end if index == len(chunks) - 1 else start + duration * consumed / total_weight
        values.append((cursor, max(cursor + 0.001, chunk_end), lines))
        cursor = chunk_end
    return values


def _merge_short_sentences(
    items: list[dict[str, float | str]], options: SubtitleOptions
) -> list[dict[str, float | str]]:
    if not items:
        return []
    capacity = options.max_characters_per_line * options.max_lines_per_cue
    maximum_duration = options.max_cue_duration_ms / 1000
    minimum_duration = options.min_cue_duration_ms / 1000
    maximum_gap = options.cue_gap_ms / 1000
    merged: list[dict[str, float | str]] = []
    for item in items:
        if merged:
            previous = merged[-1]
            gap = float(item["start"]) - float(previous["end"])
            combined_text = f'{previous["text"]} {item["text"]}'.strip()
            combined_duration = float(item["end"]) - float(previous["start"])
            short = (
                float(previous["end"]) - float(previous["start"]) < minimum_duration
                or float(item["end"]) - float(item["start"]) < minimum_duration
            )
            if (
                short
                and gap <= maximum_gap
                and len(combined_text) <= capacity
                and combined_duration <= maximum_duration
            ):
                merged[-1] = {
                    "start": previous["start"],
                    "end": item["end"],
                    "text": combined_text,
                }
                continue
        merged.append(dict(item))
    return merged


def build_subtitle_cues(
    sentences: Iterable[Mapping[str, float | str]],
    strategy_id: str,
    options: SubtitleOptions | Mapping[str, object] | None = None,
) -> list[SubtitleCue]:
    """Create ordered, non-overlapping cues without inventing model timestamps."""
    resolved = options if isinstance(options, SubtitleOptions) else SubtitleOptions.from_mapping(options)
    items = _merge_short_sentences(
        _postprocess_timed_sentences(sentences, strategy_id), resolved
    )
    raw_cues: list[tuple[float, float, tuple[str, ...]]] = []
    for sentence in items:
        raw_cues.extend(_split_sentence(sentence, resolved))

    gap = resolved.cue_gap_ms / 1000
    cues: list[SubtitleCue] = []
    previous_end = 0.0
    for start, end, lines in raw_cues:
        adjusted_start = max(start, previous_end + (gap if cues else 0.0))
        if adjusted_start >= end:
            adjusted_start = previous_end
        adjusted_end = max(adjusted_start + 0.001, end)
        cues.append(
            SubtitleCue(
                adjusted_start,
                adjusted_end,
                lines,
            )
        )
        previous_end = adjusted_end
    return cues


def format_srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{milliseconds:03d}"


def render_srt(cues: Iterable[SubtitleCue]) -> str:
    blocks = []
    for index, cue in enumerate(cues, start=1):
        blocks.append(
            "\n".join(
                (
                    str(index),
                    f"{format_srt_timestamp(cue.start)} --> {format_srt_timestamp(cue.end)}",
                    *cue.lines,
                )
            )
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def build_srt_document(
    sentences: Iterable[Mapping[str, float | str]],
    strategy_id: str,
    options: SubtitleOptions | Mapping[str, object] | None = None,
    *,
    word_segments: Iterable[object] | None = None,
    protected_terms: tuple[str, ...] = (),
    media_duration: float | None = None,
) -> str:
    if word_segments is not None:
        word_cues = build_word_timed_subtitle_cues(
            word_segments, strategy_id, options,
            protected_terms=protected_terms, media_duration=media_duration,
        )
        if word_cues:
            return render_srt(word_cues)
    cues = build_subtitle_cues(sentences, strategy_id, options)
    if media_duration is not None and cues and cues[-1].end > media_duration:
        resolved = options if isinstance(options, SubtitleOptions) else SubtitleOptions.from_mapping(options)
        cues = _fit_word_cues(cues, resolved, media_duration)
    return render_srt(cues)
