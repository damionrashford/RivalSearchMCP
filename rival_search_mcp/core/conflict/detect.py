"""
Rule-based conflict detection across research sources.

The three kinds of disagreement worth surfacing deterministically:

1. Numeric   — two sources quote different numbers for the same
               referent (price, headcount, year, percentage, version).
               "OpenAI raised $10B" vs "OpenAI raised $6.6B" is the
               canonical case.

2. Date      — two sources disagree on when something happened.
               "Founded in 2015" vs "Founded in 2016".

3. Polarity  — two sources take opposing stances toward the same
               claim ("X is safe" vs "X is unsafe", "Y supports Z" vs
               "Y does not support Z").

Dates saying when a citation was read or a page was changed are left out of
the first two: two reference lists differ in them without disagreeing.

All three are extracted with regex + a small set of hand-tuned
heuristics; they're deliberately boring and auditable. The work and the
report are both bounded: see the MAX_* constants.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any

# Numbers (and, separately, dates) compared per source, in reading order. The
# comparison is pairwise, and the caller runs it on the event loop.
MAX_VALUES_PER_SOURCE = 50
# Conflicts in one report. The rest are only counted.
MAX_CONFLICTS = 10
_MAX_VALUE_CHARS = 40
_MAX_CLAIM_CHARS = 200
_MAX_CONTEXT_CHARS = 200
# Numbers this close (relative difference) are taken to agree.
_AGREEMENT_TOLERANCE = 0.05
# Two values are compared only if the text around them shares this many words.
_MIN_TOPIC_OVERLAP = 2
# How far into a source the polarity check looks: from the claim's subject to
# its verb, and from the verb to the rest of the claim.
_SUBJECT_WINDOW_CHARS = 150
_TAIL_WINDOW_CHARS = 100


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ConflictType(StrEnum):
    """The kind of disagreement."""

    NUMERIC = "numeric"
    DATE = "date"
    POLARITY = "polarity"


@dataclass
class Conflict:
    """One detected disagreement between two sources."""

    type: ConflictType
    topic: str
    source_a_index: int
    source_b_index: int
    value_a: str
    value_b: str
    context_a: str
    context_b: str
    # 0..1 confidence that this is a real conflict (not false positive)
    confidence: float = 0.5

    def as_dict(self) -> dict[str, Any]:
        """The form reported to the caller."""
        return {
            "type": self.type.value,
            "topic": self.topic,
            "source_a_index": self.source_a_index,
            "source_b_index": self.source_b_index,
            "value_a": self.value_a,
            "value_b": self.value_b,
            "context_a": self.context_a,
            "context_b": self.context_b,
            "confidence": round(self.confidence, 2),
        }


@dataclass
class ConflictReport:
    """Aggregate report across all pairs of sources."""

    claim: str | None
    source_count: int
    conflicts: list[Conflict] = field(default_factory=list)
    agreements: list[dict[str, Any]] = field(default_factory=list)
    # Conflicts that were found but left out of `conflicts` by MAX_CONFLICTS.
    omitted_count: int = 0


# ---------------------------------------------------------------------------
# Text preprocessing
# ---------------------------------------------------------------------------

_WHITESPACE_RE = re.compile(r"\s+")


def _normalize(text: str) -> str:
    """Collapse whitespace and strip."""
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", text).strip()


def _context_around(text: str, start: int, end: int, radius: int = 60) -> str:
    """Extract a window of `radius` chars on either side of a span."""
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    snippet = text[lo:hi]
    if lo > 0:
        snippet = "…" + snippet
    if hi < len(text):
        snippet = snippet + "…"
    return _clip(_normalize(snippet), _MAX_CONTEXT_CHARS)


# ---------------------------------------------------------------------------
# Numeric extraction
# ---------------------------------------------------------------------------

# Matches things like: $1.2B, 1,200, 45%, 3.14, 2 million, 5.5 kg, 100MB.
# We capture: (value, unit_or_scale)
_NUMBER_RE = re.compile(
    r"""
    (?P<prefix>\$|€|£|¥)?             # optional currency prefix
    (?P<value>\d{1,3}(?:,\d{3})+       # 1,234 style
              |\d+(?:\.\d+)?           # 3.14 / 42
    )
    \s?
    (?P<unit>
        %|percent|pc                  # percent
       |[KkMmBbTt](?![a-zA-Z])        # scale letter not followed by another letter (filter 'Kernel')
       |thousand|million|billion|trillion
       |[gG][bB]|[mM][bB]|[kK][bB]    # storage
       |[gG][hH][zZ]|[mM][hH][zZ]
       |kg|g\b|lb|lbs|oz
       |mph|kph|m/s
       |years?|yrs?|months?|days?|hours?|hrs?
       |people|users|employees|customers
    )?
    """,
    re.VERBOSE,
)


_SCALE_MULTIPLIERS = {
    "k": 1_000,
    "thousand": 1_000,
    "m": 1_000_000,
    "million": 1_000_000,
    "b": 1_000_000_000,
    "billion": 1_000_000_000,
    "t": 1_000_000_000_000,
    "trillion": 1_000_000_000_000,
}


def _parse_number(raw: str, unit: str) -> float | None:
    try:
        v = float(raw.replace(",", ""))
    except ValueError:
        return None
    m = _SCALE_MULTIPLIERS.get((unit or "").lower())
    if m:
        v *= m
    return v


def _unit_class(unit: str) -> str:
    """Coarse unit category so we only compare numbers in the same family."""
    u = (unit or "").lower()
    if u in {"%", "percent", "pc"}:
        return "percent"
    if u in {"k", "m", "b", "t", "thousand", "million", "billion", "trillion"}:
        return "count"
    if u in {"kg", "g", "lb", "lbs", "oz"}:
        return "mass"
    if u in {"gb", "mb", "kb"}:
        return "storage"
    if u in {"ghz", "mhz"}:
        return "frequency"
    if u in {
        "years",
        "year",
        "yrs",
        "yr",
        "months",
        "month",
        "days",
        "day",
        "hours",
        "hour",
        "hrs",
        "hr",
    }:
        return "duration"
    if u in {"people", "users", "employees", "customers"}:
        return "headcount"
    return "bare"


def _extract_numbers(text: str) -> list[tuple[float, str, str, int, int]]:
    """Return list of (value, unit_class, raw_text, start, end)."""
    out: list[tuple[float, str, str, int, int]] = []
    for m in _NUMBER_RE.finditer(text):
        raw_val = m.group("value")
        unit = m.group("unit") or ""
        val = _parse_number(raw_val, unit)
        if val is None:
            continue
        out.append((val, _unit_class(unit), m.group(0), m.start(), m.end()))
    return out


# ---------------------------------------------------------------------------
# Date extraction
# ---------------------------------------------------------------------------

_MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
_DATE_PATTERNS = [
    (re.compile(rf"({_MONTH})\s+(\d{{1,2}}),?\s+(\d{{4}})", re.IGNORECASE), "MDY"),
    (re.compile(rf"(\d{{1,2}})\s+({_MONTH}),?\s+(\d{{4}})", re.IGNORECASE), "DMY"),
    (re.compile(r"(\d{4})-(\d{2})-(\d{2})"), "ISO"),
    (re.compile(r"\b(19|20)\d{2}\b"), "YEAR"),
]
_MONTH_IDX = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


# Any of the ways a citation writes a date.
_CITED_DATE = (
    rf"(?:\d{{1,2}}\s+{_MONTH}\.?,?\s+\d{{4}}"
    rf"|{_MONTH}\.?\s+(?:\d{{1,2}},?\s+)?\d{{4}}"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}/\d{1,2}/\d{2,4})"
)
# A date about the citation or the page, not about its subject, with the words
# that mark it and any time of day after it. "Retrieved" and its like count
# when capitalised or in brackets: "was retrieved on 4 May" is an event.
_ACCESS_DATE_RE = re.compile(
    r"(?:"
    r"\b(?i:last\s+(?:updated|edited|modified|reviewed|accessed|checked)"
    r"|date\s+accessed|archived\s+from\s+the\s+original(?:\s*\([^)]{0,20}\))?)"
    r"|\b(?:Retrieved|Accessed|Archived)"
    r"|(?<=[(\[])(?i:retrieved|accessed|archived)"
    r")"
    r"(?:\s+(?i:on|at|date))?\s*[:,]?\s*"
    rf"(?i:{_CITED_DATE})"
    r"(?:,?\s+at\s+\d{1,2}:\d{2})?"
)


def _without_access_dates(text: str) -> str:
    """`text` with the dates of `_ACCESS_DATE_RE` blanked, its length unchanged."""
    return _ACCESS_DATE_RE.sub(lambda m: " " * len(m.group(0)), text)


def _date_from_match(m: re.Match, kind: str) -> tuple[date, str] | None:
    """The date and its precision for one match of a `_DATE_PATTERNS` entry,
    or None when the match is not a date."""
    if kind == "YEAR":
        year = int(m.group(0))
        return (date(year, 1, 1), "year") if 1900 <= year <= 2100 else None
    if kind == "ISO":
        return date.fromisoformat(m.group(0)), "full"
    month_group, day_group = (1, 2) if kind == "MDY" else (2, 1)
    month = _MONTH_IDX.get(m.group(month_group).lower())
    if not month:
        return None
    return date(int(m.group(3)), month, int(m.group(day_group))), "full"


def _extract_dates(text: str) -> list[tuple[date, str, int, int, str]]:
    """Return list of (date, raw_text, start, end, precision).

    precision is one of: "full" (year+month+day), "year" (year only).
    """
    found: list[tuple[date, str, int, int, str]] = []
    for pattern, kind in _DATE_PATTERNS:
        for m in pattern.finditer(text):
            try:
                parsed = _date_from_match(m, kind)
            except ValueError:  # an impossible date such as 2024-02-30
                continue
            if parsed:
                found.append((parsed[0], m.group(0), m.start(), m.end(), parsed[1]))
    return found


# ---------------------------------------------------------------------------
# Polarity detection
# ---------------------------------------------------------------------------

_NEGATION_TOKENS = {
    "not",
    "no",
    "never",
    "nothing",
    "neither",
    "nor",
    "none",
    "cannot",
    "can't",
    "won't",
    "isn't",
    "aren't",
    "wasn't",
    "weren't",
    "doesn't",
    "don't",
    "didn't",
    "hasn't",
    "haven't",
    "hadn't",
    "shouldn't",
    "wouldn't",
}


_WORD_RE = re.compile(r"[a-z']+")


def _has_negation_near(text: str, center_start: int, center_end: int, radius: int = 30) -> bool:
    lo = center_start - radius
    hi = center_end + radius
    # Words are matched on the whole text so the window cannot cut "casino"
    # down to "no".
    return any(
        m.group(0) in _NEGATION_TOKENS
        for m in _WORD_RE.finditer(text.lower())
        if m.end() > lo and m.start() < hi
    )


def _claim_polarity(text: str, claim: str) -> bool | None:
    """Return True if `claim` is supported, False if negated, None if absent.

    Strategy:
      1. Exact-substring match of the full claim -> supported unless a
         negation token sits within 30 chars on either side.
      2. Otherwise, split the claim into subject + tail on the first
         content word past "is/are/was/were/has/have". If the subject
         phrase appears followed by the verb and a tail word nearby AND a
         negation token sits between them, treat that as an opposing
         stance ("the vaccine is not safe" opposes "the vaccine is safe").
    """
    if not claim:
        return None
    text_lc = text.lower()
    claim_lc = claim.lower().strip()

    # Strategy 1: direct substring
    idx = text_lc.find(claim_lc)
    if idx != -1:
        return not _has_negation_near(text_lc, idx, idx + len(claim_lc))

    # Strategy 2: subject + predicate-tail, allowing inserted negation
    parts = re.split(r"\b(is|are|was|were|has|have|do|does|did)\b", claim_lc, maxsplit=1)
    if len(parts) < 3:
        return None
    subject = parts[0].strip()
    copula = parts[1]
    tail = parts[2].strip()
    # Find the subject in the source
    sub_idx = text_lc.find(subject)
    if sub_idx == -1:
        return None
    # The copula has to follow the subject closely, and the tail the copula.
    window_start = sub_idx + len(subject)
    window = text_lc[window_start : window_start + _SUBJECT_WINDOW_CHARS]
    copula_match = re.search(rf"\b{copula}\b", window)
    if not copula_match:
        return None
    copula_idx = copula_match.start() + window_start
    tail_in_window = text_lc[copula_idx : copula_idx + _TAIL_WINDOW_CHARS]
    tail_first_word = (tail.split() or [""])[0]
    if not tail_first_word:
        return None
    # A whole word: "unsafe" is not the tail "safe".
    tail_match = re.search(rf"(?<!\w){re.escape(tail_first_word)}(?!\w)", tail_in_window)
    if not tail_match:
        return None
    # Negation between copula and tail => opposing stance.
    between = tail_in_window[: tail_match.start()]
    return not any(word in _NEGATION_TOKENS for word in _WORD_RE.findall(between))


# ---------------------------------------------------------------------------
# Numeric conflict detection across sources
# ---------------------------------------------------------------------------

# Words that are almost always topical anchors when they appear near a number.
_TOPIC_WORDS_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-]{2,}")
_STOP = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "into",
    "about",
    "which",
    "than",
    "over",
    "under",
    "between",
    "been",
    "have",
    "their",
    "there",
    "these",
    "those",
    "each",
    "some",
    "more",
    "most",
    "least",
}


def _topic_signature(text: str, start: int, end: int, radius: int = 50) -> set:
    """Tokens near a number that act as a fuzzy 'topic' key."""
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    window = text[lo:hi]
    tokens = _TOPIC_WORDS_RE.findall(window.lower())
    return {t for t in tokens if len(t) > 3 and t not in _STOP}


def _relative_diff(a: float, b: float) -> float:
    """0 when equal, 1 when completely different."""
    if a == 0 and b == 0:
        return 0.0
    return abs(a - b) / max(abs(a), abs(b), 1e-9)


def _with_signatures(source: str, found: list, start: int) -> list:
    """The first MAX_VALUES_PER_SOURCE findings that have a topic, each paired
    with its signature. `start` is where a finding keeps its start offset."""
    signed = []
    for item in found:
        signature = _topic_signature(source, item[start], item[start + 1])
        if not signature:
            continue
        signed.append((item, signature))
        if len(signed) == MAX_VALUES_PER_SOURCE:
            break
    return signed


def _find_numeric_conflicts(sources: list[str]) -> list[Conflict]:
    extracted = [_with_signatures(s, _extract_numbers(s), start=3) for s in sources]
    conflicts: list[Conflict] = []

    for i, nums_i in enumerate(extracted):
        for j in range(i + 1, len(sources)):
            for (val_i, cls_i, raw_i, s_i, e_i), sig_i in nums_i:
                for (val_j, cls_j, raw_j, s_j, e_j), sig_j in extracted[j]:
                    if cls_i != cls_j:
                        continue
                    if _relative_diff(val_i, val_j) < _AGREEMENT_TOLERANCE:
                        continue  # essentially agrees
                    overlap = sig_i & sig_j
                    if len(overlap) < _MIN_TOPIC_OVERLAP:
                        continue  # not actually about the same thing
                    # Confidence scales with signature overlap + unit match.
                    conf = min(1.0, 0.5 + 0.1 * len(overlap))
                    conflicts.append(
                        Conflict(
                            type=ConflictType.NUMERIC,
                            topic=_clip(" ".join(sorted(overlap)[:5]), _MAX_CLAIM_CHARS),
                            source_a_index=i,
                            source_b_index=j,
                            value_a=_clip(raw_i, _MAX_VALUE_CHARS),
                            value_b=_clip(raw_j, _MAX_VALUE_CHARS),
                            context_a=_context_around(sources[i], s_i, e_i),
                            context_b=_context_around(sources[j], s_j, e_j),
                            confidence=conf,
                        )
                    )
    return conflicts


# ---------------------------------------------------------------------------
# Date conflict detection
# ---------------------------------------------------------------------------


def _find_date_conflicts(sources: list[str]) -> list[Conflict]:
    extracted = [_with_signatures(s, _extract_dates(s), start=2) for s in sources]
    conflicts: list[Conflict] = []

    for i, dates_i in enumerate(extracted):
        for j in range(i + 1, len(sources)):
            for (d_i, raw_i, s_i, e_i, prec_i), sig_i in dates_i:
                for (d_j, raw_j, s_j, e_j, prec_j), sig_j in extracted[j]:
                    # Only compare at the shared precision.
                    if prec_i == "year" or prec_j == "year":
                        if d_i.year == d_j.year:
                            continue
                    else:
                        if d_i == d_j:
                            continue
                    overlap = sig_i & sig_j
                    if len(overlap) < _MIN_TOPIC_OVERLAP:
                        continue
                    conflicts.append(
                        Conflict(
                            type=ConflictType.DATE,
                            topic=_clip(" ".join(sorted(overlap)[:5]), _MAX_CLAIM_CHARS),
                            source_a_index=i,
                            source_b_index=j,
                            value_a=raw_i,
                            value_b=raw_j,
                            context_a=_context_around(sources[i], s_i, e_i),
                            context_b=_context_around(sources[j], s_j, e_j),
                            confidence=min(1.0, 0.5 + 0.1 * len(overlap)),
                        )
                    )
    return conflicts


# ---------------------------------------------------------------------------
# Polarity conflict detection (requires a specific claim)
# ---------------------------------------------------------------------------


def _find_polarity_conflicts(sources: list[str], claim: str) -> list[Conflict]:
    polarities: list[tuple[int, bool]] = []
    for i, src in enumerate(sources):
        p = _claim_polarity(src, claim)
        if p is not None:
            polarities.append((i, p))

    conflicts: list[Conflict] = []
    for a, (i, pi) in enumerate(polarities):
        for j, pj in polarities[a + 1 :]:
            if pi != pj:
                conflicts.append(
                    Conflict(
                        type=ConflictType.POLARITY,
                        topic=_clip(claim, _MAX_CLAIM_CHARS),
                        source_a_index=i,
                        source_b_index=j,
                        value_a="supports" if pi else "contradicts",
                        value_b="supports" if pj else "contradicts",
                        context_a=_snippet_around_claim(sources[i], claim),
                        context_b=_snippet_around_claim(sources[j], claim),
                        confidence=0.7,
                    )
                )
    return conflicts


def _snippet_around_claim(text: str, claim: str) -> str:
    idx = text.lower().find(claim.lower())
    if idx == -1:
        return ""
    return _context_around(text, idx, idx + len(claim))


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def find_conflicts(
    sources: list[str],
    claim: str | None = None,
) -> ConflictReport:
    """Run every rule-based detector across a list of source snippets."""
    sources = [_normalize(s) for s in sources]
    # A date's day and year are numbers too, so both comparisons skip them.
    compared = [_without_access_dates(s) for s in sources]
    conflicts: list[Conflict] = []
    conflicts.extend(_find_numeric_conflicts(compared))
    conflicts.extend(_find_date_conflicts(compared))
    if claim:
        conflicts.extend(_find_polarity_conflicts(sources, claim))

    # Surface pairwise agreements when a claim was given -- useful signal
    # that sources concur rather than just that they don't disagree.
    agreements: list[dict[str, Any]] = []
    if claim:
        support_positions = [(i, _claim_polarity(s, claim)) for i, s in enumerate(sources)]
        supporters = [i for i, p in support_positions if p is True]
        shown_claim = _clip(claim, _MAX_CLAIM_CHARS)
        opponents = [i for i, p in support_positions if p is False]
        if len(supporters) >= 2:
            agreements.append(
                {"type": "supports_claim", "sources": supporters, "claim": shown_claim}
            )
        if len(opponents) >= 2:
            agreements.append({"type": "opposes_claim", "sources": opponents, "claim": shown_claim})

    # Disagreements about the caller's claim answer the question asked, so
    # they come first. Within each group, highest confidence first.
    conflicts.sort(key=lambda c: (c.type is not ConflictType.POLARITY, -c.confidence))

    return ConflictReport(
        claim=claim,
        source_count=len(sources),
        conflicts=conflicts[:MAX_CONFLICTS],
        agreements=agreements,
        omitted_count=max(0, len(conflicts) - MAX_CONFLICTS),
    )
