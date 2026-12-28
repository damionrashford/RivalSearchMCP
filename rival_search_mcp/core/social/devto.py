"""
Dev.to article search through the Forem API (`/api/articles/search`).

No key is needed. It returns articles that have every word of the query, in
any order.
"""

from typing import Any

import httpx

from rival_search_mcp.core.social.errors import SourceFailed, reports_failure
from rival_search_mcp.logging.logger import logger

_API_URL = "https://dev.to/api/articles/search"
_HEADERS = {
    "User-Agent": "rivalsearchmcp/1.0 (+https://github.com/damionrashford/RivalSearchMCP)",
    "Accept": "application/vnd.forem.api-v1+json",
}


def _format(article: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": article.get("title", ""),
        "description": article.get("description", ""),
        "url": article.get("url", ""),
        "published_at": article.get("published_at", ""),
        "tag_list": article.get("tag_list", []),
        "reading_time_minutes": article.get("reading_time_minutes", 0),
        "public_reactions_count": article.get("public_reactions_count", 0),
        "comments_count": article.get("comments_count", 0),
        "user": article.get("user", {}).get("name", ""),
        "source": "devto",
    }


class DevToSearch:
    """Search Dev.to articles."""

    @reports_failure
    async def search(self, query: str, per_page: int = 10) -> list[dict[str, Any]]:
        """Articles containing every word of `query`. Raises SourceFailed."""
        async with httpx.AsyncClient(
            headers=_HEADERS, timeout=30.0, follow_redirects=True
        ) as client:
            response = await client.get(_API_URL, params={"q": query, "per_page": per_page})

        if response.status_code != 200:
            raise SourceFailed(f"HTTP {response.status_code}")
        articles = response.json()
        if not isinstance(articles, list):
            raise SourceFailed("unreadable response")
        logger.info("Found %d Dev.to articles for %r", len(articles), query)
        return [_format(article) for article in articles[:per_page]]
