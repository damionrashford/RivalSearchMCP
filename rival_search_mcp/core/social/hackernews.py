"""Hacker News search via the Algolia HN Search API."""

from __future__ import annotations

from typing import Any

import httpx

from rival_search_mcp.core.social.errors import SourceFailed, reports_failure
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.utils.query import normalize_search_query

_API_BASE = "https://hn.algolia.com/api/v1"
_HN_BASE = "https://news.ycombinator.com"
_MAX_BODY_CHARS = 500


class HackerNewsSearch:
    """Search Hacker News via Algolia (no auth needed)."""

    @reports_failure
    async def search(
        self,
        query: str,
        tags: str = "(story,comment)",
        sort_by: str = "relevance",
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """
        Stories and comments matching `query`. Raises SourceFailed.

        Args:
            tags: Algolia tag filter. Comma-separated = AND; parenthesised
                  comma-separated = OR. Default searches stories and comments.
        """
        normalized = normalize_search_query(query, max_terms=4)
        if normalized != query:
            logger.debug("HackerNews query normalized: %r -> %r", query, normalized)

        endpoint = f"{_API_BASE}/search_by_date" if sort_by == "date" else f"{_API_BASE}/search"
        params: dict[str, Any] = {
            "query": normalized,
            "tags": tags,
            "hitsPerPage": limit,
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(endpoint, params=params)

        if response.status_code != 200:
            raise SourceFailed(f"HTTP {response.status_code}")
        data = response.json()

        items = [
            {
                "title": hit.get("title") or hit.get("story_title", ""),
                "author": hit.get("author", ""),
                "points": hit.get("points", 0),
                "url": hit.get("url", ""),
                "hn_url": f"{_HN_BASE}/item?id={hit.get('objectID', '')}",
                "num_comments": hit.get("num_comments", 0),
                "created_at": hit.get("created_at", ""),
                "story_text": (hit.get("story_text") or hit.get("comment_text", ""))[
                    :_MAX_BODY_CHARS
                ],
                "source": "hackernews",
            }
            for hit in data.get("hits", [])
        ]

        logger.info("Found %d HackerNews items for %r", len(items), query)
        return items
