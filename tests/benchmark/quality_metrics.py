"""Reference-based ASR metrics; never interpret backend placeholder confidence."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from difflib import SequenceMatcher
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


def _entity_units(text: str) -> tuple[str, ...]:
    """Keep technical spellings such as C++, C#, .NET and Node.js intact."""
    if not isinstance(text, str):
        raise ValueError("Entity text must be a string")
    text = unicodedata.normalize("NFKC", text).casefold()
    if _HAN.search(text):
        from whisper_subtitle.domain.postprocess.multilingual import sanitize_and_simplify

        text = _HAN.sub(r" \g<0> ", sanitize_and_simplify(text))
    return tuple(re.findall(r"\.?\w+(?:[.-]\w+)*(?:[+#]+\w*)?", text))


def _entity_key(label: str) -> tuple[str, ...]:
    key = _entity_units(label)
    if not any(c.isalnum() for unit in key for c in unit):
        raise ValueError("Each entity label must contain letters or numbers")
    return key


def _entity_stream(text, vocabulary):
    """Retain ordinary words as alignment anchors. Never reuse a nested label."""
    tokens = _entity_units(text)
    i = 0
    while i < len(tokens):
        for label in vocabulary.get(tokens[i], ()):
            if tokens[i:i + len(label)] == label:
                yield label
                i += len(label)
                break
        else:
            yield tokens[i]
            i += 1


def _entity_pairs(expected, observed, alternatives):
    """Align a run between ordinary words, including adjacent repeated names."""
    # Minimize edits, then prefer exact occurrences and labelled confusions.
    previous = [(i, 0, 0) for i in range(len(observed) + 1)]
    directions = []
    for i, key in enumerate(expected, 1):
        row = [(i, 0, 0)]
        path = bytearray()
        for j, other in enumerate(observed, 1):
            edits, matches, confusions = previous[j - 1]
            pair = (edits + (key != other), matches - (key == other),
                    confusions - (other in alternatives.get(key, ())))
            choices = (pair, (previous[j][0] + 1, *previous[j][1:]), (row[-1][0] + 1, *row[-1][1:]))
            row.append(min(choices))
            path.append(choices.index(row[-1]))
        previous = row
        directions.append(path)
    i, j = len(expected), len(observed)
    while j:
        step = directions[i - 1][j - 1] if i else 2
        if step != 1:
            yield expected[i - 1] if step == 0 else None, observed[j - 1]
            j -= 1
        if step != 2:
            i -= 1


