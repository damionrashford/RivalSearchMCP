"""The `retrieve` and `stream` operations: the content of one URL."""

from typing import Literal

from fastmcp.exceptions import ToolError
from lxml import etree

from rival_search_mcp.utils import clean_html_to_markdown
from rival_search_mcp.utils.scrapling_client import page_text

from .fetching import browser_page, fetch_with_retry, plain_page

ExtractionMethod = Literal["auto", "html", "text", "markdown"]

RETRIEVE_LIMIT = 20_000


async def retrieve_page(url: str, extraction_method: ExtractionMethod) -> str:
    """The page at `url` as markdown ("auto" or "markdown"), text or raw HTML,
    cut to RETRIEVE_LIMIT characters with a note saying so."""
    html = await fetch_with_retry(url, browser_page, action="retrieve", fallback=plain_page)
    content = _converted(url, html, extraction_method)
    if len(content) <= RETRIEVE_LIMIT:
        return content
    return (
        f"[truncated: {len(content):,} chars retrieved, showing first {RETRIEVE_LIMIT:,}]\n\n"
        + content[:RETRIEVE_LIMIT]
    )


async def stream_page(url: str) -> str:
    """The whole body at `url`, unconverted, fetched with a plain client."""
    return await fetch_with_retry(url, plain_page, action="stream")


def _converted(url: str, html: str, extraction_method: ExtractionMethod) -> str:
    if extraction_method == "html":
        return html
    try:
        if extraction_method == "text":
            content = page_text(html)
        else:
            content = clean_html_to_markdown(html)
    except (ValueError, RecursionError, etree.LxmlError) as e:
        raise ToolError(
            f"Retrieved {url} but could not convert it ({type(e).__name__}). "
            "Use extraction_method='html' for the raw page."
        ) from e
    if not content:
        raise ToolError(
            f"Retrieved {url} but it has no readable text; it may be built by JavaScript. "
            "Use extraction_method='html' for the raw page, or another source."
        )
    return content
