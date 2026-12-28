"""
Per-URL source-quality scoring.

Four composable signals, combined into a single 0-100 score plus a
coarse tier label that's easy for downstream agents/humans to act on:

  domain_tier   "primary" (gov, edu, standards bodies), "reference"
                (Wikipedia, MDN, RFCs, OA preprint servers), "news"
                (established outlets), "community" (SO, HN, Reddit,
                Lobste.rs), "vendor" (company blogs), "aggregator"
                (listicles, SEO farms), "unknown"

  freshness     How recent the page is, from the publication, update or
                creation date in the result metadata (ISO, RFC 822, epoch
                seconds or a bare year), or None.

  corroboration How many *other independent domains* in the same
                result set point to the same fact (based on
                title overlap and shared DOIs).

A result whose `url` is an aggregator's redirect carries the publisher's
address as `publisher_url`; the domain signals are judged on that.

  citations     Normalized citation count for academic sources,
                social score (HN points, Reddit upvotes) for
                community sources.

Each signal contributes to the final score with weights tuned for
research workflows (primary > corroborated > fresh > cited). The
tier is the single most useful one-line summary.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse


class DomainTier(StrEnum):
    """Coarse trust tier. Ordered roughly by default weight."""

    PRIMARY = "primary"
    REFERENCE = "reference"
    ACADEMIC = "academic"
    NEWS = "news"
    COMMUNITY = "community"
    VENDOR = "vendor"
    AGGREGATOR = "aggregator"
    UNKNOWN = "unknown"


# ---------------------------------------------------------------------------
# Domain classification
# ---------------------------------------------------------------------------

# Suffix match on the registered domain (not the FQDN). Kept small and hand-
# curated -- sprawling allowlists go stale fast.
_PRIMARY_SUFFIXES = (
    ".gov",
    ".gov.uk",
    ".europa.eu",
    ".who.int",
    ".un.org",
    ".nist.gov",
    ".nih.gov",
    ".cdc.gov",
    ".ec.europa.eu",
    ".bls.gov",
    ".fda.gov",
    ".sec.gov",
    ".nasa.gov",
)
_ACADEMIC_SUFFIXES = (".edu", ".ac.uk", ".ac.jp", ".edu.au")

_REFERENCE_DOMAINS: set[str] = {
    "wikipedia.org",
    "developer.mozilla.org",
    "docs.python.org",
    "rfc-editor.org",
    "w3.org",
    "ietf.org",
    "arxiv.org",
    "biorxiv.org",
    "medrxiv.org",
    "openalex.org",
    "doi.org",
    "europepmc.org",
    "pubmed.ncbi.nlm.nih.gov",
    "ncbi.nlm.nih.gov",
    "crossref.org",
    "semanticscholar.org",
    "zenodo.org",
    "dataverse.harvard.edu",
}
_NEWS_DOMAINS: set[str] = {
    "nytimes.com",
    "washingtonpost.com",
    "theguardian.com",
    "bbc.com",
    "bbc.co.uk",
    "reuters.com",
    "apnews.com",
    "bloomberg.com",
    "ft.com",
    "wsj.com",
    "economist.com",
    "nature.com",
    "science.org",
    "sciencemag.org",
    "arstechnica.com",
    "wired.com",
    "theverge.com",
    "techcrunch.com",
    "forbes.com",
    "cnbc.com",
    "npr.org",
    "propublica.org",
}
_COMMUNITY_DOMAINS: set[str] = {
    "stackoverflow.com",
    "serverfault.com",
    "superuser.com",
    "askubuntu.com",
    "news.ycombinator.com",
    "reddit.com",
    "old.reddit.com",
    "lobste.rs",
    "dev.to",
    "medium.com",
    "bsky.app",
    "lemmy.world",
    "lemmy.ml",
    "stackexchange.com",
    "hackaday.com",
}

# Classic content-farm / SEO-only domains we down-weight. Only obvious
# cases -- being in this list costs points, so we keep it conservative.
_AGGREGATOR_DOMAINS: set[str] = {
    "pinterest.com",
    "quora.com",
    "buzzfeed.com",
    "dailymail.co.uk",
    "tomsguide.com",
    "makeuseof.com",
    "howtogeek.com",
    "lifewire.com",
    "yourstory.com",
    "medium.freecodecamp.org",
}


def _registered_domain(host: str) -> str:
    """Best-effort 'eTLD+1' without dragging in `tldextract`.

    Handles the common cases we care about: two-label ccTLDs (.co.uk,
    .com.au, .ac.uk) and generic TLDs. Falls back to last two labels.
    """
    host = (host or "").lower().strip()
    host = host.removeprefix("www.")
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    # Known three-label ccTLD patterns
    if parts[-2] in {"co", "ac", "com", "org", "gov", "net", "edu"} and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _checked_host(url: str) -> str:
    """The URL's host name, or "" when it has none. Raises ValueError."""
    return urlparse(url).hostname or ""


