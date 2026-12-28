"""
News aggregation tools for FastMCP server.
Registers news_aggregation.
"""

from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from rival_search_mcp.core.news import NEWS_SOURCES, NewsAggregator
from rival_search_mcp.core.quality import assess_results, summarize_quality
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import TOOL_TIMEOUT_SECONDS
from rival_search_mcp.utils.markdown_formatter import format_news_markdown


def register_news_tools(mcp: FastMCP):
    """Register news_aggregation."""

    aggregator = NewsAggregator()

    @mcp.tool(
        annotations={
            "title": "News Aggregation",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )
    async def news_aggregation(
        query: Annotated[str, Field(description="News search query", min_length=1, max_length=500)],
        max_results: Annotated[
            int, Field(description="Maximum unique articles to return", ge=1, le=50)
        ] = 10,
        language: Annotated[
            str,
            Field(
                description="Two-letter language code, used by Google News",
                pattern=r"^[A-Za-z]{2}$",
            ),
        ] = "en",
        country: Annotated[
            str,
            Field(
                description="Two-letter country code, used by Google News",
                pattern=r"^[A-Za-z]{2}$",
            ),
        ] = "US",
        time_range: Annotated[
            Literal["anytime", "day", "week", "month"],
            Field(
                description="How recent articles must be. DuckDuckGo News has no "
                "freshness filter and ignores it"
            ),
        ] = "anytime",
    ) -> str:
        """
        Aggregate news from multiple sources concurrently.

        Sources queried in parallel:
          - Google News RSS (search, with `when:` freshness operator)
          - Bing News RSS (search, with age filter)
          - DuckDuckGo News (HTML results page)

        Results are deduplicated by URL and fuzzy title, then taken from each
        source in turn. A source that could not be read is listed under
        "Source notes"; the call fails when none could be read.
        """
        logger.info("News aggregation: query=%r time_range=%s", query, time_range)
        articles, failures = await aggregator.collect_news(
            query=query,
            max_results=max_results,
            language=language,
            country=country,
            time_range=time_range,
        )
        if len(failures) == len(NEWS_SOURCES):
            raise ToolError(
                "news_aggregation could not read any news source. "
                + "; ".join(f"{f['source']}: {f['reason']}" for f in failures)
                + ". Try again in a minute, or use web_search."
            )
        articles = assess_results(articles, skip_bad_urls=True)
        confidence = summarize_quality(articles)
        return format_news_markdown(
            query, articles, time_range, confidence=confidence, failures=failures
        )
