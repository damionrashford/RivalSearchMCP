"""After DuckDuckGo turns a request away, nothing is sent until a pause ends."""

import asyncio

import pytest
from curl_cffi import CurlError
from scrapling.fetchers import AsyncFetcher

from rival_search_mcp.core.news.aggregator import NewsAggregator
from rival_search_mcp.core.search.core.multi_engines import SearchEngineError
from rival_search_mcp.core.search.engines.duckduckgo import duckduckgo_request
from rival_search_mcp.core.search.engines.duckduckgo.duckduckgo_engine import DuckDuckGoSearchEngine
from rival_search_mcp.core.search.engines.duckduckgo.duckduckgo_request import (
    FIRST_PAUSE_SECONDS,
    LONGEST_PAUSE_SECONDS,
)
from rival_search_mcp.core.social.errors import SourceFailed

HIT = '<div class="result"><a class="result__a" href="https://example.org/">A page</a></div>'
NO_HITS = '<div class="result result--no-result">No results found for zzz</div>'
# What DuckDuckGo sent, with HTTP 200, to an address it had stopped serving.
ERROR_PAGE = "<html><body>If this error persists, please let us know</body></html>"


class Page:
    def __init__(self, status, html=""):
        self.status = status
        self.body = html.encode()


class DuckDuckGo:
    """Stands in for the site and the clock."""

    def __init__(self):
        self.now = 1_000_000.0
        self.reply = Page(200, HIT)
        self.requests = 0

    async def get(self, url, **kwargs):
        self.requests += 1
        await asyncio.sleep(0)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def ddg(monkeypatch):
    site = DuckDuckGo()
    monkeypatch.setattr(AsyncFetcher, "get", site.get)
    monkeypatch.setattr(duckduckgo_request.time, "time", lambda: site.now)
    return site


async def search():
    return await DuckDuckGoSearchEngine().search("asyncio")


async def refused(match="will not be asked again"):
    with pytest.raises(SearchEngineError, match=match):
        await search()


@pytest.mark.parametrize("reply", [Page(202), Page(403), Page(429), Page(200, ERROR_PAGE)])
async def test_nothing_is_sent_until_the_pause_ends(ddg, reply):
    ddg.reply = reply
    await refused("will not be asked again for 1 min")
    ddg.reply = Page(200, HIT)

    ddg.now += FIRST_PAUSE_SECONDS - 1
    await refused("rate limited, will not be asked again for 1 min")
    assert ddg.requests == 1

    ddg.now += 1
    assert [r.url for r in await search()] == ["https://example.org/"]
    assert ddg.requests == 2


async def test_news_and_web_searches_share_the_pause(ddg):
    ddg.reply = Page(202)
    await refused("HTTP 202")
    with pytest.raises(SourceFailed, match="rate limited, will not be asked again"):
        await NewsAggregator()._duckduckgo_news("asyncio", 5)
    assert ddg.requests == 1


async def test_each_refusal_in_a_row_doubles_the_pause_up_to_a_limit(ddg):
    ddg.reply = Page(202)
    pauses = []
    for _ in range(9):
        await refused("HTTP 202")
        pauses.append(duckduckgo_request.cooldown.seconds_left())
        ddg.now += pauses[-1]
    assert pauses[:3] == [FIRST_PAUSE_SECONDS, 2 * FIRST_PAUSE_SECONDS, 4 * FIRST_PAUSE_SECONDS]
    assert pauses[-1] == LONGEST_PAUSE_SECONDS

    ddg.reply = Page(200, HIT)
    await search()
    ddg.reply = Page(202)
    await refused("HTTP 202")
    assert duckduckgo_request.cooldown.seconds_left() == FIRST_PAUSE_SECONDS


async def test_searches_refused_together_count_once(ddg):
    ddg.reply = Page(202)
    await asyncio.gather(*(search() for _ in range(4)), return_exceptions=True)
    assert ddg.requests == 4
    assert duckduckgo_request.cooldown.seconds_left() == FIRST_PAUSE_SECONDS


async def test_result_links_that_cannot_be_read_are_not_nothing_found(ddg):
    ddg.reply = Page(
        200, '<section><a class="result__a" href="https://example.org/">A</a></section>'
    )
    await refused("could not be read")


@pytest.mark.parametrize("reply", [Page(200, NO_HITS), Page(503), CurlError("reset")])
async def test_an_empty_answer_or_an_outage_starts_no_pause(ddg, reply):
    ddg.reply = reply
    await asyncio.gather(search(), return_exceptions=True)
    assert duckduckgo_request.cooldown.seconds_left() == 0