def _host(url: str) -> str:
    """The URL's host name, or "" when it has none or cannot be parsed."""
    try:
        return _checked_host(url)
    except ValueError:  # e.g. a malformed IPv6 host in a link from a source
        return ""


def _source_url(result: dict[str, Any]) -> str:
    """The address that says who published a result."""
    return result.get("publisher_url") or result.get("url") or ""


# Checked in this order against the host and its registered domain.
_TIER_DOMAINS = (
    (DomainTier.REFERENCE, _REFERENCE_DOMAINS),
    (DomainTier.NEWS, _NEWS_DOMAINS),
    (DomainTier.COMMUNITY, _COMMUNITY_DOMAINS),
    (DomainTier.AGGREGATOR, _AGGREGATOR_DOMAINS),
)


def classify_domain(url: str) -> DomainTier:
    """Return the tier for the registered domain of `url`."""
    host = _host(url)
    if not host:
        return DomainTier.UNKNOWN

    # Suffix checks (government / academic). The bare suffix counts too:
    # who.int itself, not just *.who.int.
    if host.endswith(_PRIMARY_SUFFIXES) or f".{host}" in _PRIMARY_SUFFIXES:
        return DomainTier.PRIMARY
    if host.endswith(_ACADEMIC_SUFFIXES):
        return DomainTier.ACADEMIC

    reg = _registered_domain(host)
    for tier, domains in _TIER_DOMAINS:
        if reg in domains or host in domains:
            return tier

    # Vendor heuristic: subdomain contains "blog" or "docs", or domain
    # is a .com whose host starts with something product-like. Left as
    # UNKNOWN for now to avoid false positives.
    return DomainTier.UNKNOWN


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------

_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# RSS feeds: "Sat, 26 Dec 2026 10:00:00 GMT".
_RFC822_RE = re.compile(r"^(?:[A-Za-z]{3},\s*)?\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\s")
_YEAR_RE = re.compile(r"(19|20)\d{2}")
# Numbers above this are epoch seconds (2001 onwards), not years.
_SMALLEST_EPOCH = 1e9
# Full freshness up to the first age, then a straight decline to the floor.
_FRESH_DAYS = 90
_STALE_DAYS = 730
_STALE_SCORE = 0.1


def _date_from_number(value: float) -> datetime | None:
    """Epoch seconds or a bare year."""
    if value > _SMALLEST_EPOCH:
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (ValueError, OSError, OverflowError):  # beyond the calendar
            return None
    if 1900 < value < 2200:
        return datetime(int(value), 1, 1, tzinfo=UTC)
    return None


