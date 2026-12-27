"""Fan-out shared by the academic and dataset orchestrators."""

import asyncio
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from itertools import chain, zip_longest
from typing import Any

import httpx

from rival_search_mcp.logging.logger import logger
from rival_search_mcp.utils.deadline import within_source_deadline


class SourceError(Exception):
    """A source could not answer. An empty list means it found nothing."""


# What parsing an answer of an unexpected shape raises.
_UNREADABLE_ERRORS = (ValueError, KeyError, TypeError, AttributeError, ET.ParseError)


def describe_failures(failed_sources: list[dict[str, str]]) -> str:
    """The failed sources and their reasons, as one line."""
    return "; ".join(f"{f['source']}: {f['reason']}" for f in failed_sources)


async def search_sources(
    providers: Mapping[str, Any], sources: list[str], query: str, limit: int
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, str]]]:
    """Query `sources` concurrently, each within its deadline.

    Returns the items of each source that answered, in the order asked, and
    a {source, reason} entry for each source that did not.
    """
    outcomes = await asyncio.gather(
        *[within_source_deadline(providers[source].search(query, limit)) for source in sources],
        return_exceptions=True,
    )

    answered: dict[str, list[dict[str, Any]]] = {}
    failed: list[dict[str, str]] = []
    for source, outcome in zip(sources, outcomes, strict=True):
        if not isinstance(outcome, BaseException):
            answered[source] = outcome
            continue
        if isinstance(outcome, SourceError):
            reason = str(outcome)
        elif isinstance(outcome, (TimeoutError, httpx.TimeoutException)):
            reason = "timed out"
        elif isinstance(outcome, httpx.HTTPError):
            reason = f"network error ({type(outcome).__name__})"
        elif isinstance(outcome, _UNREADABLE_ERRORS):
            reason = f"unreadable response ({type(outcome).__name__})"
        else:
            reason = f"unexpected error ({type(outcome).__name__})"
        logger.warning("%s search failed: %s", source, reason, exc_info=outcome)
        failed.append({"source": source, "reason": reason})
    return answered, failed


def interleave_by_title(
    by_source: Mapping[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Merge the sources round-robin, so that a later cut to `limit` keeps the
    best of every source, and drop repeated titles. Each source's own
    relevance order is kept."""
    seen = set()
    merged = []
    for item in chain.from_iterable(zip_longest(*by_source.values())):
        if item is None:
            continue
        title = (item.get("title") or "").strip().lower()
        if title and title not in seen:
            seen.add(title)
            merged.append(item)
    return merged
