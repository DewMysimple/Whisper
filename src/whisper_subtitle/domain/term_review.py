"""File-local term evidence. Phonetics only nominate a span for a reread."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from functools import lru_cache
import math
import re

from .quality import hotword_terms
from .transcription import TranscribedSegment, TranscribedWord
from .window_context import review_reason


Words = tuple[TranscribedWord, ...]
_HAN = re.compile(r"[\u3400-\u9fff]{2,8}")
_LATIN = re.compile(r"(?<![a-zA-Z0-9_])[A-Za-z][A-Za-z0-9]{2,23}(?![a-zA-Z0-9_])")
_EDGE = " \t\n\r.,，、。!?？！;；:：…「」『』“”‘’\"()（）[]《》"
_URL = re.compile(r"(?i)://|www\.|@|(?<![a-z0-9_-])[a-z0-9_-]{1,63}\.[a-z]{2,24}(?![a-z])")
_LOOP = re.compile(r"(.{2,32}?)\1{2,}")
_TTL = 300  # seconds of media, independent of wall-clock inference speed
_NAME = re.compile(
    r"(?:欢迎|请到|邀请|有请|采访|感谢|请教|记者|嘉宾|听听|请|(?<![\u3400-\u9fff]))"
    r"([\u3400-\u9fff]{2,3})(?=老师|教授|先生|女士|博士|医生|主任|导演|院士|发言|致辞|出场)"
)
_INTRODUCTION = re.compile(
    r"(?:我叫|名字叫|姓名是|主持人是|发言人是)([\u3400-\u9fff]{2,3})(?=$|[\s，。？！、,.!?])"
)
_TECHNICAL = re.compile(
    r"(?:使用|安装|部署|采用|支持|研究|训练|更新|加载|调用|升级|学习|测试|"
    r"提供|讲解|介绍|开发|基于|(?<![\u3400-\u9fff]))([\u3400-\u9fff]{1,5}?(?:算法|模型|系统|架构|接口|协议|框架|"
    r"引擎|处理器|编译器|数据库|平台|网络|计算|芯片|模块|识别|智能))"
)
_GENERIC = re.compile(r"[的了着我你他她们这那是有也吗都很把在和与]|^(?:一个|一些|所有|普通|通用|相关)")


@dataclass(frozen=True, slots=True)
class TermCandidate:
    term: str
    start: float
    end: float
    explicit: bool
    first: int
    stop: int
    source: str


def _usable(segment: TranscribedSegment) -> bool:
    if (not segment.words or not 0 <= segment.start < segment.end < math.inf
            or _URL.search(segment.text) or review_reason(segment.text, segment.end - segment.start)
            or _LOOP.search("".join(c for c in segment.text.casefold() if c.isalnum()))):
        return False
    last = segment.start
    for word in segment.words:
        if (not last <= word.start <= word.end <= segment.end + 1e-6
                or not any(c.isalnum() for c in word.word)):
            return False
        last = word.end
    return "".join(w.word for w in segment.words).strip() == segment.text.strip()


@lru_cache(maxsize=4096)
def _readings(char: str) -> frozenset[str]:
    # Unused in ordinary transcription. Cache individual characters, never
    # phrases, user dictionaries or portions of previous transcripts.
    from pypinyin import Style, pinyin

    readings = pinyin(char, style=Style.TONE3, heteronym=True, errors="ignore")
    return frozenset(readings[0]) if readings else frozenset()


def _close(source: str, term: str, explicit: bool) -> bool:
    if len(source) != len(term) or source == term:
        return False
    near = 0
    for old, new in zip(source, term, strict=True):
        if old == new:
            continue
        left, right = _readings(old), _readings(new)
        if left & right:
            continue
        if not explicit:
            return False
        a = {s.rstrip("12345") for s in left}
        b = {s.rstrip("12345") for s in right}
        if a & b:
            continue
        # At most one aspiration contrast, with an identical final.
        if near or not any(x[1:] == y[1:] and x[0] + y[0] in
                           ("dt", "td", "bp", "pb", "gk", "kg")
                           for x in a for y in b):
            return False
        near += 1
    return True


def _key(word: TranscribedWord) -> str:
    return word.word.strip(_EDGE).casefold()


def _anchors(words: Words, first: int, stop: int) -> Words | None:
    if first < 1 or stop >= len(words):
        return None
    left = 1 if len(_key(words[first - 1])) > 1 else 2
    right = 1 if len(_key(words[stop])) > 1 else 2
    if first < left or stop + right > len(words):
        return None
    local = words[first - left:stop + right]
    if (any(w.end - w.start < .035 for w in local)
            or (left == right == 2 and _key(local[0]) == _key(local[1])
                and _key(local[-2]) == _key(local[-1]))
            or words[stop - 1].end - words[first].start > 2.5):
        return None
    for k in range(first - left + 1, stop + right):
        # Names are often introduced or followed by a deliberate pause.
        gap = words[k].start - words[k - 1].end
        if gap > (1.0 if k in (first, stop) else .6) + 1e-6:
            return None
    return local[:left] + local[-right:]


def _spans(words: Words, length: int) -> Iterator[tuple[int, int, str]]:
    """Yield whole aligned words. Never match substrings inside Latin words."""
    for i in range(len(words)):
        text = ""
        for j in range(i, min(i + length, len(words))):
            text += words[j].word
            body = text.strip(_EDGE)
            size = len(body.replace(" ", ""))
            if size >= length:
                if size == length:
                    yield i, j + 1, body
                break


def _proposal(words: Words, term: str, explicit: bool, i: int, j: int,
              body: str) -> TermCandidate | None:
    if _HAN.fullmatch(term):
        if not _HAN.fullmatch(body) or not _close(body, term, explicit):
            return None
    elif _LATIN.fullmatch(term):
        # A technical identifier spoken as one word but broken up by ASR.
        # No missing characters, additions, or fuzzy edits to ordinary prose.
        if (not body.isascii() or " " not in body or body.replace(" ", "").casefold() != term.casefold()
                or not re.search(r"[A-Z0-9]", term[1:])):
            return None
    else:
        return None
    if not _anchors(words, i, j):
        return None
    # Protect both complete repetitions and a possible match straddling
    # two repeated terms, e.g. the central BA in ABAB.
    width = j - i
    for k in range(max(0, i - width), min(i, len(words) - 2 * width) + 1):
        if tuple(map(_key, words[k:k + width])) == tuple(map(_key, words[k + width:k + 2 * width])):
            return None
    return TermCandidate(term, words[i].start, words[j - 1].end, explicit, i, j, body)


class TermMemory:
    """One instance per file. Observations never change the decoding prompt."""

    def __init__(self, hotwords: object):
        self._explicit = tuple(t for t in hotword_terms(hotwords)
                               if _HAN.fullmatch(t) or _LATIN.fullmatch(t))[:128]
        self._seen: dict[str, tuple[float, str, bool]] = {}

    @property
    def dynamic_terms(self) -> tuple[str, ...]:
        return tuple(t for t, (_, _, ready) in self._seen.items() if ready)[-16:]

    def _expire(self, now: float) -> None:
        self._seen = {t: data for t, data in self._seen.items() if now - data[0] <= _TTL}

    def observe(self, segment: TranscribedSegment) -> None:
        self._expire(segment.start)
        if not _usable(segment) or any(w.end - w.start < .035 for w in segment.words):
            return
        for term in dict.fromkeys(_distinctive(segment.text)):
            if term in self._explicit or segment.text.casefold().count(term.casefold()) != 1:
                continue
            a, _, b = segment.text.partition(term)
            # Compare only nearby lexical context. Changes to punctuation and
            # whitespace cannot turn a replay into an independent observation.
            left = "".join(c for c in a.casefold() if c.isalnum())[-6:]
            right = "".join(c for c in b.casefold() if c.isalnum())[:6]
            context = left + "/" + right
            if len(left) + len(right) < 3:
                continue
            old = self._seen.get(term)
            if old and (old[0] > segment.start or old[1] == context):
                continue
            self._seen.pop(term, None)
            self._seen[term] = segment.end, context, old is not None
            if len(self._seen) > 64:
                del self._seen[next(iter(self._seen))]

    def candidates(self, segment: TranscribedSegment) -> tuple[TermCandidate, ...]:
        self._expire(segment.start)
        if not (self._explicit or self.dynamic_terms) or not _usable(segment):
            return ()
        words = segment.words
        spans: dict[int, tuple[tuple[int, int, str], ...]] = {}
        found = []
        coverage = Counter()
        for term in (*self._explicit, *self.dynamic_terms):
            if len(term) not in spans:
                spans[len(term)] = tuple(_spans(words, len(term)))
            for i, j, body in spans[len(term)]:
                if body.casefold() == term.casefold():
                    coverage.update(range(i, j))
                elif candidate := _proposal(words, term, term in self._explicit, i, j, body):
                    found.append(candidate)
                    coverage.update(range(i, j))
        # A single competing reading or an exact match vetoes the span.
        return tuple(c for c in found if all(coverage[k] == 1 for k in range(c.first, c.stop)))[:3]


def _distinctive(text: str) -> Iterator[str]:
    # Require a title, introduction or technical head. Arbitrary repeated
    # substrings of Chinese sentences are poor evidence for a proper name.
    for pattern in (_NAME, _INTRODUCTION, _TECHNICAL):
        for token in pattern.findall(text):
            if _HAN.fullmatch(token) and not _GENERIC.search(token) and len(set(token)) > 1:
                yield token
    for token in _LATIN.findall(text):
        if re.search(r"[a-z][A-Z]|[a-zA-Z][0-9]", token):
            yield token


def _time_match(old: TranscribedWord, new: TranscribedWord) -> bool:
    return (abs(old.start - new.start) <= .24
            and abs(old.end - new.end) <= .24
            and min(old.end, new.end) + .04 >= max(old.start, new.start))


def confirm_term(segment: TranscribedSegment, candidate: TermCandidate,
                 review: TranscribedSegment) -> TranscribedSegment | None:
    """Only a complete, time-matched reread can authorize a local spelling edit."""
    if not _usable(segment) or not _usable(review):
        return None
    words, heard = segment.words, review.words
    i, j = candidate.first, candidate.stop
    if not 0 < i < j < len(words):
        return None
    original = "".join(w.word for w in words[i:j])
    body = original.strip(_EDGE)
    if _proposal(words, candidate.term, candidate.explicit, i, j, body) != candidate:
        return None
    anchors = _anchors(words, i, j)
    hits = [(a, b) for a, b, text in _spans(heard, len(candidate.term))
            if text.casefold() == candidate.term.casefold()]
    if len(hits) != 1:
        return None
    a, b = hits[0]
    new = _anchors(heard, a, b)
    if (not new or len(anchors) != len(new)
            or not all(_key(x) == _key(y) and _time_match(x, y) for x, y in zip(anchors, new))
            or abs(heard[a].start - candidate.start) > .24
            or abs(heard[b - 1].end - candidate.end) > .24
            or min(candidate.end, heard[b - 1].end) - max(candidate.start, heard[a].start)
            < .5 * (candidate.end - candidate.start)):
        return None
    if _HAN.fullmatch(body):
        if b - a != j - i or not all(_time_match(x, y) for x, y in zip(words[i:j], heard[a:b])):
            return None
    # Replace characters in their original slots. Only spaces strictly within
    # a confirmed split identifier may disappear. Keep all outer whitespace.
    chars = iter(candidate.term)
    begin = original.index(body)
    cursor = 0
    updated = []
    for word in words[i:j]:
        value = ""
        for c in word.word:
            if begin <= cursor < begin + len(body):
                value += next(chars) if c != " " else ""
            else:
                value += c
            cursor += 1
        updated.append(replace(word, word=value))
    result = words[:i] + tuple(updated) + words[j:]
    text = segment.text
    prefix = text[:len(text) - len(text.lstrip())]
    suffix = text[len(text.rstrip()):]
    return replace(segment, words=result, text=prefix + "".join(w.word for w in result).strip() + suffix)
