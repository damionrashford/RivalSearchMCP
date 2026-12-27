"""
Wikipedia search engine implementation using public API.
No authentication required.

This is a public JSON API, so it is asked by a plain client that says who it
is, as Wikimedia's User-Agent policy wants, not by a browser impersonation.
"""

from datetime import datetime
from typing import Any
from urllib.parse import quote

from rival_search_mcp.logging.logger import logger

from ...core.multi_engines import (
    EXCERPT_CHARS,
    BaseSearchEngine,
    MultiSearchResult,
    SearchEngineError,
)


class WikipediaSearchEngine(BaseSearchEngine):
    """Wikipedia search using public MediaWiki API."""

    def __init__(self):
        super().__init__("Wikipedia", "https://en.wikipedia.org")
        self.api_url = "https://en.wikipedia.org/w/api.php"

    # One extract at a time: the API asks clients not to send requests in parallel.
    page_reads_at_once = 1

    async def _search_results(self, query: str, num_results: int) -> list[MultiSearchResult]:
        """Search Wikipedia articles."""
        data = await self._api(
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": num_results,
                "format": "json",
                "utf8": 1,
            }
        )
        hits = data.get("query", {}).get("search")
        if hits is None:
            raise SearchEngineError("the API answered without a result list")

        results = []
        for i, item in enumerate(hits[:num_results]):
            title = item.get("title", "")
            page_id = item.get("pageid", "")
            snippet = (
                item.get("snippet", "")
                .replace('<span class="searchmatch">', "")
                .replace("</span>", "")
            )

            path = quote(title.replace(" ", "_"), safe="/:(),'!*;@")
            result = MultiSearchResult(
                title=title,
                url=f"{self.base_url}/wiki/{path}",
                description=snippet,
                engine=self.name,
                position=i + 1,
                timestamp=datetime.now().isoformat(),
                page_id=page_id or None,
            )
            results.append(result)

        return results

    async def _read_result(self, result: MultiSearchResult) -> None:
        """The excerpt comes from the article introduction."""
        if result.page_id:
            result.excerpt = await self._get_article_extract(result.page_id) or None

    async def _api(self, params: dict[str, Any]) -> dict[str, Any]:
        """Call the MediaWiki API. Raises SearchEngineError."""
        response = await self._request_as_client(self.api_url, params=params)
        try:
            return response.json()
        except ValueError as e:
            raise SearchEngineError("the API answer was not JSON") from e

    async def _get_article_extract(self, page_id: int) -> str:
        """Get article extract (summary) from Wikipedia."""
        try:
            data = await self._api(
                {
                    "action": "query",
                    "prop": "extracts",
                    "exintro": True,
                    "explaintext": True,
                    "pageids": page_id,
                    "format": "json",
                }
            )
        except SearchEngineError as e:
            logger.debug("Failed to get Wikipedia extract: %s", e)
            return ""

        pages = data.get("query", {}).get("pages", {})
        if not pages:
            return ""
        return next(iter(pages.values())).get("extract", "")[:EXCERPT_CHARS]
