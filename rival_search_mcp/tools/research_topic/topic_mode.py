"""`research_topic` in topic mode: search, read the pages, rank sentences."""

import math
import re
from itertools import zip_longest
from typing import Any

from fastmcp.exceptions import ToolError

from rival_search_mcp.core.fetch.public_fetch import BlockedDestination
from rival_search_mcp.core.quality import assess_results, summarize_quality
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import SOURCE_TIMEOUT_SECONDS
from rival_search_mcp.tools.multi_search import MultiSearchOrchestrator
from rival_search_mcp.utils.deadline import run_with_deadline
from rival_search_mcp.utils.markdown_formatter import format_research_analysis_markdown
from rival_search_mcp.utils.scrapling_client import fetch_text


async def run_topic_mode(
    topic: str,
    *,
    sources: list[str] | None,
    max_sources: int,
    include_analysis: bool,
) -> str:
    """A report on `topic` from `sources`, or from a web search for it.

    Raises ToolError when the search fails or no source can be read.
    """
    logger.info("Starting comprehensive research on: %s", topic)
    urls = sources or await _search(topic, max_sources)
    # The search and the reads each get one source's time, well inside the
    # tool's budget. The reads start together, so this is each page's own limit.
    tasks = await run_with_deadline([_read_source(u) for u in urls], SOURCE_TIMEOUT_SECONDS)
    late = (None, f"not read in time ({SOURCE_TIMEOUT_SECONDS}s limit)")
    outcomes = [late if task.cancelled() else task.result() for task in tasks]
    researched = [document for document, _ in outcomes if document]
    unread = [f"{url}: {reason}" for url, (_, reason) in zip(urls, outcomes) if reason]
    if not researched:
        raise ToolError(
            f"research_topic could not read any source. {'; '.join(unread)}. "
            "Pass other URLs in `sources`, or try again later."
        )

    key_findings = _key_findings(topic, researched) if include_analysis else []
    scored = assess_results(researched)
    confidence = summarize_quality(scored)
    return format_research_analysis_markdown(
        {
            "topic": topic,
            "summary": (
                f"Research on '{topic}': {len(scored)} sources, "
                f"{len(key_findings)} key findings. "
                f"Confidence {confidence['confidence']} "
                f"(mean {confidence['mean_score']}/100, "
                f"{confidence['independent_domains']} independent domains)."
            ),
            "key_findings": key_findings,
            "sources": scored,
            "unread_sources": unread,
            "confidence": confidence,
            "status": "success",
        },
        "Topic Research",
    )


async def _search(topic: str, max_sources: int) -> list[str]:
    """The pages to read, from every web engine that answered.

    Each engine has its own deadline and one failing does not fail the step:
    from some networks only one of them answers at all.
    """
    found = await MultiSearchOrchestrator().search_all_engines(
        query=topic, num_results=max_sources
    )
    urls = _top_urls(found["results"], max_sources)
    if urls:
        return urls

    failed = found["failed_sources"]
    reasons = "; ".join(f"{f['source']}: {f['reason']}" for f in failed)
    if len(failed) == len(found["results"]):
        raise ToolError(
            f"research_topic: the search step failed, no engine could answer ({reasons}). "
            "Pass `sources` with URLs to research them directly, or try again later."
        )
    message = f"research_topic: the search step found nothing for {topic!r}."
    if failed:
        message += f" Engines that could not answer: {reasons}."
    raise ToolError(message + " Use a broader topic, or pass `sources` with URLs.")


def _top_urls(engines: dict[str, dict[str, Any]], limit: int) -> list[str]:
    """The first `limit` distinct URLs, taken rank by rank across the engines
    so that the pages read are not all one engine's."""
    ranked = [[r["url"] for r in engine["results"] if r.get("url")] for engine in engines.values()]
    seen: set[str] = set()
    urls = []
    for same_rank in zip_longest(*ranked):
        for url in same_rank:
            if url and url.lower().strip() not in seen:
                seen.add(url.lower().strip())
                urls.append(url)
    return urls[:limit]


async def _read_source(url: str) -> tuple[dict[str, Any] | None, str]:
    """(document, "") for a page that was read, (None, reason) otherwise."""
    try:
        text = await fetch_text(url)
    except BlockedDestination as e:
        return None, f"not fetched: {e}"
    if not text:
        return None, "no readable content (the request failed or the page has no text)"
    return {"url": url, "title": url, "content": text, "content_length": len(text)}, ""


def _key_findings(topic: str, documents: list[dict[str, Any]]) -> list[str]:
    """Up to three sentences of each document, favouring the topic's words."""
    query_tokens = {t.lower() for t in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", topic)}

    def rank(sentence: str) -> float:
        if len(sentence) < 40 or len(sentence) > 600:
            return 0.0
        lower = sentence.lower()
        hits = sum(1 for t in query_tokens if t in lower)
        return max(0.0, math.log10(len(sentence) + 1) - 1.5) * (1 + 0.5 * hits)

    findings: list[str] = []
    for document in documents:
        sentences = re.split(r"(?<=[.!?])\s+", document["content"])
        ranked = sorted(
            ((s.strip(), rank(s)) for s in sentences), key=lambda pair: pair[1], reverse=True
        )
        findings.extend(sentence for sentence, score in ranked[:3] if score > 0)
    return findings