def _date_from_rfc822(text: str) -> datetime | None:
    if not _RFC822_RE.match(text):
        return None
    parsed = parsedate_to_datetime(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _date_from_iso(text: str) -> datetime | None:
    found = _ISO_RE.search(text)
    return datetime.fromisoformat(found.group(0) + "T00:00:00+00:00") if found else None


def _date_from_year(text: str) -> datetime | None:
    found = _YEAR_RE.search(text)
    return datetime(int(found.group(0)), 1, 1, tzinfo=UTC) if found else None


# Tried in this order: the most precise reading of a string wins.
_TEXT_DATE_READERS = (_date_from_rfc822, _date_from_iso, _date_from_year)


def _parse_date(value: Any) -> datetime | None:
    """Best-effort: a date string or epoch number -> aware datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return _date_from_number(value)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value).strip()
    for read in _TEXT_DATE_READERS:
        try:
            parsed = read(text)
        except (TypeError, ValueError):  # shaped like a date but is not one
            continue
        if parsed:
            return parsed
    return None


def _freshness_score(published: datetime | None) -> float | None:
    """Return 0..1, or None if we can't tell. Linear decay over ~2 years."""
    if published is None:
        return None
    now = datetime.now(tz=UTC)
    days = max(0, (now - published).days)
    if days <= _FRESH_DAYS:
        return 1.0
    if days >= _STALE_DAYS:
        return _STALE_SCORE
    return max(_STALE_SCORE, 1.0 - (days - _FRESH_DAYS) / (_STALE_DAYS - _FRESH_DAYS))


# ---------------------------------------------------------------------------
# Citation / popularity normalization
# ---------------------------------------------------------------------------


def _citation_score(result: dict[str, Any]) -> float | None:
    """Normalize citation/score signals to 0..1, or None."""
    # Academic
    for k in ("citationCount", "citation_count", "cited_by_count", "is-referenced-by-count"):
        v = result.get(k)
        if isinstance(v, (int, float)) and v >= 0:
            # log-scaled: 0 -> 0, 10 -> 0.23, 100 -> 0.45, 1000 -> 0.68, 10000 -> 0.91
            return min(0.95, math.log10(max(1.0, float(v))) / 4.4)
    # Social
    for k in ("score", "points", "upvotes", "public_reactions_count", "like_count"):
        v = result.get(k)
        if isinstance(v, (int, float)) and v >= 0:
            return min(0.8, math.log10(max(1.0, float(v))) / 3.5)
    return None


# ---------------------------------------------------------------------------
# Corroboration across a result set
# ---------------------------------------------------------------------------

# Tokens are 4+ characters, so only longer filler words need listing.
_TITLE_STOP = {
    "about",
    "after",
    "from",
    "have",
    "into",
    "more",
    "over",
    "than",
    "that",
    "this",
    "what",
    "when",
    "will",
    "with",
    "your",
}
# Fewer shared words than this is a shared subject, not a shared story.
_MIN_SHARED_TITLE_WORDS = 3


def _title_tokens(title: str) -> set[str]:
    toks = re.findall(r"[a-z0-9]{4,}", (title or "").lower())
    return {t for t in toks if t not in _TITLE_STOP}


def _corroboration_map(results: list[dict[str, Any]], hosts: list[str]) -> dict[int, int]:
    """For each result index, count *independent other domains* that share
    a DOI, or at least three significant title words making up half or more
    of the shorter title. Returns index -> corroborating-domain count."""
    tokens = [_title_tokens(r.get("title", "")) for r in results]
    domains = [_registered_domain(host) for host in hosts]
    dois = [(r.get("doi") or "").lower().strip() for r in results]

    out: dict[int, int] = {}
    for i, tok_i in enumerate(tokens):
        if not domains[i]:
            out[i] = 0
            continue  # independence cannot be established without a domain
        supporting: set[str] = set()
        for j, tok_j in enumerate(tokens):
            if i == j:
                continue
            if not domains[j] or domains[j] == domains[i]:
                continue  # unknown or same domain doesn't count as independent
            if dois[i] and dois[i] == dois[j]:
                supporting.add(domains[j])
                continue
            shared = len(tok_i & tok_j)
            if shared >= _MIN_SHARED_TITLE_WORDS and shared >= min(len(tok_i), len(tok_j)) / 2:
                supporting.add(domains[j])
        out[i] = len(supporting)
    return out


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclass
class QualityScore:
    """A transparent 0-100 score with the four contributing signals."""

    score: int
    tier: DomainTier
    signals: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """The form attached to a result."""
        return {
            "score": self.score,
            "tier": self.tier.value,
            "signals": self.signals,
        }


_TIER_BASE = {
    DomainTier.PRIMARY: 80,
    DomainTier.REFERENCE: 75,
    DomainTier.ACADEMIC: 75,
    DomainTier.NEWS: 60,
    DomainTier.COMMUNITY: 50,
    DomainTier.VENDOR: 45,
    DomainTier.UNKNOWN: 40,
    DomainTier.AGGREGATOR: 25,
}


# More corroborating domains than this add nothing to a score.
_MAX_CORROBORATING = 4
# The least a result set needs for each confidence level:
# (mean score, independent domains).
_HIGH_CONFIDENCE = (65, 3)
_MEDIUM_CONFIDENCE = (50, 2)


def score_url(
    url: str,
    result: dict[str, Any] | None = None,
    *,
    corroboration: int = 0,
) -> QualityScore:
    """Score a single URL with optional metadata and corroboration count."""
    result = result or {}
    tier = classify_domain(url)
    base = _TIER_BASE.get(tier, 40)

    published = _parse_date(
        result.get("published")
        or result.get("published_at")
        or result.get("publication_date")
        or result.get("date")
        or result.get("updated_at")
        or result.get("created_at")
        or result.get("created_utc")
        or result.get("creation_date")
        or result.get("year")
    )
    fresh = _freshness_score(published)
    cites = _citation_score(result)

    # Composite: tier base (0-80), freshness (+/-10), citations (+/-8),
    # corroboration (+/-12). Clamped to [0, 100].
    score = float(base)
    if fresh is not None:
        score += (fresh - 0.5) * 20  # fresh=1.0 -> +10, fresh=0.0 -> -10
    if cites is not None:
        score += cites * 16 - 4  # cites=0 -> -4, cites=0.5 -> +4, cites=1 -> +12
    score += min(corroboration, _MAX_CORROBORATING) * 3  # up to +12

    score = int(max(0, min(100, round(score))))

    return QualityScore(
        score=score,
        tier=tier,
        signals={
            "freshness": round(fresh, 2) if fresh is not None else None,
            "citations": round(cites, 2) if cites is not None else None,
            "corroboration": corroboration,
            "published": published.isoformat() if published else None,
        },
    )


def assess_results(
    results: list[dict[str, Any]], *, skip_bad_urls: bool = False
) -> list[dict[str, Any]]:
    """Attach a `quality` block to each result, computed with cross-result
    corroboration. Returns a **new** list; the originals are not mutated.

    Raises ValueError for a URL that cannot be parsed, so that a URL the
    caller typed is reported. With `skip_bad_urls`, for results that came from
    search sources, such a result is scored as having no domain instead: one
    bad link must not lose the others.
    """
    if not results:
        return results
    host_of = _host if skip_bad_urls else _checked_host
    corr = _corroboration_map(results, [host_of(_source_url(r)) for r in results])
    out: list[dict[str, Any]] = []
    for i, r in enumerate(results):
        q = score_url(_source_url(r), r, corroboration=corr.get(i, 0))
        new = dict(r)
        new["quality"] = q.as_dict()
        out.append(new)
    return out


def summarize_quality(results: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Roll up a result set into an aggregate confidence summary."""
    results = list(results)
    if not results:
        return {
            "result_count": 0,
            "mean_score": 0,
            "independent_domains": 0,
            "tier_distribution": {},
            "confidence": "none",
        }

    scores = []
    tiers: dict[str, int] = {}
    domains: set[str] = set()
    for r in results:
        q = (r.get("quality") or {}) if isinstance(r, dict) else {}
        if "score" in q:
            scores.append(q["score"])
            tiers[q["tier"]] = tiers.get(q["tier"], 0) + 1
        domains.add(_registered_domain(_host(_source_url(r))))

    mean = int(sum(scores) / len(scores)) if scores else 0
    n_domains = len([d for d in domains if d])
    confidence = "low"
    for level, (min_mean, min_domains) in (
        ("high", _HIGH_CONFIDENCE),
        ("medium", _MEDIUM_CONFIDENCE),
    ):
        if mean >= min_mean and n_domains >= min_domains:
            confidence = level
            break
    return {
        "result_count": len(results),
        "mean_score": mean,
        "independent_domains": n_domains,
        "tier_distribution": tiers,
        "confidence": confidence,
    }
