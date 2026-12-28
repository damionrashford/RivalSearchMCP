#!/usr/bin/env python3
"""
Core website traversal functionality for RivalSearchMCP.
Main WebsiteTraverser class for crawling and exploring websites.
"""

import asyncio
from datetime import datetime
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse, urlsplit, urlunsplit

import httpx
from lxml import etree
from scrapling.parser import Selector

from rival_search_mcp.core.fetch.public_fetch import BlockedDestination, FetchFailed, fetch_public
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.utils import clean_html_to_markdown, clean_text

# Configuration
MAX_DEPTH = 3
MAX_PAGES = 50
DELAY_BETWEEN_REQUESTS = 0.5
MAX_CONCURRENT_REQUESTS = 5

_FETCH_ERRORS = (BlockedDestination, FetchFailed, httpx.InvalidURL)
_PARSE_ERRORS = (ValueError, RecursionError, etree.LxmlError)


def _page_key(url: str) -> str:
    """What two URLs of one page share: all but the fragment and a slash at the
    end of the path. The URL that is fetched keeps its slash, which relative
    links on the page depend on."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


class WebsiteTraverser:
    """Website traversal and crawling engine."""

    def __init__(self):
        """Initialize the traverser."""
        self.visited_urls: set[str] = set()
        self.pages: list[dict[str, Any]] = []
        self.semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    async def traverse_website(
        self,
        start_url: str,
        max_depth: int = MAX_DEPTH,
        max_pages: int = MAX_PAGES,
        delay: float = DELAY_BETWEEN_REQUESTS,
    ) -> list[dict[str, Any]]:
        """
        Traverse a website starting from the given URL.

        Args:
            start_url: Starting URL for traversal
            max_depth: Maximum depth to traverse
            max_pages: Maximum number of pages to visit
            delay: Delay between requests

        Returns:
            List of page data dictionaries

        Raises:
            BlockedDestination, FetchFailed, httpx.InvalidURL: the start page
                could not be read. Linked pages that fail are left out.
        """
        logger.info(f"🌐 Starting website traversal from: {start_url}")
        logger.info(f"📊 Max depth: {max_depth}, Max pages: {max_pages}")

        self.visited_urls.clear()
        self.pages.clear()

        await self._traverse_recursive(start_url, 0, max_depth, max_pages, delay)

        logger.info(f"✅ Traversal completed. Visited {len(self.pages)} pages")
        return self.pages

    async def _traverse_recursive(
        self, url: str, depth: int, max_depth: int, max_pages: int, delay: float
    ):
        """Recursively traverse the website."""
        url = urldefrag(url).url
        key = _page_key(url)
        if depth > max_depth or len(self.pages) >= max_pages or key in self.visited_urls:
            return

        self.visited_urls.add(key)

        try:
            # Held for the request only. A parent that kept its slot while
            # waiting for its children would leave them none to run in.
            async with self.semaphore:
                if len(self.pages) >= max_pages:
                    return
                page_data = await self._fetch_page(url)
        except _FETCH_ERRORS as e:
            if depth == 0:
                raise
            logger.debug(f"Failed to fetch {url}: {e}")
            return

        if len(self.pages) >= max_pages:
            return
        page_data["depth"] = depth
        self.pages.append(page_data)
        logger.info(f"📄 Fetched: {url} (depth {depth})")

        # Find links for next level
        if depth < max_depth and len(self.pages) < max_pages:
            links = self._extract_links(page_data["html"], url)
            await asyncio.sleep(delay)
            await asyncio.gather(
                *[
                    self._traverse_recursive(link, depth + 1, max_depth, max_pages, delay)
                    for link in links[:10]  # Limit concurrent tasks
                    if _page_key(link) not in self.visited_urls
                ]
            )

    async def _fetch_page(self, url: str) -> dict[str, Any]:
        """Fetch a single page."""
        response = await fetch_public(url, timeout=30.0)
        if response.status_code >= 400:
            raise FetchFailed(f"HTTP {response.status_code}")
        html = response.text

        return {
            "url": url,
            "title": self._extract_title(html),
            "content": self._extract_content(html),
            "html": html,
            "status_code": response.status_code,
            "timestamp": datetime.now().isoformat(),
        }

    def _extract_title(self, html: str) -> str:
        """Extract page title from HTML."""
        try:
            matches = Selector(content=html).css("title")
            return clean_text(matches[0].get_all_text(strip=True)) if matches else ""
        except _PARSE_ERRORS as e:
            logger.debug(f"Error extracting title: {e}")
            return ""

    def _extract_content(self, html: str) -> str:
        """Extract main content from HTML."""
        try:
            return clean_html_to_markdown(html)
        except _PARSE_ERRORS as e:
            logger.debug(f"Error extracting content: {e}")
            return ""

    def _extract_links(self, html: str, base_url: str) -> list[str]:
        """Same-domain links from HTML, one per page, without fragments."""
        try:
            anchors = Selector(content=html).css("a[href]")
        except _PARSE_ERRORS as e:
            logger.debug(f"Error extracting links: {e}")
            return []

        seen: set[str] = set()
        unique_links: list[str] = []
        for a_el in anchors:
            href = a_el.attrib.get("href", "")
            if not href:
                continue
            try:
                absolute_url = urldefrag(urljoin(base_url, href)).url
                same_domain = self._is_same_domain(base_url, absolute_url)
                key = _page_key(absolute_url)
            except ValueError:
                # A malformed link on the page; the others are still good.
                continue
            if absolute_url.startswith("http") and same_domain and key not in seen:
                seen.add(key)
                unique_links.append(absolute_url)
        return unique_links

    def _is_same_domain(self, url1: str, url2: str) -> bool:
        """Check if two URLs belong to the same domain."""
        return urlparse(url1).netloc == urlparse(url2).netloc
