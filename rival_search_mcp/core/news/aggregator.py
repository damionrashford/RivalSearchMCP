"""
News aggregation across several sources.

Sources:
  - google_news  -> news.google.com/rss/search  (httpx + feedparser). Its links
                    are Google redirects that cannot be decoded offline, so each
                    article also carries the publisher's address from the
                    <source url> element as `publisher_url`.
  - bing_news    -> bing.com/news/search?format=RSS  (Scrapling AsyncFetcher
                    with stealthy_headers -- httpx gets 0 items because Bing
                    TLS-fingerprints plain-Python clients). The publisher is in
                    each item's <News:Source> element.
  - duckduckgo_news -> html.duckduckgo.com scrape  (Scrapling AsyncFetcher,
                    as the web engine: httpx gets HTTP 202 and an empty page)

Sources that have a freshness filter take `time_range` ("day" / "week" /
"month" / "anytime") through their own parameter. DuckDuckGo News has none.
A source that cannot be read, or does not answer in time, raises SourceFailed;
an empty list means it answered and had nothing.
"""

import asyncio
from itertools import zip_longest
from typing import Any
from urllib.parse import quote_plus, urlencode

import feedparser
import httpx
from curl_cffi import CurlError
from scrapling.fetchers import AsyncFetcher
from scrapling.parser import Selector

from rival_search_mcp.core.search.core.multi_engines import node_text
from rival_search_mcp.core.search.redirects import unwrap_redirect
from rival_search_mcp.core.social.errors import SourceFailed, failure_reason, reports_failure
from rival_search_mcp.logging.logger import logger

# Each source's name, in the order their articles are taken. NewsAggregator
# has a method `_<name>` for each.
NEWS_SOURCES = ("google_news", "bing_news", "duckduckgo_news")
_TIME_RANGES = {"anytime", "day", "week", "month"}
# Two headlines that agree this far are taken to be the same article.
_HEADLINE_KEY_CHARS = 60


def _feed_entries(body) -> list:
    """The entries of an RSS/Atom body. A block page parses to no entries and
    no feed format, which is a failure rather than an empty feed."""
    feed = feedparser.parse(body)
    if not feed.entries and not feed.get("version"):
        raise SourceFailed("unreadable feed")
    return feed.entries


async def _get_as_browser(url: str) -> Any:
    """Request a fixed-host page with a browser's TLS fingerprint."""
    try:
        page = await AsyncFetcher.get(url, stealthy_headers=True, timeout=20)
    except CurlError as e:
        raise SourceFailed("network error") from e
    if page.status != 200:
        raise SourceFailed(f"HTTP {page.status}")
    return page


def _headline_key(article: dict[str, Any]) -> str:
    """What identifies an article by its headline. Google News appends
    " - <publisher>" to the headline, which the other sources do not."""
    title = (article.get("title") or "").lower()
    if article.get("platform") == "google_news":
        title = title.removesuffix(f" - {article.get('source', '').lower()}")
    return title[:_HEADLINE_KEY_CHARS]


