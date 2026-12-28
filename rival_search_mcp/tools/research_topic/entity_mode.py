"""`research_topic` in entity mode: one profile from web, news, GitHub, social
and academic sources."""

from collections.abc import Awaitable
from typing import Any

from fastmcp.exceptions import ToolError

from rival_search_mcp.core.github_api.search import GitHubSearch
from rival_search_mcp.core.news.aggregator import NEWS_SOURCES, NewsAggregator
from rival_search_mcp.core.quality import assess_results, summarize_quality
from rival_search_mcp.core.scientific.search.orchestrator import AcademicSearchOrchestrator
from rival_search_mcp.core.scientific.sources import SourceError
from rival_search_mcp.core.search.core.multi_engines import SearchEngineError
from rival_search_mcp.core.social.bluesky import BlueskySearch
from rival_search_mcp.core.social.errors import SourceFailed, failure_reason
from rival_search_mcp.core.social.hackernews import HackerNewsSearch
from rival_search_mcp.core.social.stackoverflow import StackOverflowSearch
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import WORK_BUDGET_SECONDS
from rival_search_mcp.tools.multi_search import MultiSearchOrchestrator
from rival_search_mcp.utils.deadline import run_with_deadline

_SECTION_TITLES = {
    "web": "🌐 Web Overview",
    "news": "📰 Recent News",
    "github": "🐙 Code & Community",
    "social": "💬 Community Sentiment",
    "academic": "🔬 Academic Footprint",
}
# Reddit is left out: it now answers from an archive, often too slowly.
_SOCIAL_SOURCES = ("hn", "so", "bsky")
# A bug in this server, which must not be listed as a source that was down.
_PROGRAMMING_ERRORS = (TypeError, AttributeError, KeyError, NameError)
_SHOWN_PER_SECTION = 5

Sections = dict[str, list[dict[str, Any]]]


async def run_entity_mode(entity: str, *, max_sources: int) -> str:
    """A profile of `entity`, listing the sources that could not be read.

    Raises ToolError when the sources gave nothing at all.
    """
    logger.info("Profiling entity: %s", entity)
    by_name = await _gather(entity, max_sources)
    sections, failures = _sections(by_name)
    if not any(sections.values()):
        raise ToolError(_nothing_message(entity, by_name, failures))

    for key in sections:
        sections[key] = assess_results(sections[key])[:max_sources]
    union = [item for items in sections.values() for item in items]
    confidence = summarize_quality(
        assess_results([{k: v for k, v in item.items() if k != "quality"} for item in union])
    )
    return _render(entity, sections, confidence, failures)


async def _gather(entity: str, max_sources: int) -> dict[str, Any]:
    """What each source answered, or the exception that says why it did not."""
    work = _fan_out(entity, max_sources)
    tasks = await run_with_deadline(work.values(), WORK_BUDGET_SECONDS)
    late = SourceFailed(f"not read in time ({WORK_BUDGET_SECONDS}s limit)")
    return {
        name: late if task.cancelled() else task.exception() or task.result()
        for name, task in zip(work, tasks)
    }


def _fan_out(entity: str, max_sources: int) -> dict[str, Awaitable[Any]]:
    return {
        "web": MultiSearchOrchestrator().search_all_engines(
            query=entity,
            num_results=max_sources,
            extract_content=False,
        ),
        "news": NewsAggregator().collect_news(
            query=entity, max_results=max_sources, time_range="month"
        ),
        "hn": HackerNewsSearch().search(query=entity, limit=max_sources),
        "so": StackOverflowSearch().search(query=entity, site="stackoverflow", limit=max_sources),
        "bsky": BlueskySearch().search(query=entity, limit=max_sources),
        "academic": AcademicSearchOrchestrator().search_academic_papers(
            query=entity,
            sources=["openalex", "crossref", "arxiv"],
            limit=max_sources,
        ),
        "github": GitHubSearch().search_repositories(query=entity, per_page=max_sources),
    }