def entity_metrics(reference: str, hypothesis: str, entities: list[dict],
                   distractors: list[str]) -> dict:
    """Count occurrences in transcript order, including known wrong alternatives.

    A confusion is a missed target and one extra lexical occurrence, never
    two insertions if the wrong spelling is also a distractor. Unclassified
    distractors contribute to the overall total only. No phonetic guessing.
    """
    groups = {kind: dict(expected=0, hits=0, misses=0, confusions=0, insertions=0)
              for kind in ("name", "technical", "homophone")}
    if not isinstance(entities, list) or not isinstance(distractors, list):
        raise ValueError("Expected lists of annotated entities and distractors")
    kinds = {}
    alternatives = defaultdict(set)
    labels = {_entity_key(term) for term in distractors}
    decoys = labels.copy()
    for item in entities:
        if not isinstance(item, dict) or item.get("kind") not in groups:
            raise ValueError("Unknown entity kind")
        key = _entity_key(item.get("term"))
        if kinds.setdefault(key, item["kind"]) != item["kind"]:
            raise ValueError("Conflicting kinds for the same entity")
        if not isinstance(item.get("confusions", []), list):
            raise ValueError("Expected a list of annotated confusions")
        alternatives[key].update(_entity_key(s) for s in item.get("confusions", []))
        if key in alternatives[key]:
            raise ValueError("A confusion must differ from its target")
        labels.add(key)
        labels.update(alternatives[key])

    vocabulary = defaultdict(list)
    for key in sorted(labels, key=len, reverse=True):
        vocabulary[key[0]].append(key)
    expected = list(_entity_stream(reference, vocabulary))
    observed = list(_entity_stream(hypothesis, vocabulary))
    counts = Counter(expected)
    if any(counts[key] == 0 for key in kinds) or decoys.intersection(counts):
        raise ValueError("Reference must include each entity and exclude distractors")
    for key, kind in kinds.items():
        groups[kind]["expected"] += counts[key]

    insertions = decoy_insertions = 0
    # An unrelated insertion elsewhere cannot explain a missing target.
    anchors = SequenceMatcher(lambda key: isinstance(key, tuple), expected, observed, autojunk=False)
    for operation, i, end, j, stop in anchors.get_opcodes():
        targets = [unit for unit in expected[i:end] if isinstance(unit, tuple)]
        actual = [unit for unit in observed[j:stop] if isinstance(unit, tuple)]
        pairs = zip(targets, actual, strict=True) if operation == "equal" else (
            _entity_pairs(targets, actual, alternatives)
        )
        for key, unit in pairs:
            if unit == key:
                if key in kinds:
                    groups[kinds[key]]["hits"] += 1
                continue
            insertions += 1
            decoy_insertions += int(unit in decoys)
            if unit in alternatives.get(key, ()):
                groups[kinds[key]]["confusions"] += 1
                groups[kinds[key]]["insertions"] += 1
            elif unit in kinds:
                groups[kinds[unit]]["insertions"] += 1
    for group in groups.values():
        group["misses"] = group["expected"] - group["hits"]
    return {
        **{"entity_" + field: sum(group[field] for group in groups.values())
           for field in ("expected", "hits", "misses", "confusions")},
        "entity_insertions": insertions,
        "entity_distractor_insertions": decoy_insertions,
        "entity_by_kind": groups,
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


def _boundary_alignment(expected: list[str], observed: list[str],
                        first: int, stop: int) -> tuple[int, bool]:
    """Allow free context and minimize edits, negative matches, then deletions.

    The last two tie breakers count only errors within the target. Adjacent
    words anchor the alignment without their errors counting as cut errors.
    """
    row = [(0, 0, 0, 0, 0)] * (len(observed) + 1)
    for index, unit in enumerate(expected):
        focus = first <= index < stop
        lost = row[0][3] + focus
        new = [(index + 1, 0, index + 1, lost, lost)]
        for col, other in enumerate(observed, 1):
            edits, matches, deleted, lost, errors = row[col - 1]
            align = (edits + (unit != other), matches - (unit == other), deleted,
                     lost, errors + (focus and unit != other))
            edits, matches, deleted, lost, errors = row[col]
            drop = (edits + 1, matches, deleted + 1, lost + focus, errors + focus)
            edits, matches, deleted, lost, errors = new[-1]
            insert = (edits + 1, matches, deleted, lost, errors + (first <= index < stop - 1))
            new.append(min(align, drop, insert))
        row = new
    _, _, _, lost, errors = min(row)
    return lost, errors == 0


def _boundary_repeat(expected: list[str], observed: list[str], target: list[str]) -> bool:
    """Flag an adjacent repeated fragment that a single annotation cannot explain."""
    annotated = " " + " ".join(expected) + " "
    focused = " " + " ".join(target) + " "
    for edge in range(1, len(observed)):
        for size in range(1, min(len(target), edge, len(observed) - edge) + 1):
            piece = observed[edge - size:edge]
            if piece != observed[edge:edge + size]:
                continue
            fragment = " ".join(piece)
            if f" {fragment} " in focused and f" {fragment} {fragment} " not in annotated:
                return True
    return False


def _boundary_units(text: str) -> list[str]:
    # A spaced initialism or possessive apostrophe must not create fake
    # dropped words. Keep historical mixed error scoring unchanged.
    text = re.sub(r"(?<=[A-Za-z])['’](?=[A-Za-z])", "", text)
    text = re.sub(r"(?<![A-Za-z0-9])(?:[A-Z]\s+){2,}[A-Z](?![A-Za-z0-9])",
                  lambda match: "".join(match.group().split()), text)
    return _mixed_units(text)


def boundary_metrics(reference_spans: list[dict] | None, cues: list[dict], *,
                     margin_seconds: float = 0.5) -> dict:
    """Score short, explicitly timed phrases straddling known audio boundaries.

    Each annotation contributes at most one omission and one repeat. This is
    a local text diagnostic, not inferred word timing or proof of audio loss.
    Include adjacent cues intersecting the padded interval in their file order.
    """
    if not math.isfinite(margin_seconds) or margin_seconds < 0:
        raise ValueError("Boundary margin must be finite and nonnegative")
    references = reference_spans or []
    return _score_boundaries(references, cues, [[i] for i in range(len(references))],
                             margin_seconds=margin_seconds)


def _score_boundaries(references, cues, indices, *, margin_seconds, word_level=False):
    labels = [_boundary_units(s["text"]) for s in references]
    for units, span in zip(labels, references, strict=True):
        if not units or not (0 <= span["start"] < span["end"] < math.inf):
            raise ValueError("Expected a nonempty timed boundary reference")
    count = omissions = repeats = missing_units = exact = 0
    for group in indices:
        left, right = group[0], group[-1]
        # Include an anchor on each side to disambiguate a missing word
        # from an adjacent word whose alignment overlaps the cut.
        lo, hi = (max(0, left - 1), min(len(labels) - 1, right + 1)) if word_level else (left, right)
        start, end = references[lo]["start"], references[hi]["end"]
        expected = [unit for units in labels[lo:hi + 1] for unit in units]
        first = len(labels[lo]) if lo < left else 0
        stop = len(expected) - (len(labels[hi]) if hi > right else 0)
        observed = _boundary_units(" ".join(
            cue["text"] for cue in cues
            if cue["end"] > start - margin_seconds and cue["start"] < end + margin_seconds
        ))
        # Substitutions can leave the deletion count at zero despite no match.
        # Require a contiguous phrase on whole mixed-unit boundaries.
        matched = f" {' '.join(expected)} " in f" {' '.join(observed)} "
        deleted = 0
        if not matched:
            deleted, matched = _boundary_alignment(expected, observed, first, stop)
        count += 1
        exact += matched
        omissions += deleted > 0
        missing_units += deleted
        repeats += _boundary_repeat(expected, observed, expected[first:stop])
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


def actual_boundary_metrics(reference_spans: list[dict], cues: list[dict], cuts: list[float],
                            *, word_level: bool = False) -> dict:
    """Diagnose independently labelled speech around measured cut times in seconds.

    A phrase straddling several cuts is still just one weak observation. For
    independent word timings inspect the crossing word. Between words, inspect
    the nearest pair only when both sides are within 500 ms. This excludes
    one-sided and long silences. Neither metric attributes errors to the cut.
    """
    if any(type(t) not in (int, float) or not 0 < t < math.inf for t in cuts):
        raise ValueError("Expected finite positive cut times")
    if word_level and any(a["end"] > b["start"] for a, b in pairwise(reference_spans)):
        raise ValueError("Word annotations must be ordered and non-overlapping")
    times = sorted(set(cuts))
    groups = set()
    covered = 0
    for cut in times:
        crossing = [(i,) for i, span in enumerate(reference_spans)
                    if span["start"] < cut < span["end"]]
        if word_level and not crossing:
            for i, (left, right) in enumerate(pairwise(reference_spans)):
                if cut - .5 <= left["end"] <= cut <= right["start"] <= cut + .5:
                    crossing.append((i, i + 1))
                    break
        covered += bool(crossing)
        groups.update(crossing)
    indices = [list(group) for group in sorted(groups)]
    return {
        **_score_boundaries(reference_spans, cues, indices, margin_seconds=0 if word_level else .5,
                            word_level=word_level),
        "boundary_source": "actual-word" if word_level else "actual-phrase",
        "boundary_cut_times": times,
        "boundary_cut_count": len(times),
        "boundary_covered_cut_count": covered,
        "boundary_reference_indices": indices,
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


def _same_boundaries(left: dict, right: dict) -> bool:
    source = left.get("boundary_source")
    if (source != right.get("boundary_source") or not left.get("boundary_reference_count")
            or left.get("boundary_reference_count") != right.get("boundary_reference_count")):
        return False
    if source == "annotated":
        return True
    return source in ("actual-phrase", "actual-word") and all(
        left.get(key) and left[key] == right.get(key)
        for key in ("boundary_cut_times", "boundary_reference_indices")
    )


def compare_reports(before: dict, after: dict) -> list[dict]:
    """Pair actual report inputs strictly, retaining the bare results-only API."""
    bare = set(before) == set(after) == {"results"}
    mode = before.get("mode")
    same_protocol = (mode in ("cold", "per-model") and mode == after.get("mode")
                     and before.get("measurement_version") == after.get("measurement_version")
                     and before.get("measurement_version") in (2, 3))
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
                if key.startswith("boundary_"):
                    paired = paired and bool(result.get("reference_sha256")) and _same_boundaries(
                        before_metrics, after_metrics
                    )
                deltas[key] = b-a if paired else None
        comparisons.append({"sample_id": sample, "model_id": model,
                            "comparable": comparable, "delta_candidate_minus_baseline": deltas})
    return comparisons