def _unique_articles(answered: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """One article from each source in turn, so that cutting the list to a
    maximum does not drop every source after the first, without repeats."""
    interleaved = [a for row in zip_longest(*answered) for a in row if a is not None]

    seen_urls: set = set()
    seen_headlines: set = set()
    unique: list[dict[str, Any]] = []
    for article in interleaved:
        url = article.get("url", "")
        headline = _headline_key(article)
        if not url or url in seen_urls or (headline and headline in seen_headlines):
            continue
        seen_urls.add(url)
        if headline:
            seen_headlines.add(headline)
        unique.append(article)
    return unique


class NewsAggregator:
    """Aggregate news from the available sources."""

    def __init__(self):
        self.headers = {
            "User-Agent": "rivalsearchmcp/1.0 (+https://github.com/damionrashford/RivalSearchMCP)",
        }

    async def collect_news(
        self,
        query: str,
        max_results: int = 10,
        language: str = "en",
        country: str = "US",
        time_range: str = "anytime",
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """The articles, plus a {source, reason} entry for each source that
        could not be read."""
        if time_range not in _TIME_RANGES:
            logger.warning("Unknown time_range %r, using 'anytime'", time_range)
            time_range = "anytime"

        # Each source is asked for max_results, so that max_results unique
        # articles can still be left after dedup.
        searches = {
            "google_news": lambda: self._google_news(
                query, max_results, language, country, time_range
            ),
            "bing_news": lambda: self._bing_news(query, max_results, time_range),
            "duckduckgo_news": lambda: self._duckduckgo_news(query, max_results),
        }
        outputs = await asyncio.gather(
            *(searches[name]() for name in NEWS_SOURCES), return_exceptions=True
        )

        answered: list[list[dict[str, Any]]] = []
        failures: list[dict[str, str]] = []
        for source, out in zip(NEWS_SOURCES, outputs, strict=True):
            if not isinstance(out, BaseException):
                answered.append(out)
                continue
            if not isinstance(out, SourceFailed):
                logger.error("%s failed unexpectedly", source, exc_info=out)
            failures.append({"source": source, "reason": failure_reason(out)})

        unique = _unique_articles(answered)
        logger.info(
            "News aggregator: %d unique articles from %d/%d sources (query=%r, time=%s)",
            len(unique),
            sum(1 for o in answered if o),
            len(NEWS_SOURCES),
            query,
            time_range,
        )
        return unique[:max_results], failures

    # ------------------------------------------------------------------ Google
    @reports_failure
    async def _google_news(
        self,
        query: str,
        max_results: int,
        language: str,
        country: str,
        time_range: str,
    ) -> list[dict[str, Any]]:
        # Google News supports `when:Nd` time operators embedded in the query
        # (e.g. `when:1d`, `when:7d`, `when:30d`).
        when = {"day": "1d", "week": "7d", "month": "30d"}.get(time_range)
        q = f"{query} when:{when}" if when else query
        params = {"q": q, "hl": language, "gl": country, "ceid": f"{country}:{language}"}
        url = f"https://news.google.com/rss/search?{urlencode(params)}"
        async with httpx.AsyncClient(
            headers=self.headers, timeout=30.0, follow_redirects=True
        ) as client:
            r = await client.get(url)
        if r.status_code != 200:
            raise SourceFailed(f"HTTP {r.status_code}")
        out = []
        for entry in _feed_entries(r.text)[:max_results]:
            publisher = entry.get("source", {})
            out.append(
                {
                    "title": entry.get("title", ""),
                    "url": entry.get("link", ""),
                    "publisher_url": publisher.get("href", ""),
                    "description": entry.get("summary", ""),
                    "published": entry.get("published", ""),
                    "source": publisher.get("title", "Google News"),
                    "platform": "google_news",
                }
            )
        logger.info("google_news: %d for %r", len(out), query)
        return out

    # ---------------------------------------------------------------- Bing RSS
    @reports_failure
    async def _bing_news(
        self, query: str, max_results: int, time_range: str
    ) -> list[dict[str, Any]]:
        # Bing silently returns 0 items to plain httpx because it
        # TLS-fingerprints clients.
        qft = {
            "day": "+filterui:age-lt24h",
            "week": "+filterui:age-lt1week",
            "month": "+filterui:age-lt1month",
        }.get(time_range, "")
        params = f"?q={quote_plus(query)}&format=RSS" + (f"&qft={qft}" if qft else "")
        page = await _get_as_browser(f"https://www.bing.com/news/search{params}")
        out = []
        for entry in _feed_entries(page.body)[:max_results]:
            out.append(
                {
                    "title": entry.get("title", ""),
                    "url": unwrap_redirect(entry.get("link", "")),
                    "description": entry.get("summary", ""),
                    "published": entry.get("published", ""),
                    "source": entry.get("news_source") or "Bing News",
                    "platform": "bing_news",
                }
            )
        logger.info("bing_news: %d for %r", len(out), query)
        return out

    # ------------------------------------------------------------ DuckDuckGo
    @reports_failure
    async def _duckduckgo_news(self, query: str, max_results: int) -> list[dict[str, Any]]:
        # DDG's HTML endpoint does not expose a true news filter or time filter;
        # we append "news" as a keyword and scrape general results. Kept as a
        # broad fallback so queries that no structured source indexes still hit
        # something.
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(query + ' news')}"
        # DDG answers a client it takes for a bot with 202 and no results.
        page = await _get_as_browser(url)
        sel = Selector(content=page.body.decode("utf-8", "replace"))
        out: list[dict[str, Any]] = []
        for a_el in sel.css("a.result__a"):
            if len(out) >= max_results:
                break
            title = node_text(a_el)
            target = unwrap_redirect(a_el.attrib.get("href", ""))
            if not title or not target:
                continue
            out.append(
                {
                    "title": title,
                    "url": target,
                    "description": "",
                    "published": "",
                    "source": "DuckDuckGo",
                    "platform": "duckduckgo_news",
                }
            )
        if not out and not sel.css(".no-results, .result--no-result"):
            raise SourceFailed("unreadable response")
        logger.info("duckduckgo_news: %d for %r", len(out), query)
        return out
