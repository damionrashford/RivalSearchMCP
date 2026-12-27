"""
Page fetching for URLs the server did not choose itself.

A URL passed to these functions comes from a tool argument, a search result
or a link on a fetched page, so the request goes through
`rival_search_mcp.core.fetch.public_fetch`, which only reaches public
internet addresses. The request carries a browser TLS fingerprint, so
Wikipedia, Reddit and most major publishers answer 200 instead of 403.

Search engines keep calling Scrapling's AsyncFetcher directly: their result
page URLs are built from a fixed host in the code.

Public API:

    fetch_html(url, timeout=...)       -> raw HTML string or None
    fetch_text(url, timeout=...)       -> extracted body text or None
    page_text(html)                    -> the text of a page's main part
    without_scripts(html)              -> the page minus <script> and <style>

The two fetches return None on a non-200 answer or a network failure, and raise
BlockedDestination when the URL does not point at the public internet.
"""

from __future__ import annotations

from lxml import etree
from lxml import html as lxml_html
from scrapling.parser import Selector

from rival_search_mcp.core.fetch.public_fetch import FetchFailed, fetch_public_as_browser
from rival_search_mcp.logging.logger import logger

DEFAULT_TIMEOUT = 30


async def fetch_html(url: str, *, timeout: int = DEFAULT_TIMEOUT) -> str | None:
    """Return raw HTML body (str) or None on non-200 / failure."""
    try:
        response = await fetch_public_as_browser(url, timeout=timeout)
    except FetchFailed as e:
        logger.warning("fetch failed for %s: %s", url, e)
        return None
    if response.status_code != 200:
        logger.debug("fetch_html non-200 for %s: status=%s", url, response.status_code)
        return None
    return response.text or None


def page_text(html: str) -> str:
    """Text of <main>, else <article>, else <body>. Empty when the page has
    none, as when it is built by JavaScript."""
    page = Selector(content=html)
    for selector in ("main", "article", "body"):
        nodes = page.css(selector)
        if nodes:
            text = (nodes[0].get_all_text() or "").strip()
            if text:
                return text
    return ""


def without_scripts(html: str) -> str:
    """`html` without its <script> and <style> elements and what is in them.

    Markdown converters that are told to strip a tag keep the text inside it,
    so this comes before conversion.
    """
    if not html.strip():
        return ""
    # Bytes, because lxml refuses a string that declares its own encoding.
    parser = lxml_html.HTMLParser(encoding="utf-8")
    root = lxml_html.document_fromstring(html.encode("utf-8", "replace"), parser=parser)
    for element in root.xpath("//script|//style"):
        element.drop_tree()
    return lxml_html.tostring(root, encoding="unicode")


async def fetch_text(url: str, *, timeout: int = DEFAULT_TIMEOUT) -> str | None:
    """Return the text of the page's main part, or None."""
    html = await fetch_html(url, timeout=timeout)
    if not html:
        return None
    try:
        return page_text(html) or None
    except (ValueError, RecursionError, etree.LxmlError) as e:
        logger.warning("fetch_text extraction failed for %s: %s", url, e)
        return None
