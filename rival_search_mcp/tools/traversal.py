"""
Traversal tools for FastMCP server.
Handles website research, documentation exploration, and website mapping.
"""

from typing import Annotated, Any, Literal

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from pydantic import Field

from rival_search_mcp.core.fetch.public_fetch import (
    BlockedDestination,
    FetchFailed,
    resolve_public_target,
)
from rival_search_mcp.core.quality import assess_results, summarize_quality
from rival_search_mcp.core.traverse import WebsiteTraverser
from rival_search_mcp.core.traverse.core import MAX_DEPTH, MAX_PAGES
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import TOOL_TIMEOUT_SECONDS, WORK_BUDGET_SECONDS
from rival_search_mcp.utils.deadline import run_with_deadline
from rival_search_mcp.utils.markdown_formatter import format_traversal_markdown

# Characters of each page sent as structured content, so that MAX_PAGES pages
# stay under the server's 1 MB response limit.
_STRUCTURED_PAGE_LIMIT = 5_000


async def _crawl(url: str, max_pages: int, max_depth: int) -> tuple[list[dict[str, Any]], bool]:
    """The pages read, and whether the time budget cut the crawl short."""
    traverser = WebsiteTraverser()

    async def crawl() -> None:
        await resolve_public_target(url)
        await traverser.traverse_website(url, max_depth, max_pages)

    (task,) = await run_with_deadline([crawl()], WORK_BUDGET_SECONDS)
    if not task.cancelled():
        try:
            task.result()
        except BlockedDestination as e:
            raise ToolError(f"map_website does not fetch this URL: {e}") from e
        except (FetchFailed, httpx.InvalidURL) as e:
            raise ToolError(
                f"map_website could not read the start page {url}: {e}. "
                "Check that the URL opens in a browser, or try again later."
            ) from e
    elif not traverser.pages:
        raise ToolError(
            f"map_website could not read the start page {url} within "
            f"{WORK_BUDGET_SECONDS} seconds. Try again later or another starting page."
        )
    pages = [
        {key: page[key] for key in ("url", "title", "content", "depth")} for page in traverser.pages
    ]
    return pages, task.cancelled()


def _llms_txt(url: str, mode: str, summary: str, pages: list[dict[str, Any]]) -> str:
    text = f"""# {url}

This file contains information about {url} for Large Language Models.

## Site Information
- URL: {url}
- Traversal Mode: {mode}
- Pages Traversed: {len(pages)}

## Content Summary
{summary}

## Key Pages
"""
    for page in pages[:10]:
        text += f"- {page['title']}: {page['url']}\n"
    return text


def _bounded(page: dict[str, Any]) -> dict[str, Any]:
    content = page["content"]
    if len(content) <= _STRUCTURED_PAGE_LIMIT:
        return page
    marker = f"\n\n[truncated: {len(content):,} chars, showing first {_STRUCTURED_PAGE_LIMIT:,}]"
    return {**page, "content": content[:_STRUCTURED_PAGE_LIMIT] + marker}


async def map_website(
    url: str,
    mode: Literal["research", "docs", "map"] = "research",
    max_pages: Annotated[int, Field(ge=1, le=MAX_PAGES)] = 5,
    max_depth: Annotated[int, Field(ge=0, le=MAX_DEPTH)] = 2,
    generate_llms_txt: bool = False,
) -> ToolResult:
    """
    Map and explore websites with different modes for different use cases.

    A crawl stops after 90 seconds and returns the pages read so far, saying
    that it was cut short.

    Args:
        url: Website URL to traverse
        mode: Traversal mode - "research" (general), "docs" (documentation), "map" (structure)
        max_pages: Maximum number of pages to traverse
        max_depth: Maximum depth for mapping mode
    """
    logger.info(f"Traversing website: {url} in {mode} mode")
    pages, partial = await _crawl(url, max_pages, max_depth)
    if not any(page["content"] for page in pages):
        raise ToolError(
            f"map_website found no readable text at {url}; the site may be built by "
            "JavaScript. Try another starting page, such as its documentation or sitemap."
        )

    summary = f"Successfully traversed {len(pages)} pages in {mode} mode"
    if partial:
        summary = (
            f"Partial: the crawl was cut short by the {WORK_BUDGET_SECONDS}-second time limit "
            f"after {len(pages)} pages in {mode} mode. Ask for fewer pages or a lower depth "
            "to get a complete map."
        )
    response: dict[str, Any] = {
        "success": True,
        "pages": pages,
        "summary": summary,
        "partial": partial,
        "total_pages": len(pages),
        "source": url,
        "mode": mode,
    }
    if generate_llms_txt:
        response["llms_txt"] = _llms_txt(url, mode, response["summary"], pages)

    response["pages"] = assess_results(pages)
    response["confidence"] = summarize_quality(response["pages"])
    return ToolResult(
        content=format_traversal_markdown(response),
        structured_content={**response, "pages": [_bounded(p) for p in response["pages"]]},
    )


def register_traversal_tools(mcp: FastMCP):
    """Register all traversal-related tools."""
    mcp.tool(
        annotations={
            "title": "Map Website",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )(map_website)
