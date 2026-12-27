"""
Social search tools for FastMCP server.

Searches Hacker News, Stack Overflow, Bluesky and Lobste.rs by default, and
Dev.to and an archive of Reddit when asked, without authentication.
"""

import asyncio
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from rival_search_mcp.core.quality import assess_results, summarize_quality
from rival_search_mcp.core.social import (
    BlueskySearch,
    DevToSearch,
    HackerNewsSearch,
    LobstersSearch,
    RedditSearch,
    StackOverflowSearch,
)
from rival_search_mcp.core.social.errors import SourceFailed, failure_reason
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import ARCHIVE_SOURCE_TIMEOUT_SECONDS, TOOL_TIMEOUT_SECONDS
from rival_search_mcp.utils.markdown_formatter import format_social_media_markdown

Platform = Literal[
    "reddit",
    "hackernews",
    "devto",
    "stackoverflow",
    "bluesky",
    "lobsters",
]


_DEFAULT_PLATFORMS: list[Platform] = ["hackernews", "stackoverflow", "bluesky", "lobsters"]

Query = Annotated[str, Field(description="What to search for", min_length=1, max_length=500)]
Platforms = Annotated[
    list[Platform] | None,
    Field(
        description="Platforms to search in parallel. Default: hackernews, "
        "stackoverflow, bluesky, lobsters. devto and reddit are searched only "
        f"when asked for; asking for reddit can add up to {ARCHIVE_SOURCE_TIMEOUT_SECONDS} seconds",
        min_length=1,
    ),
]
PerPlatform = Annotated[int, Field(description="Maximum results per platform", ge=1, le=50)]
PerPlatformOverride = Annotated[
    int,
    Field(
        description="When above 0, replaces max_results_per_platform (still per platform)",
        ge=0,
        le=50,
    ),
]
Subreddit = Annotated[
    str,
    Field(
        description="Subreddit to search, without 'r/'; 'all' does not restrict the "
        "search to one",
        max_length=50,
        pattern=r"^[A-Za-z0-9_]+$",
    ),
]
TimeFilter = Annotated[
    Literal["all", "day", "week", "month", "year"],
    Field(
        description="Filters Reddit's archive by post date; applies to Reddit only. "
        "The archive is weeks to months behind, so recent windows (day, week, month) "
        "usually return nothing"
    ),
]
StackSite = Annotated[
    str,
    Field(
        description="Stack Exchange site id (stackoverflow, serverfault, askubuntu, "
        "superuser, ...)",
        max_length=60,
        pattern=r"^[A-Za-z0-9.-]+$",
    ),
]


def _report(names: list[str], outputs: list[Any], limit: int) -> dict[str, Any]:
    """Each platform's scored results, or why it could not be searched.

    Raises ToolError when none could be searched.
    """
    results: dict[str, Any] = {}
    union: list[dict[str, Any]] = []
    failures: list[str] = []
    for name, output in zip(names, outputs, strict=True):
        if isinstance(output, BaseException):
            if not isinstance(output, SourceFailed):
                logger.error("%s failed unexpectedly", name, exc_info=output)
            reason = failure_reason(output)
            failures.append(f"{name}: {reason}")
            results[name] = {"status": "failed", "reason": reason, "count": 0, "results": []}
            continue
        items = assess_results(output[:limit], skip_bad_urls=True)
        union.extend(items)
        results[name] = {
            "status": "success" if items else "no_results",
            "count": len(items),
            "results": items,
        }

    if len(failures) == len(names):
        raise ToolError(
            "social_search could not search any requested platform. "
            + "; ".join(failures)
            + ". Try again later or choose other platforms."
        )
    if union:
        results["_confidence"] = summarize_quality(union)
    return results


def register_social_media_tools(mcp: FastMCP):
    """Register social search tools."""

    reddit_search = RedditSearch()
    hn_search = HackerNewsSearch()
    devto_search = DevToSearch()
    stackoverflow_search = StackOverflowSearch()
    bluesky_search = BlueskySearch()
    lobsters_search = LobstersSearch()

    @mcp.tool(
        annotations={
            "title": "Social Search",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )
    async def social_search(
        query: Query,
        platforms: Platforms = None,
        max_results_per_platform: PerPlatform = 10,
        max_results: PerPlatformOverride = 0,
        reddit_subreddit: Subreddit = "all",
        time_filter: TimeFilter = "all",
        stackoverflow_site: StackSite = "stackoverflow",
    ) -> str:
        """
        Search across social platforms and communities for discussions and content.

        Searched by default (no authentication required):
          - hackernews    Hacker News (Algolia-powered full-text search)
          - stackoverflow Stack Exchange (defaults to stackoverflow.com)
          - bluesky       Bluesky public posts (AT Protocol)
          - lobsters      Lobste.rs (HTML search)

        Searched only when asked for in `platforms`:
          - devto         Dev.to articles containing every word of the query
          - reddit        Reddit posts come from a public archive of Reddit
                          (PullPush), because Reddit does not serve
                          unauthenticated clients; the archive is typically
                          weeks to months behind, so this finds past
                          discussion, not current threads; scores and comment
                          counts are as recorded by the archive

        A platform that could not be searched is listed under "Source notes";
        the call fails when none of the requested platforms could be searched.
        """
        limit = max_results if max_results > 0 else max_results_per_platform
        names = list(dict.fromkeys(platforms or _DEFAULT_PLATFORMS))
        logger.info("Social search for: %s on %s", query, names)

        searches = {
            "reddit": lambda: reddit_search.search(
                query=query, subreddit=reddit_subreddit, limit=limit, time_filter=time_filter
            ),
            "hackernews": lambda: hn_search.search(query=query, limit=limit),
            "devto": lambda: devto_search.search(query=query, per_page=limit),
            "stackoverflow": lambda: stackoverflow_search.search(
                query=query, site=stackoverflow_site, limit=limit
            ),
            "bluesky": lambda: bluesky_search.search(query=query, limit=limit),
            "lobsters": lambda: lobsters_search.search(query=query, limit=limit),
        }
        outputs = await asyncio.gather(
            *(searches[name]() for name in names), return_exceptions=True
        )

        return format_social_media_markdown(query, _report(names, outputs, limit))
