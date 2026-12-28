"""
The work behind web_search: three engines searched concurrently, their results
merged, scored and formatted.
"""

import asyncio
from datetime import datetime
from typing import Any

from fastmcp.exceptions import ToolError

from rival_search_mcp.core.quality import assess_results, summarize_quality
from rival_search_mcp.core.search.core.multi_engines import MultiSearchResult, SearchEngineError
from rival_search_mcp.core.search.engines.bing.bing_engine import BingSearchEngine
from rival_search_mcp.core.search.engines.duckduckgo.duckduckgo_engine import DuckDuckGoSearchEngine
from rival_search_mcp.core.search.engines.wikipedia.wikipedia_engine import WikipediaSearchEngine
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.utils.markdown_formatter import format_multi_search_markdown

SEARCH_CACHE_TTL_SECONDS = 1800


class MultiSearchOrchestrator:
    """Orchestrates concurrent searches across three engines."""

    def __init__(self):
        self.engines = {
            "duckduckgo": DuckDuckGoSearchEngine(),
            "bing": BingSearchEngine(),
            "wikipedia": WikipediaSearchEngine(),
        }

    async def search_all_engines(
        self,
        query: str,
        num_results: int = 10,
        extract_content: bool = False,
    ) -> dict[str, Any]:
        """
        Search across ALL engines concurrently with deduplication.

        All engines run simultaneously, results are combined and deduplicated by URL.

        Args:
            query: Search query
            num_results: Number of results per engine
            extract_content: Whether to read result pages for an excerpt

        Returns:
            `results` (one entry per engine), `merged_results` (unique by URL),
            `failed_sources` ({source, reason} per engine that could not answer)
            and `summary`.
        """
        logger.info(f"Starting concurrent search across {len(self.engines)} engines for: {query}")

        outcomes = await asyncio.gather(
            *[
                engine.search(
                    query=query,
                    num_results=num_results,
                    extract_content=extract_content,
                )
                for engine in self.engines.values()
            ],
            return_exceptions=True,
        )

        results = {}
        all_results = []
        failed_sources = []
        successful_engines = 0

        for engine_name, outcome in zip(self.engines, outcomes, strict=True):
            results[engine_name] = entry = _engine_entry(engine_name, outcome)
            if entry["status"] == "failed":
                failed_sources.append({"source": engine_name, "reason": entry["error"]})
            elif entry["status"] == "success":
                successful_engines += 1
                all_results.extend(outcome)

        merged_results = _unique_by_url(all_results)
        logger.info(
            "Deduplicated %d results to %d unique results", len(all_results), len(merged_results)
        )

        summary = {
            "query": query,
            "engines_searched": len(self.engines),
            "successful_engines": successful_engines,
            "failed_engines": len(failed_sources),
            "total_results": len(merged_results),
            "results_before_dedup": len(all_results),
            "extract_content": extract_content,
            "timestamp": datetime.now().isoformat(),
        }

        return {
            "summary": summary,
            "results": results,
            "merged_results": merged_results,
            "failed_sources": failed_sources,
        }


def _engine_entry(engine_name: str, outcome: Any) -> dict[str, Any]:
    """One engine's part of the report, from its results or what it raised."""
    entry: dict[str, Any] = {
        "count": 0,
        "results": [],
        "timestamp": datetime.now().isoformat(),
    }
    if isinstance(outcome, BaseException):
        if isinstance(outcome, SearchEngineError):
            reason = str(outcome)
            logger.warning("%s search failed: %s", engine_name, reason)
        else:
            reason = f"unexpected error ({type(outcome).__name__})"
            logger.error("%s search failed", engine_name, exc_info=outcome)
        entry.update(status="failed", error=reason)
    elif outcome:
        entry.update(
            status="success",
            count=len(outcome),
            results=[result.to_dict() for result in outcome],
        )
    else:
        entry["status"] = "no_results"
    return entry


def _unique_by_url(results: list[MultiSearchResult]) -> list[dict[str, Any]]:
    """The results with a URL not seen earlier in the list."""
    seen_urls = set()
    unique = []
    for result in results:
        url = result.url.lower().strip()
        if url not in seen_urls:
            seen_urls.add(url)
            unique.append(result.to_dict())
    return unique


# Built once because the engine objects can be reused. It keeps nothing from
# one search to the next, so it does not matter which instance serves a call.
_orchestrator = None


def get_orchestrator() -> MultiSearchOrchestrator:
    """Get or create the global orchestrator instance."""
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = MultiSearchOrchestrator()
    return _orchestrator


async def web_search(
    query: str,
    num_results: int = 10,
    extract_content: bool = False,
) -> str:
    """
    Web search across multiple engines with optional page excerpts and caching.

    Args:
        query: Search query to execute
        num_results: Number of results per engine (default: 10)
        extract_content: Whether to read result pages for an excerpt (default: False)

    Returns:
        Markdown search results from multiple engines

    Raises:
        ToolError: no engine returned a result.
    """
    from rival_search_mcp.core.cache.cache_manager import get_cache_manager

    cache_key = f"multi_search:{query}:{num_results}:{extract_content}"

    # The cache is per instance and short-lived: it saves work when the same
    # instance is asked the same thing again, and nothing depends on a hit.
    cache_manager = get_cache_manager()
    cached_result = await cache_manager.get(cache_key)

    if cached_result:
        return cached_result

    results = await get_orchestrator().search_all_engines(
        query=query,
        num_results=num_results,
        extract_content=extract_content,
    )

    merged = results["merged_results"]
    failed = results["failed_sources"]
    if not merged:
        raise ToolError(_nothing_found_message(query, len(results["results"]), failed))

    # The aggregate confidence is computed over the unique results only.
    for engine_data in results["results"].values():
        engine_data["results"] = assess_results(engine_data["results"], skip_bad_urls=True)
    results["merged_results"] = assess_results(merged, skip_bad_urls=True)
    results["summary"]["confidence"] = summarize_quality(results["merged_results"])

    formatted_results = format_multi_search_markdown(results)
    unread = sum(result["page_unread"] for result in results["merged_results"])
    if unread:
        formatted_results += (
            f"\n\n**{unread} of {len(merged)} result pages were not read in time**; "
            "those results have no excerpt."
        )

    # A partial answer is not cached: what was missing may arrive next time.
    if not failed and not unread:
        await cache_manager.set(cache_key, formatted_results, ttl_seconds=SEARCH_CACHE_TTL_SECONDS)

    return formatted_results


def _nothing_found_message(query: str, engine_count: int, failed: list) -> str:
    reasons = "; ".join(f"{f['source']}: {f['reason']}" for f in failed)
    if len(failed) == engine_count:
        return (
            f"web_search failed, no engine could answer ({reasons}). "
            "Wait a few minutes and retry, or use news_aggregation, github_search "
            "or scientific_research."
        )
    message = f"web_search found no results for {query!r}."
    if failed:
        message += f" Engines that could not answer: {reasons}."
    return message + " Try a shorter or broader query."
