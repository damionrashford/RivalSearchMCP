"""
Bing web search engine, through the RSS form of its result page
(www.bing.com/search?format=rss).

The feed is asked by a plain client that says who it is. The HTML page served
to a browser impersonation answered many queries with pages about one of their
words.

Each item carries the page's own address in `link`, so there is no redirect to
decode. A search with no hits is a feed with no items.
"""

from datetime import datetime

import feedparser

from rival_search_mcp.utils import clean_text

from ...core.multi_engines import BaseSearchEngine, MultiSearchResult, SearchEngineError


class BingSearchEngine(BaseSearchEngine):
    """Bing web search via its RSS feed."""

    def __init__(self):
        super().__init__("Bing", "https://www.bing.com")
        self.search_url = f"{self.base_url}/search"

    async def _search_results(self, query: str, num_results: int) -> list[MultiSearchResult]:
        # No `mkt` or `setlang`: with them the feed answers about one word of
        # the query ("model context protocol" returned 3D-model sites).
        response = await self._request_as_client(
            self.search_url, params={"q": query, "format": "rss", "count": num_results}
        )

        feed = feedparser.parse(response.content)
        # A block or consent page parses to no feed format, and an empty body
        # to a result with no `version` at all.
        if not feed.get("version"):
            raise SearchEngineError("the answer was not a feed (blocked or format changed)")

        results: list[MultiSearchResult] = []
        for position, entry in enumerate(feed.entries[:num_results], 1):
            title = clean_text(entry.get("title", ""))
            url = entry.get("link", "")
            if not title or not url:
                continue
            results.append(
                MultiSearchResult(
                    title=title,
                    url=url,
                    description=clean_text(entry.get("summary", "")),
                    engine=self.name,
                    position=position,
                    timestamp=datetime.now().isoformat(),
                )
            )
        return results
