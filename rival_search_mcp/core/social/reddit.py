"""
Reddit posts from PullPush, a public archive of Reddit
(https://api.pullpush.io/docs).

Reddit does not serve unauthenticated clients: its addresses redirect to the
login page, often with HTTP 200, or answer 403. Nothing here contacts
reddit.com. The archive is weeks to months behind, and scores and comment
counts are as it recorded them.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from rival_search_mcp.core.social.errors import SourceFailed, reports_archive_failure
from rival_search_mcp.logging.logger import logger

_TIME_FILTER_SECONDS: dict[str, int] = {
    "day": 86_400,
    "week": 604_800,
    "month": 2_592_000,
    "year": 31_536_000,
}

_MAX_PAGE = 100
_MAX_BODY_CHARS = 500
_POST_BASE = "https://www.reddit.com"
_API_URL = "https://api.pullpush.io/reddit/search/submission/"
_HEADERS = {"User-Agent": "RivalSearchMCP/1.0 (+https://github.com/damionrashford/RivalSearchMCP)"}


class RedditSearch:
    """Search archived Reddit posts."""

    @reports_archive_failure
    async def search(
        self,
        query: str,
        subreddit: str = "all",
        time_filter: str = "all",
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Archived posts matching `query`, highest score first, in one
        subreddit or all of them, optionally posted within `time_filter`.
        Raises SourceFailed."""
        params: dict[str, Any] = {
            "q": query,
            "size": min(limit, _MAX_PAGE),
            "sort": "desc",
            "sort_type": "score",
        }
        if subreddit != "all":
            params["subreddit"] = subreddit
        if time_filter in _TIME_FILTER_SECONDS:
            params["after"] = int(time.time()) - _TIME_FILTER_SECONDS[time_filter]

        async with httpx.AsyncClient(
            headers=_HEADERS, timeout=30.0, follow_redirects=True
        ) as client:
            response = await client.get(_API_URL, params=params)

        if response.status_code != 200:
            raise SourceFailed(f"HTTP {response.status_code}")
        data = response.json()
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise SourceFailed("unreadable response")

        posts = [
            {
                "title": item.get("title", ""),
                "url": f"{_POST_BASE}{item['permalink']}",
                "subreddit": item.get("subreddit", ""),
                "author": item.get("author", ""),
                "score": item.get("score", 0),
                "num_comments": item.get("num_comments", 0),
                "created_utc": item.get("created_utc", 0),
                "selftext": (item.get("selftext") or "")[:_MAX_BODY_CHARS],
                "source": "reddit",
            }
            for item in items
            if item.get("permalink")
        ]
        logger.info("Found %d archived Reddit posts for %r", len(posts), query)
        return posts
