"""Phrase and line planning on measured, indivisible subtitle units."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from math import ceil, inf
from typing import TYPE_CHECKING
from unicodedata import east_asian_width, normalize

if TYPE_CHECKING:
    from .subtitles import SubtitleOptions


@dataclass(frozen=True, slots=True)
class TimedUnit:
    start: float
    end: float
    text: str
    leading_space: bool = False


STRONG_END = frozenset(".。!！?？")
_SOFT_END = frozenset(",，;；:：、")
_WEAK_END = frozenset(
    "a an the and or to for from of at in on with by is are as my your his their".split()
)
_CONTINUATIONS = frozenset("的了着过地得呢吧吗啊")


def join_text(units: list[TimedUnit]) -> str:
    return "".join((" " if i and unit.leading_space else "") + unit.text
                   for i, unit in enumerate(units))


def _term_key(text: str) -> str:
    return "".join(normalize("NFKC", text).casefold().split())


def protect_phrases(units: list[TimedUnit], terms: tuple[str, ...], options: SubtitleOptions) -> list[TimedUnit]:
    """Bind glossary matches only when a single line can carry the whole phrase."""
    if not terms:
        return units
    keys = [_term_key(unit.text) for unit in units]
    source = "".join(keys)
    edges = [0]
    for key in keys:
        edges.append(edges[-1] + len(key))
    ends = {}
    for term in {_term_key(t) for t in terms}:
        if not term:
            continue
        pos = source.find(term)
        while pos >= 0:
            first = bisect_right(edges, pos) - 1
            stop = bisect_left(edges, pos + len(term))
            if stop > first + 1 and stop - first <= options.max_characters_per_line:
                phrase = units[first:stop]
                if (len(join_text(phrase)) <= options.max_characters_per_line
                        and phrase[-1].end - phrase[0].start <= options.max_cue_duration_ms / 1000
                        and all(b.start - a.end < .5 for a, b in zip(phrase, phrase[1:]))):
                    ends[first] = max(stop, ends.get(first, 0))
            pos = source.find(term, pos + len(term))
    result = []
    index = 0
    while index < len(units):
        unit = units[index]
        stop = ends.get(index, index + 1)
        if stop > index + 1:
            phrase = units[index:stop]
            unit = TimedUnit(unit.start, max(u.end for u in phrase), join_text(phrase), unit.leading_space)
        result.append(unit)
        index = stop
    return result


def _width(text: str) -> int:
    """Use display cells only for balance. Hard limits count characters."""
    return sum(2 if east_asian_width(c) in "WF" else 1 for c in text)


def _break_cost(left: TimedUnit, right: TimedUnit) -> float:
    """Positive favors joining, negative favors a phrase break."""
    gap = round((right.start - left.end) * 1000)
    if gap >= 350:
        return -inf
    if left.text[-1] in STRONG_END:
        if left.text == right.text or gap >= 240:
            return -inf
        return -40
    if left.text[-1] in _SOFT_END:
        return -24
    if gap >= 160:
        return -15
    if left.text.casefold() in _WEAK_END or right.text[0] in _CONTINUATIONS:
        return 12
    if right.text[0] in STRONG_END | _SOFT_END or left.text[-1] in "（([“‘《":
        return 28
    return -4 if gap >= 80 else 0


def _layout_lines(group: list[TimedUnit], options: SubtitleOptions, line_count: int) -> tuple[str, ...]:
    """Balance display cells across the minimum feasible number of lines."""
    if line_count == 1:
        return (join_text(group),)
    target = _width(join_text(group)) / line_count
    rows = {0: (0.0, ())}
    for _ in range(line_count):
        choices = {}
        for start, (cost, lines) in rows.items():
            text = ""
            width = 0
            for index in range(start, len(group)):
                unit = group[index]
                part = (" " if text and unit.leading_space else "") + unit.text
                text += part
                if len(text) > options.max_characters_per_line:
                    break
                width += _width(part)
                value = cost + (width - target) ** 2
                if index + 1 < len(group):
                    value += max(-12, _break_cost(unit, group[index + 1]))
                if index + 1 not in choices or value < choices[index + 1][0]:
                    choices[index + 1] = value, (*lines, text)
        rows = choices
    return rows[len(group)][1]


def plan_cues(units: list[TimedUnit], options: SubtitleOptions) -> Iterator[tuple[float, float, tuple[str, ...]]]:
    """Find the minimum-cost sequence over every feasible contiguous phrase.

    A suffix cost lets an earlier break absorb an otherwise isolated last word.
    Candidate width, elapsed time and line count bound the search per start.
    """
    count = len(units)
    width = options.max_characters_per_line
    minimum = options.min_cue_duration_ms
    starts = [round(u.start * 1000) for u in units]
    ends = [round(u.end * 1000) for u in units]
    breaks = [_break_cost(a, b) for a, b in zip(units, units[1:])] + [0]
    costs = [inf] * count + [0.0]
    choices = [None] * count
    for start in range(count - 1, -1, -1):
        line_chars = total = 0
        lines = 1
        interior = 0
        stop = ends[start]
        for index in range(start, count):
            unit = units[index]
            if index > start:
                if breaks[index - 1] == -inf:
                    break
                interior += max(0, -breaks[index - 1])
            stop = max(stop, ends[index])
            if index > start and stop - starts[start] > options.max_cue_duration_ms:
                break
            part = len(unit.text) + int(line_chars > 0 and unit.leading_space)
            if line_chars + part > width:
                lines += 1
                if lines > options.max_lines_per_cue:
                    break
                line_chars = 0
                part = len(unit.text)
            line_chars += part
            total += part
            duration = (min(stop, starts[index + 1]) if index + 1 < count else stop) - starts[start]
            reading = ceil(total * 1000 / options.max_characters_per_second)
            # Prefer a readable unit to a break at punctuation that flashes.
            penalty = 18 + interior + max(0, breaks[index])
            if duration < minimum:
                penalty += 24 + 42 * (1 - max(duration, 0) / minimum)
            if duration < reading:
                penalty += 18 + 32 * (1 - max(duration, 0) / reading)
            if total <= 3:
                penalty += 16
            penalty += 8 * (1 - total / (width * lines)) ** 2
            cost = penalty + costs[index + 1]
            if cost < costs[start]:
                costs[start] = cost
                choices[start] = index + 1, lines
    start = 0
    while start < count:
        stop, lines = choices[start]
        group = units[start:stop]
        yield group[0].start, max(u.end for u in group), _layout_lines(group, options, lines)
        start = stop