def _reason(name: str, error: BaseException) -> str:
    """Why a source failed, in words safe to show the client. Re-raises what is
    not a source failing."""
    if not isinstance(error, Exception) or isinstance(error, _PROGRAMMING_ERRORS):
        raise error
    # These carry messages written for the client.
    if isinstance(error, (SourceFailed, SourceError, ToolError, SearchEngineError)):
        return str(error)
    reason = failure_reason(error)
    logger.warning("entity source %s failed: %s", name, reason, exc_info=error)
    return reason


def _sections(by_name: dict[str, Any]) -> tuple[Sections, dict[str, str]]:
    """The results of every source grouped by report section, and why each
    failed source failed."""
    sections: Sections = {key: [] for key in _SECTION_TITLES}
    failures: dict[str, str] = {}
    for name, outcome in by_name.items():
        if isinstance(outcome, BaseException):
            failures[name] = _reason(name, outcome)
        elif name == "web":
            for engine in outcome["results"].values():
                sections["web"].extend(engine["results"])
            for failed in outcome["failed_sources"]:
                failures[f"web/{failed['source']}"] = failed["reason"]
        elif name == "news":
            sections["news"], failed_news = outcome
            for failed in failed_news:
                failures[f"news/{failed['source']}"] = failed["reason"]
        elif name in _SOCIAL_SOURCES:
            for item in outcome:
                if "text" in item and "title" not in item:
                    item["title"] = item["text"][:120]
                sections["social"].append(item)
        else:
            sections[name] = list(outcome)
    return sections, failures


def _all_failed(name: str, outcome: Any) -> bool:
    """Whether a source could not be read at all."""
    if isinstance(outcome, BaseException):
        return True
    if name == "web":
        return len(outcome["failed_sources"]) == len(outcome["results"])
    if name == "news":
        return len(outcome[1]) == len(NEWS_SOURCES)
    return False


def _nothing_message(entity: str, by_name: dict[str, Any], failures: dict[str, str]) -> str:
    reasons = "; ".join(f"{name}: {reason}" for name, reason in failures.items())
    if all(_all_failed(name, outcome) for name, outcome in by_name.items()):
        return (
            f"research_topic could not profile {entity!r}: every source failed ({reasons}). "
            "Wait a few minutes and try again."
        )
    message = f"research_topic found nothing about {entity!r}."
    if failures:
        message += f" Sources that could not be read: {reasons}."
    return message + " Check the spelling or use a broader name."


def _render(
    entity: str, sections: Sections, confidence: dict[str, Any], failures: dict[str, str]
) -> str:
    badge = {"high": "🟢", "medium": "🟡", "low": "🔴", "none": "⚪"}.get(
        confidence["confidence"], "⚪"
    )
    md = (
        f"# 🗺️ Entity Profile: *{entity}*\n\n"
        f"**{badge} Confidence:** {confidence['confidence']} · "
        f"mean quality {confidence['mean_score']}/100 · "
        f"{confidence['independent_domains']} independent sources across "
        f"{confidence['result_count']} results\n\n---\n\n"
    )
    for key, title in _SECTION_TITLES.items():
        items = sections[key]
        if not items:
            continue
        md += f"## {title}\n\n"
        md += "".join(_render_item(i, item) for i, item in enumerate(items[:_SHOWN_PER_SECTION], 1))

    if failures:
        md += "## ⚠️ Source Notes\n\n"
        md += "".join(f"- **{name}**: {reason}\n" for name, reason in failures.items())
        md += "\n"
    return md


def _render_item(number: int, item: dict[str, Any]) -> str:
    heading = item.get("title") or item.get("name") or item.get("text", "")[:80]
    md = f"### {number}. {heading}\n\n"
    quality = item.get("quality") or {}
    if quality:
        md += f"**Quality:** {quality.get('score', 0)}/100 ({quality.get('tier', '?')})"
        corroboration = (quality.get("signals") or {}).get("corroboration")
        if corroboration:
            md += f" · corroborated by {corroboration} other sources"
        md += "\n\n"
    if item.get("description"):
        md += f"{item['description'][:300]}\n\n"
    url = item.get("url") or item.get("link")
    if url:
        md += f"[🔗 Source]({url})\n\n"
    return md + "---\n\n"
