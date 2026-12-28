"""DuckDuckGo web search. `duckduckgo_request` is how the page is asked for."""

from datetime import datetime

from ...core.multi_engines import (
    BaseSearchEngine,
    MultiSearchResult,
    SearchEngineError,
    node_text,
)
from ...redirects import unwrap_redirect
from .duckduckgo_request import DuckDuckGoUnavailable, duckduckgo_results_page


class DuckDuckGoSearchEngine(BaseSearchEngine):
    """DuckDuckGo search via html.duckduckgo.com."""

    def __init__(self):
        super().__init__("DuckDuckGo", "https://duckduckgo.com")

    async def _search_results(self, query: str, num_results: int) -> list[MultiSearchResult]:
        """Ask for the result page and parse its cards."""
        try:
            page = await duckduckgo_results_page(query)
        except DuckDuckGoUnavailable as e:
            raise SearchEngineError(str(e)) from e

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

        if not results and page.css("a.result__a"):
            raise SearchEngineError("result cards could not be read (layout changed)")
        return results
