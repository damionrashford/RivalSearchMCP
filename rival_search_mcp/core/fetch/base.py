#!/usr/bin/env python3
"""
Base fetching functionality for RivalSearchMCP.

`base_fetch_url` takes a URL the server did not choose, so it goes through
`public_fetch`, which only reaches public internet addresses.
"""

from rival_search_mcp.core.fetch.public_fetch import FetchFailed, fetch_public
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.utils.agents import get_random_user_agent

FETCH_TIMEOUT = 30.0


async def _fetch_with_plain_client(url: str) -> str | None:
    try:
        response = await fetch_public(
            url, headers={"User-Agent": get_random_user_agent()}, timeout=FETCH_TIMEOUT
        )
    except FetchFailed as e:
        logger.error(f"Failed to fetch {url}: {e}")
        return None
    if response.status_code >= 400:
        logger.error(f"Failed to fetch {url}: HTTP {response.status_code}")
        return None
    return response.text


async def base_fetch_url(url: str) -> str | None:
    """
    Fetch raw HTML for a URL with caching.

    Tries the browser-fingerprint client first, then a plain client for the
    small set of endpoints that prefer one.

    Returns:
        HTML content or None if every path failed.

    Raises:
        BlockedDestination: the URL does not point at the public internet.
    """
    from rival_search_mcp.core.cache.cache_manager import get_cache_manager
    from rival_search_mcp.utils.scrapling_client import fetch_html

    cache_manager = get_cache_manager()
    cache_key = f"url_content:{url}"

    try:
        cached_content = await cache_manager.get(cache_key)
        if cached_content:
            logger.debug(f"Using cached content for {url}")
            return cached_content
    except (OSError, EOFError, ValueError) as e:
        logger.debug(f"Cache read failed for {url}: {e}")

    content = await fetch_html(url, timeout=int(FETCH_TIMEOUT))
    if not content:
        content = await _fetch_with_plain_client(url)
    if not content:
        return None

    try:
        await cache_manager.set(cache_key, content, ttl_seconds=3600)
    except (OSError, ValueError) as e:
        logger.debug(f"Cache write failed for {url}: {e}")
    return content
