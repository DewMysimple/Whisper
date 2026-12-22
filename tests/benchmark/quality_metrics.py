"""Reference-based ASR metrics; never interpret backend placeholder confidence."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from itertools import pairwise
import math
import re
from statistics import fmean
from typing import TYPE_CHECKING
import unicodedata

if TYPE_CHECKING:
    from whisper_subtitle.domain.subtitles import SubtitleOptions


def normalize(text: str) -> str:
    return "".join(c.lower() if c.isspace() or unicodedata.category(c)[0] in {"L", "N"}
                   else " " for c in unicodedata.normalize("NFKC", text))


def edit_distance(reference, hypothesis) -> int:
    """Exact unit-cost Levenshtein using bit vectors, bounded by reference length."""
    if not reference:
        return len(hypothesis)
    masks = {}
    for i, unit in enumerate(reference):
        masks[unit] = masks.get(unit, 0) | (1 << i)
    positive, negative, score = ~0, 0, len(reference)
    high_bit = 1 << (len(reference) - 1)
    for unit in hypothesis:
        equal = masks.get(unit, 0)
        combined = equal | negative
        horizontal = (((equal & positive) + positive) ^ positive) | equal
        plus = negative | ~(horizontal | positive)
        minus = positive & horizontal
        score += bool(plus & high_bit) - bool(minus & high_bit)
        plus = (plus << 1) | 1
        positive = (minus << 1) | ~(combined | plus)
        negative = combined & plus
    return score


def text_metrics(reference: str | None, hypothesis: str) -> dict:
    if reference is None:
        return {"cer": None, "wer": None, "unexpected_text_units": None, "empty_omission": None}
    ref, hyp = normalize(reference), normalize(hypothesis)
    chars, recognized = "".join(ref.split()), "".join(hyp.split())
    words, recognized_words = ref.split(), hyp.split()
    return {
        "cer": edit_distance(chars, recognized) / len(chars) if chars else None,
        "wer": edit_distance(words, recognized_words) / len(words) if words else None,
        "unexpected_text_units": len(recognized) if not chars else 0,
        "empty_omission": bool(chars and not recognized),
    }


_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")


def _mixed_units(text: str) -> list[str]:
    """Use one unit per Han character, one per other alphanumeric word.

    Apply the same Traditional-to-Simplified conversion as the application.
    Keep this separate from the historical CER and whitespace-based WER.
    """
    text = unicodedata.normalize("NFKC", text)
    if _HAN.search(text):
        from whisper_subtitle.domain.postprocess.multilingual import sanitize_and_simplify

        text = sanitize_and_simplify(text)
    return _HAN.sub(r" \g<0> ", normalize(text.casefold())).split()


def mixed_text_metrics(reference: str | None, hypothesis: str) -> dict:
    """Mixed error rate has no denominator for silence or an absent transcript."""
    expected = _mixed_units(reference or "")
    errors = edit_distance(expected, _mixed_units(hypothesis)) if expected else None
    return {
        "mixed_reference_units": len(expected) if reference is not None else None,
        "mixed_edit_count": errors,
        "mixed_error_rate": errors / len(expected) if errors is not None else None,
    }


def term_metrics(terms: Iterable[str] | None, hypothesis: str) -> dict:
    """Score once per distinct expected term, preserving its original spelling."""
    if isinstance(terms, str):
        raise ValueError("Expected a list of terms")
    expected = {}
    for term in terms or ():
        if not isinstance(term, str) or not (units := _mixed_units(term)):
            raise ValueError("Each term must contain letters or numbers")
        expected.setdefault(" ".join(units), term)
    # Padding both sides avoids counting e.g. ASR inside ASRtools.
    text = " " + " ".join(_mixed_units(hypothesis)) + " " if expected else ""
    missing = [term for key, term in expected.items() if f" {key} " not in text]
    hits = len(expected) - len(missing)
    return {
        "term_count": len(expected),
        "term_hit_count": hits if expected else None,
        "term_hit_rate": hits / len(expected) if expected else None,
        "missing_terms": missing,
    }


def srt_cues(text: str, *, preserve_lines: bool = False) -> list[dict]:
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        times = re.fullmatch(r"(\d+):(\d\d):(\d\d),(\d{3}) --> (\d+):(\d\d):(\d\d),(\d{3})", lines[1])
        if times:
            h, m, s, ms, eh, em, es, ems = map(int, times.groups())
            cues.append({"start": h*3600+m*60+s+ms/1000,
                         "end": eh*3600+em*60+es+ems/1000,
                         "text": ("\n" if preserve_lines else " ").join(lines[2:])})
    return cues


def subtitle_metrics(cues: list[dict] | str, options: SubtitleOptions | Mapping | None = None) -> dict:
    """Score in file order at SRT precision. Pass raw SRT to retain line breaks.

    CPS includes punctuation and spaces within each line. Cues of nonpositive
    duration are reported separately and excluded from duration and CPS rates.
    Signed gaps include overlaps. A short gap is nonnegative and below target.
    """
    from whisper_subtitle.domain.subtitles import SubtitleOptions

    if isinstance(cues, str):
        cues = srt_cues(cues, preserve_lines=True)
    limits = options if isinstance(options, SubtitleOptions) else SubtitleOptions.from_mapping(options)
    edges = [(round(cue["start"] * 1000), round(cue["end"] * 1000)) for cue in cues]
    gaps = [right[0] - left[1] for left, right in pairwise(edges)]
    short = long = overlong_lines = excess_lines = 0
    speeds = []
    for cue, (start, end) in zip(cues, edges, strict=True):
        lines = cue["text"].splitlines()
        overlong_lines += sum(len(line) > limits.max_characters_per_line for line in lines)
        excess_lines += len(lines) > limits.max_lines_per_cue
        duration = end - start
        if duration <= 0:
            continue
        short += duration < limits.min_cue_duration_ms
        long += duration > limits.max_cue_duration_ms
        speeds.append(sum(map(len, lines)) * 1000 / duration)
    speeds.sort()
    fast = sum(speed > limits.max_characters_per_second for speed in speeds)
    return {
        "cue_count": len(cues),
        "invalid_duration_count": len(cues) - len(speeds),
        "short_cue_count": short,
        "short_cue_rate": short / len(speeds) if speeds else None,
        "long_cue_count": long,
        "overlong_line_count": overlong_lines,
        "excess_line_cue_count": excess_lines,
        "overlap_count": sum(gap < 0 for gap in gaps),
        "short_gap_count": sum(0 <= gap < limits.cue_gap_ms for gap in gaps),
        "min_gap_ms": min(gaps, default=None),
        "mean_gap_ms": fmean(gaps) if gaps else None,
        "fast_cue_count": fast,
        "fast_cue_rate": fast / len(speeds) if speeds else None,
        "mean_cps": fmean(speeds) if speeds else None,
        "p95_cps": speeds[math.ceil(len(speeds) * .95) - 1] if speeds else None,
        "max_cps": speeds[-1] if speeds else None,
    }


def timing_metrics(reference_spans: list[dict], cues: list[dict]) -> dict:
    """Score only text unique on both sides. Indices refer to the hashed annotation list."""
    keys = ["".join(normalize(span["text"]).split()) for span in reference_spans]
    frequencies = Counter(keys)
    by_text = defaultdict(list)
    for cue in cues:
        by_text["".join(normalize(cue["text"]).split())].append(cue)
    matched, missing, offsets = [], [], []
    for index, (key, span) in enumerate(zip(keys, reference_spans, strict=True)):
        candidates = by_text.get(key, [])
        if not candidates:
            missing.append(span["text"])
        if key and frequencies[key] == len(candidates) == 1:
            matched.append(index)
            offsets.extend(abs(candidates[0][field] - span[field]) for field in ("start", "end"))
    return {"timed_reference_count": len(reference_spans), "matched_reference_count": len(matched),
            "matched_reference_indices": matched,
            "missing_reference_spans": missing,
            "mean_boundary_offset_seconds": sum(offsets)/len(offsets) if offsets else None}


def _boundary_deletions(expected: list[str], observed: list[str]) -> int:
    """Align a short annotation anywhere in nearby output, allowing extra context.

    Minimize (edits, negative exact matches, deletions) so a substitution
    does not become an omission when both explanations are equally good.
    """
    row = [(0, 0, 0)] * (len(observed) + 1)
    for index, unit in enumerate(expected, 1):
        new = [(index, 0, index)]
        for col, other in enumerate(observed, 1):
            edits, matches, deleted = row[col - 1]
            align = (edits + (unit != other), matches - (unit == other), deleted)
            edits, matches, deleted = row[col]
            drop = (edits + 1, matches, deleted + 1)
            edits, matches, deleted = new[-1]
            insert = (edits + 1, matches, deleted)
            new.append(min(align, drop, insert))
        row = new
    return min(row)[2]


def _boundary_repeat(expected: list[str], observed: list[str]) -> bool:
    """Flag an adjacent repeated fragment that a single annotation cannot explain."""
    annotated = " " + " ".join(expected) + " "
    for edge in range(1, len(observed)):
        for size in range(1, min(len(expected), edge, len(observed) - edge) + 1):
            piece = observed[edge - size:edge]
            if piece != observed[edge:edge + size]:
                continue
            fragment = " ".join(piece)
            if f" {fragment} " in annotated and f" {fragment} {fragment} " not in annotated:
                return True
    return False


def boundary_metrics(reference_spans: list[dict] | None, cues: list[dict], *,
                     margin_seconds: float = 0.5) -> dict:
    """Score short, explicitly timed phrases straddling known audio boundaries.

    Each annotation contributes at most one omission and one repeat. This is
    a local text diagnostic, not inferred word timing or proof of audio loss.
    Include adjacent cues intersecting the padded interval in their file order.
    """
    if not math.isfinite(margin_seconds) or margin_seconds < 0:
        raise ValueError("Boundary margin must be finite and nonnegative")
    count = omissions = repeats = missing_units = exact = 0
    for span in reference_spans or ():
        start, end = span["start"], span["end"]
        expected = _mixed_units(span["text"])
        if not expected or not (0 <= start < end < math.inf):
            raise ValueError("Expected a nonempty timed boundary reference")
        observed = []
        for cue in cues:
            if cue["end"] > start - margin_seconds and cue["start"] < end + margin_seconds:
                observed.extend(_mixed_units(cue["text"]))
        # Substitutions can leave the deletion count at zero despite no match.
        # Require a contiguous phrase on whole mixed-unit boundaries.
        matched = f" {' '.join(expected)} " in f" {' '.join(observed)} "
        deleted = 0 if matched else _boundary_deletions(expected, observed)
        count += 1
        exact += matched
        omissions += deleted > 0
        missing_units += deleted
        repeats += _boundary_repeat(expected, observed)
    return {
        "boundary_reference_count": count,
        "boundary_exact_match_count": exact if count else None,
        "boundary_unmatched_rate": (count - exact) / count if count else None,
        "boundary_omission_count": omissions if count else None,
        "boundary_omitted_units": missing_units if count else None,
        "boundary_repeat_count": repeats if count else None,
        "boundary_omission_rate": omissions / count if count else None,
        "boundary_repeat_rate": repeats / count if count else None,
    }


_QUALITY_DELTAS = (
    "mixed_error_rate", "srt_cer", "srt_wer", "srt_mixed_error_rate", "srt_unexpected_text_units",
    "term_hit_count", "term_hit_rate", "rtf", "peak_gpu_process_mib",
    "boundary_exact_match_count", "boundary_unmatched_rate",
    "boundary_omission_count", "boundary_omitted_units", "boundary_repeat_count",
    "boundary_omission_rate", "boundary_repeat_rate",
    "cue_count", "invalid_duration_count", "short_cue_count", "short_cue_rate",
    "long_cue_count", "overlong_line_count", "excess_line_cue_count", "overlap_count",
    "short_gap_count", "min_gap_ms", "mean_gap_ms", "fast_cue_count", "fast_cue_rate",
    "mean_cps", "p95_cps", "max_cps",
)


def _same_assets(before: dict, after: dict, model: str) -> bool:
    """Both checkpoints must have measured weights, not just matching IDs."""
    from whisper_subtitle.domain.models import MODELS_BY_ID

    if model not in MODELS_BY_ID:
        return False
    left, right = before.get("model_fingerprints"), after.get("model_fingerprints")
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    assets = left.get(model)
    if not isinstance(assets, dict) or assets != right.get(model):
        return False
    for name in (model, MODELS_BY_ID[model].companion_id):
        files = assets.get(name)
        if (not isinstance(files, dict)
                or not any(path.endswith((".safetensors", ".bin")) for path in files)
                or not all(isinstance(digest, str) and digest for digest in files.values())):
            return False
    return True


def _complete_inputs(row: dict) -> bool:
    return (all(isinstance(row.get(key), str) and row[key].strip() for key in
                ("sample_id", "model_id", "input_sha256", "reference_sha256", "preset_id"))
            and all(isinstance(row.get(key), dict) and row[key] for key in
                    ("parameters", "subtitle_options", "metrics")))


def _same_timed_subset(left: dict, right: dict) -> bool:
    """Means over different surviving phrases are not paired observations."""
    indices = left.get("matched_reference_indices")
    count = left.get("timed_reference_count")
    return (isinstance(indices, list) and bool(indices) and isinstance(count, int)
            and count == right.get("timed_reference_count")
            and indices == right.get("matched_reference_indices")
            and all(type(i) is int and 0 <= i < count for i in indices)
            and len(set(indices)) == len(indices) == left.get("matched_reference_count")
            == right.get("matched_reference_count"))


def compare_reports(before: dict, after: dict) -> list[dict]:
    """Pair actual report inputs strictly, retaining the bare results-only API."""
    bare = set(before) == set(after) == {"results"}
    mode = before.get("mode")
    same_protocol = (mode in ("cold", "per-model") and mode == after.get("mode")
                     and before.get("measurement_version") == after.get("measurement_version") == 2)
    previous = {}
    counts = Counter()
    current = Counter()
    order = defaultdict(list)
    for row in before["results"]:
        key = (row.get("sample_id"), row.get("model_id"))
        previous[key] = row
        counts[key] += 1
        order[key[1]].append(key[0])
    for row in after["results"]:
        current[(row.get("sample_id"), row.get("model_id"))] += 1
    positions = Counter()
    invalid_context = set()
    comparisons = []
    for result in after["results"]:
        sample, model = key = (result.get("sample_id"), result.get("model_id"))
        old = previous.get(key, {})
        comparable = (
            counts[key] == current[key] == 1
            and old.get("status") == result.get("status") == "completed"
            and bool(result.get("input_sha256"))
            and all(old.get(k) == result.get(k) for k in
                    ("input_sha256", "reference_sha256", "preset_id", "parameters", "subtitle_options"))
            and (bare or (same_protocol and _complete_inputs(old) and _complete_inputs(result)
                          and _same_assets(before, after, model)))
        )
        if mode == "per-model":
            # The first sample loads the model. Every later row depends on the
            # same preceding workload. The candidate may still be in progress.
            index = positions[model]
            positions[model] += 1
            if not comparable or index >= len(order[model]) or order[model][index] != sample:
                invalid_context.add(model)
            comparable = model not in invalid_context
        deltas = {}
        if comparable:
            before_metrics, after_metrics = old.get("metrics", {}), result.get("metrics", {})
            keys = ("cer", "wer", "unexpected_text_units", "mean_boundary_offset_seconds",
                    "total_seconds", "peak_rss_mib", "peak_gpu_device_mib")
            for key in keys + tuple(k for k in _QUALITY_DELTAS if k in before_metrics or k in after_metrics):
                a, b = before_metrics.get(key), after_metrics.get(key)
                paired = all(type(v) in (float, int) and math.isfinite(v) for v in (a, b))
                if key == "mean_boundary_offset_seconds":
                    paired = paired and bool(result.get("reference_sha256")) and _same_timed_subset(
                        before_metrics, after_metrics
                    )
                deltas[key] = b-a if paired else None
        comparisons.append({"sample_id": sample, "model_id": model,
                            "comparable": comparable, "delta_candidate_minus_baseline": deltas})
    return comparisons
