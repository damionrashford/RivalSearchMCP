"""
What the web search engines share: the result type, the request handling and
the optional reading of result pages.
"""

import asyncio
from typing import Any

import httpx
from curl_cffi import CurlError
from scrapling.fetchers import AsyncFetcher

from rival_search_mcp.core.fetch.public_fetch import BlockedDestination
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools import limits
from rival_search_mcp.utils import clean_text
from rival_search_mcp.utils.deadline import run_with_deadline, within_source_deadline

EXCERPT_CHARS = 500
CONCURRENT_PAGE_READS = 8
# Sent to APIs and feeds, which are asked by a plain client that says who it is.
CLIENT_HEADERS = {
    "User-Agent": "RivalSearchMCP/1.0 (+https://github.com/damionrashford/RivalSearchMCP)"
}

UNREADABLE_PAGE = "no readable results on the page (blocked or layout changed)"


class SearchEngineError(Exception):
    """An engine could not answer: a failed request, an HTTP error status or a
    page it cannot read. An engine that answered "nothing found" returns an
    empty list instead."""


class MultiSearchResult:
    """One result from one engine."""

    def __init__(
        self,
        title: str,
        url: str,
        description: str,
        engine: str,
        position: int,
        timestamp: str,
        real_url: str | None = None,
        full_content: str | None = None,
        excerpt: str | None = None,
        page_id: int | None = None,
        page_unread: bool = False,
    ):
        self.title = title
        self.url = url
        self.description = description
        self.engine = engine
        self.position = position
        self.timestamp = timestamp
        self.real_url = real_url
        self.full_content = full_content
        self.excerpt = excerpt
        # The engine's own id for the page, where it has one.
        self.page_id = page_id
        # True when the page was asked for and not read in time.
        self.page_unread = page_unread

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "title": self.title,
            "url": self.url,
            "description": self.description,
            "engine": self.engine,
            "position": self.position,
            "timestamp": self.timestamp,
            "real_url": self.real_url,
            "full_content": self.full_content,
            "excerpt": self.excerpt,
            "page_unread": self.page_unread,
        }


def node_text(node: Any) -> str:
    """The text of a parsed element, including what is in its child elements.

    `.text` stops at the first child, which loses a snippet that starts with a
    highlighted word. The text nodes are joined as they are, so a highlight in
    the middle of a word does not split it.
    """
    return clean_text(node.get_all_text(separator="", valid_values=False))


class BaseSearchEngine:
    """An engine's request handling and the optional reading of result pages."""

    page_reads_at_once = CONCURRENT_PAGE_READS

    def __init__(self, name: str, base_url: str):
        self.name = name
        self.base_url = base_url

    async def search(
        self,
        query: str,
        num_results: int = 10,
        extract_content: bool = False,
    ) -> list[MultiSearchResult]:
        """Search, and read the result pages if asked to.

        Raises SearchEngineError when the engine could not answer, which
        includes not answering in time. Page reads that run out of time do not
        fail the search; those results are marked `page_unread`.
        """
        started = asyncio.get_running_loop().time()
        logger.info("Starting %s search for: %s", self.name, query)
        try:
            results = await within_source_deadline(self._search_results(query, num_results))
        except TimeoutError as e:
            logger.warning("%s search timed out", self.name)
            raise SearchEngineError("timed out") from e
        logger.info("%s returned %d results", self.name, len(results))

        if extract_content and results:
            spent = asyncio.get_running_loop().time() - started
            await self._add_page_content(results, max(0.0, limits.WORK_BUDGET_SECONDS - spent))

        return results

    async def _search_results(self, query: str, num_results: int) -> list[MultiSearchResult]:
        """Query the engine and parse what it returned."""
        raise NotImplementedError

    async def _request_as_client(self, url: str, params: dict[str, Any]) -> httpx.Response:
        """Request one of the engine's APIs or feeds."""
        try:
            async with httpx.AsyncClient(
                headers=CLIENT_HEADERS, timeout=30.0, follow_redirects=True
            ) as client:
                response = await client.get(url, params=params)
        except httpx.TimeoutException as e:
            raise SearchEngineError("timed out") from e
        except httpx.HTTPError as e:
            logger.error("%s request failed: %s", self.name, e)
            raise SearchEngineError(f"request failed ({type(e).__name__})") from e

        if response.status_code != 200:
            logger.warning("%s returned %s", self.name, response.status_code)
            raise SearchEngineError(f"HTTP {response.status_code}")
        return response

    async def _get(self, url: str, **kwargs: Any) -> Any:
        """Request one of the engine's own fixed-host pages as a browser."""
        try:
            page = await AsyncFetcher.get(url, **kwargs)
        except CurlError as e:
            logger.error("%s fetch failed: %s", self.name, e)
            raise SearchEngineError(f"request failed ({type(e).__name__})") from e

        if page.status != 200:
            logger.warning("%s returned %s", self.name, page.status)
            raise SearchEngineError(f"HTTP {page.status}")
        return page

    async def _add_page_content(self, results: list[MultiSearchResult], seconds: float) -> None:
        """Read the result pages concurrently, for `seconds` in all. A page that
        cannot be read leaves its result without an excerpt."""
        for result in results:
            result.real_url = result.url
        limit = asyncio.Semaphore(self.page_reads_at_once)

        async def read(result: MultiSearchResult) -> None:
            async with limit:
                try:
                    await within_source_deadline(self._read_result(result))
                except TimeoutError:
                    result.page_unread = True

        tasks = await run_with_deadline([read(result) for result in results], seconds)
        for task, result in zip(tasks, results, strict=True):
            if task.cancelled():
                result.page_unread = True
            elif error := task.exception():
                # A refused address is expected; anything else needs its traceback.
                logger.warning(
                    "%s result page not read: %s",
                    self.name,
                    error,
                    exc_info=None if isinstance(error, BlockedDestination) else error,
                )

    async def _read_result(self, result: MultiSearchResult) -> None:
        """Add the text of a result's page to it."""
        content = await self._fetch_page_content(result.url)
        if not content or content.startswith("%PDF"):
            return

        result.full_content = self._extract_main_content(content)
        result.excerpt = result.full_content[:EXCERPT_CHARS] or None

    async def _fetch_page_content(self, url: str) -> str | None:
        """Fetch page content. Uses Scrapling's TLS fingerprinting so
        Cloudflare-fronted result pages return 200 instead of 403."""
        from rival_search_mcp.utils.scrapling_client import fetch_html

        return await fetch_html(url)

    def _extract_main_content(self, html_content: str) -> str:
        """Extract main content from HTML using unified content extractor."""
        from rival_search_mcp.core.content.extractors import UnifiedContentExtractor

        extractor = UnifiedContentExtractor()
        return extractor.extract(html_content)
