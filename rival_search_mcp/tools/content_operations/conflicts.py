"""The `find_conflicts` operation: disagreements between several pages."""

from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult

from rival_search_mcp.core.conflict import ConflictReport, find_conflicts
from rival_search_mcp.core.content.extractors import UnifiedContentExtractor
from rival_search_mcp.core.fetch.public_fetch import FetchFailed, ResponseTooLarge
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import SOURCE_TIMEOUT_SECONDS
from rival_search_mcp.utils.deadline import run_with_deadline

from .fetching import browser_page, plain_page
from .report import report_result

# Capped per source so the detector is not drowned in noise.
_SOURCE_CHARS = 8_000


async def compare_sources(urls: list[str], claim: str | None) -> ToolResult:
    """Read `urls` and report where they disagree, naming any that could not
    be read. Needs at least two readable sources."""
    texts, unread = await _read_sources(urls)
    readable = len(urls) - len(unread)
    if readable < 2:
        missing = "; ".join(f"{u['url']}: {u['reason']}" for u in unread)
        raise ToolError(
            f"find_conflicts needs at least two readable sources and got {readable}. "
            f"Not read: {missing}. Replace those URLs and call again."
        )

    # Unread sources stay in the list as empty strings, so that the indices in
    # the report are positions in `urls`.
    report = find_conflicts(texts, claim=claim)
    payload = _conflict_payload(urls, claim, report, unread)
    shown = {**payload, "unread_sources": [f"{u['url']}: {u['reason']}" for u in unread]}
    return report_result(payload, shown=shown)


async def _read_sources(urls: list[str]) -> tuple[list[str], list[dict[str, str]]]:
    """The text of each URL in order, and {url, reason} for each one not read."""
    extractor = UnifiedContentExtractor()
    # They start together, so the shared deadline is each URL's own limit.
    tasks = await run_with_deadline(
        [_source_text(url, extractor) for url in urls], SOURCE_TIMEOUT_SECONDS
    )
    outcomes = [
        ("", f"timed out after {SOURCE_TIMEOUT_SECONDS}s") if task.cancelled() else task.result()
        for task in tasks
    ]
    unread = [{"url": u, "reason": reason} for u, (_, reason) in zip(urls, outcomes) if reason]
    return [text for text, _ in outcomes], unread


async def _source_text(url: str, extractor: UnifiedContentExtractor) -> tuple[str, str]:
    """(text, "") for a page that was read, ("", reason) for one that was not.

    A browser fingerprint first, then a plain client for the sites that refuse
    the former.
    """
    try:
        try:
            html = await browser_page(url, timeout=SOURCE_TIMEOUT_SECONDS)
        except ResponseTooLarge:
            raise
        except FetchFailed:
            html = await plain_page(
                url, timeout=SOURCE_TIMEOUT_SECONDS, user_agent="rivalsearchmcp/1.0"
            )
    except FetchFailed as e:
        logger.warning("find_conflicts fetch failed for %s: %s", url, e)
        return "", str(e)
    text = extractor.extract(html)[:_SOURCE_CHARS]
    return (text, "") if text else ("", "no readable text on the page")


def _conflict_payload(
    urls: list[str],
    claim: str | None,
    report: ConflictReport,
    unread: list[dict[str, str]],
) -> dict[str, Any]:
    findings = [
        f"[{c.type.value}] {c.topic} — "
        f"{c.value_a} (src {c.source_a_index}) vs "
        f"{c.value_b} (src {c.source_b_index}) — confidence {c.confidence:.0%}"
        for c in report.conflicts
    ]
    detected = len(report.conflicts) + report.omitted_count
    summary = (
        f"{detected} disagreement(s) detected "
        f"across {len(urls) - len(unread)} of {len(urls)} sources. "
        f"{len(report.agreements)} agreement record(s)."
    )
    if report.omitted_count:
        summary += (
            f" Only {len(report.conflicts)} are listed; {report.omitted_count} more are omitted."
        )
    return {
        "topic": (
            f"Conflict Analysis ({len(urls)} sources)" + (f" — claim: {claim!r}" if claim else "")
        ),
        "summary": summary,
        "key_findings": findings or ["No conflicts detected across the provided sources."],
        "sources": [{"title": url, "url": url} for url in urls],
        "unread_sources": unread,
        "conflicts": [c.as_dict() for c in report.conflicts],
        "agreements": report.agreements,
        "omitted_count": report.omitted_count,
        "status": "success",
    }
