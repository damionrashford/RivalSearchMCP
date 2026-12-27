"""
DuckDuckGo web search via html.duckduckgo.com.

The search-page request at html.duckduckgo.com is fronted by DDG's
anti-bot layer, which returns HTTP 202 + an empty results page to
plain httpx (Python's default TLS fingerprint is not a browser).
Scrapling's AsyncFetcher with stealthy_headers=True sends a real browser
fingerprint and a realistic header set, so DDG serves the normal results
HTML.

A blocked request gets an anomaly page, usually with HTTP 202. A search with
no hits is a single div.result--no-result card.
"""

from datetime import datetime
from urllib.parse import urlencode

from ...core.multi_engines import (
    UNREADABLE_PAGE,
    BaseSearchEngine,
    MultiSearchResult,
    SearchEngineError,
    node_text,
)
from ...redirects import unwrap_redirect


class DuckDuckGoSearchEngine(BaseSearchEngine):
    """DuckDuckGo search via html.duckduckgo.com (Scrapling-powered)."""

    def __init__(self):
        super().__init__("DuckDuckGo", "https://duckduckgo.com")
        self.search_url = "https://html.duckduckgo.com/html/"

    async def _search_results(self, query: str, num_results: int) -> list[MultiSearchResult]:
        """Query html.duckduckgo.com via Scrapling and parse result cards."""
        page = await self._get(
            f"{self.search_url}?{urlencode({'q': query})}",
            stealthy_headers=True,
        )

        results: list[MultiSearchResult] = []
        cards = page.css("div.result")
        for i, card in enumerate(cards[:num_results]):
            title_links = card.css("a.result__a")
            if not title_links:
                continue
            title_link = title_links[0]
            title = node_text(title_link)
            # Links arrive wrapped, as `//duckduckgo.com/l/?uddg=<target>`.
            url = unwrap_redirect(title_link.attrib.get("href", ""))
            if not title or not url:
                continue

            snippet_els = card.css("a.result__snippet, div.result__snippet")
            description = node_text(snippet_els[0]) if snippet_els else ""

            results.append(
                MultiSearchResult(
                    title=title,
                    url=url,
                    description=description,
                    engine=self.name,
                    position=i + 1,
                    timestamp=datetime.now().isoformat(),
                )
            )

        if results:
            return results
        if page.css(".no-results, .result--no-result"):
            return []
        raise SearchEngineError(UNREADABLE_PAGE)
