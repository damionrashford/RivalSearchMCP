"""
Offline tests for web_search, scientific_research and github_search.

Nothing here opens a network connection: engine pages are hand-written in the
shape of the real ones, and every fetch is replaced by a stand-in.
"""

import asyncio
import json
import socket
from urllib.parse import parse_qs, quote, urlparse

import httpx
import pytest
from fastmcp import Client, FastMCP
from scrapling.fetchers import AsyncFetcher
from scrapling.parser import Selector

from rival_search_mcp.core.github_api.search import GitHubSearch
from rival_search_mcp.core.scientific.datasets.orchestrator import DatasetDiscoveryOrchestrator
from rival_search_mcp.core.scientific.datasets.providers.kaggle import KaggleDatasetProvider
from rival_search_mcp.core.scientific.search.orchestrator import AcademicSearchOrchestrator
from rival_search_mcp.core.search.core.multi_engines import SearchEngineError
from rival_search_mcp.core.search.engines.bing.bing_engine import BingSearchEngine
from rival_search_mcp.core.search.engines.duckduckgo.duckduckgo_engine import (
    DuckDuckGoSearchEngine,
)
from rival_search_mcp.core.search.engines.wikipedia.wikipedia_engine import WikipediaSearchEngine
from rival_search_mcp.core.search.redirects import unwrap_redirect
from rival_search_mcp.server import app as server_app
from rival_search_mcp.tools import limits
from rival_search_mcp.tools.github_tool import register_github_tools
from rival_search_mcp.tools.multi_search import MultiSearchOrchestrator
from rival_search_mcp.tools.scientific import register_scientific_tools
from rival_search_mcp.tools.search import register_search_tools
from rival_search_mcp.utils import clean_html_to_markdown
from rival_search_mcp.utils.query import normalize_search_query, query_keywords

# A separate app for tool calls: the real one shares a 100-requests-a-minute
# limit across the whole test run.
app = FastMCP("search-tests", mask_error_details=True)
register_search_tools(app)
register_scientific_tools(app)
register_github_tools(app)

DOCS_URL = "https://docs.python.org/3/library/asyncio.html"
REMOVED_SOURCES = (
    "yahoo",
    "mojeek",
    "guardian",
    "dataverse",
    "gdelt",
    "producthunt",
    "product hunt",
    "lemmy",
)


def ddg_page(url=DOCS_URL):
    return (
        '<div id="links" class="results"><div class="result web-result">'
        f'<h2><a class="result__a" href="//duckduckgo.com/l/?uddg={url}&rut=x">asyncio docs</a></h2>'
        '<a class="result__snippet">The python asyncio library.</a></div></div>'
    )


def bing_feed(*items):
    """A Bing RSS result page of (title, link, description) items."""
    entries = "".join(
        f"<item><title>{title}</title><link>{link}</link>"
        f"<description>{description}</description></item>"
        for title, link, description in items
    )
    return (
        '<?xml version="1.0" encoding="utf-8" ?><rss version="2.0"><channel>'
        f"<title>Bing: q</title><link>https://www.bing.com/search?q=q</link>{entries}"
        "</channel></rss>"
    )


def bing_hit(link="https://realpython.com/async-io-python/"):
    return bing_feed(("Python asyncio walkthrough", link, "How python asyncio works."))


DDG_CHALLENGE = '<form id="challenge-form"><div class="anomaly-modal__modal">bots</div></form>'
DDG_NO_RESULTS = (
    '<div id="links" class="results"><div class="result results_links web-result result--no-result">'
    '<div class="no-results__container result__title">No results found for zzz</div></div></div>'
)
WIKI_JSON = json.dumps({"query": {"search": [{"title": "Who's who?", "pageid": 7}]}})
WIKI_EMPTY = json.dumps({"query": {"search": []}})


class FakePage:
    """What the engines use of a Scrapling response."""

    def __init__(self, html, status=200):
        self.status = status
        self.body = html.encode()
        self.text = html

    def css(self, query):
        # Parsed on demand: a feed or JSON body is not HTML.
        return Selector(content=self.text or "<html></html>").css(query)


def working_engines():
    return {
        "duckduckgo": FakePage(ddg_page()),
        "bing": FakePage(bing_hit()),
        "wikipedia": FakePage(WIKI_JSON),
    }


def blocked_engines():
    return {
        "duckduckgo": FakePage(DDG_CHALLENGE, 202),
        "bing": FakePage("<html><body>verify you are human</body></html>"),
        "wikipedia": FakePage("", 429),
    }


class FakeCache:
    def __init__(self):
        self.stored = {}

    async def get(self, key):
        return self.stored.get(key)

    async def set(self, key, value, ttl_seconds=None):
        self.stored[key] = value
        return True


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to open a network connection")

    async def refuse_async(*args, **kwargs):
        refuse()

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(AsyncFetcher, "get", refuse_async)
    monkeypatch.setattr("rival_search_mcp.utils.scrapling_client.fetch_html", refuse_async)


@pytest.fixture
def cache(monkeypatch):
    fake = FakeCache()
    monkeypatch.setattr("rival_search_mcp.core.cache.cache_manager.get_cache_manager", lambda: fake)
    return fake


def serve(monkeypatch, pages):
    """Answer each engine's request with its page; record what was asked."""
    asked = []

    def page_for(url):
        host = urlparse(url).hostname
        return next(page for name, page in pages.items() if name in host)

    async def get(url, **kwargs):  # the browser fetcher
        asked.append((url, kwargs))
        return page_for(url)

    async def api_get(self, url, params=None, **kwargs):  # a plain client: APIs and feeds
        asked.append((str(url), {"params": params, "headers": dict(self.headers)}))
        page = page_for(str(url))
        return httpx.Response(page.status, text=page.text, request=httpx.Request("GET", url))

    monkeypatch.setattr(AsyncFetcher, "get", get)
    monkeypatch.setattr(httpx.AsyncClient, "get", api_get)
    return asked


def serve_pages(monkeypatch, html_for):
    """Stand in for reading result pages; record the URLs read."""
    read = []

    async def fetch_html(url, **kwargs):
        read.append(url)
        return html_for(url)

    monkeypatch.setattr("rival_search_mcp.utils.scrapling_client.fetch_html", fetch_html)
    return read


def serve_api(monkeypatch, respond):
    """Stand in for httpx GETs; record what was asked."""
    asked = []

    async def get(self, url, params=None, **kwargs):
        asked.append((str(url), params))
        response = respond(str(url))
        response.request = httpx.Request("GET", url)
        return response

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    return asked


async def call(tool, arguments):
    async with Client(app) as client:
        result = await client.call_tool(tool, arguments, raise_on_error=False)
    return result.is_error, result.content[0].text


# ── engines: failure versus nothing found ────────────────────────────────────


@pytest.mark.parametrize(
    "engine, name, empty_page, blocked_page",
    [
        (
            DuckDuckGoSearchEngine,
            "duckduckgo",
            FakePage(DDG_NO_RESULTS),
            FakePage(DDG_CHALLENGE, 202),
        ),
        (
            BingSearchEngine,
            "bing",
            FakePage(bing_feed()),
            FakePage("<html><body>verify you are human</body></html>"),
        ),
        (
            WikipediaSearchEngine,
            "wikipedia",
            FakePage(WIKI_EMPTY),
            FakePage('{"error": {"code": "maxlag"}}'),
        ),
    ],
)
async def test_engine_tells_a_block_from_an_empty_page(
    monkeypatch, engine, name, empty_page, blocked_page
):
    serve(monkeypatch, {name: empty_page})
    assert await engine().search("zzz") == []

    serve(monkeypatch, {name: blocked_page})
    with pytest.raises(SearchEngineError):
        await engine().search("zzz")


async def test_duckduckgo_sends_the_whole_query(monkeypatch):
    asked = serve(monkeypatch, {"duckduckgo": FakePage(ddg_page())})
    query = "C# async & AT&T 100%"

    await DuckDuckGoSearchEngine().search(query)

    assert parse_qs(urlparse(asked[0][0]).query) == {"q": [query]}


async def test_wikipedia_title_is_encoded_in_the_url(monkeypatch):
    serve(monkeypatch, {"wikipedia": FakePage(WIKI_JSON)})

    results = await WikipediaSearchEngine().search("who")

    assert results[0].url == "https://en.wikipedia.org/wiki/Who's_who%3F"


def test_only_search_engine_redirects_are_unwrapped():
    unwrap = unwrap_redirect

    for url in (
        "https://go.dev/doc?url=https://other.example/",
        "https://www.google.com/maps?to=Calgary",
        "https://www.mongodb.com/redirect?target=https://other.example/",
    ):
        assert unwrap(url) == url
    assert unwrap(f"https://duckduckgo.com/l/?uddg={DOCS_URL}") == DOCS_URL
    encoded = quote(DOCS_URL, safe="")
    assert unwrap(f"https://www.bing.com/news/apiclick.aspx?url={encoded}&c=1") == DOCS_URL


# ── engines: what is read from a result ──────────────────────────────────────


@pytest.mark.parametrize(
    "engine, name, page",
    [
        (
            DuckDuckGoSearchEngine,
            "duckduckgo",
            (
                '<div class="result"><a class="result__a" href="https://example.org/">'
                "<b>Python</b>'s <b>asyncio</b></a>"
                '<a class="result__snippet"><b>Python</b>\'s <b>asyncio</b> library.</a></div>'
            ),
        ),
    ],
)
async def test_highlighted_words_are_part_of_the_title_and_snippet(monkeypatch, engine, name, page):
    serve(monkeypatch, {name: FakePage(page)})

    result = (await engine().search("asyncio"))[0]

    assert result.title == "Python's asyncio"
    assert result.description == "Python's asyncio library."


async def test_bing_reads_its_feed(monkeypatch):
    feed = bing_feed(
        ("Model Context Protocol", "https://modelcontextprotocol.io/", "The &amp; standard."),
        ("MCP on GitHub", "https://github.com/modelcontextprotocol?a=1&amp;b=2", "Code."),
        ("Third", "https://example.org/3", ""),
    )
    asked = serve(monkeypatch, {"bing": FakePage(feed)})

    results = await BingSearchEngine().search("model context protocol", num_results=2)

    assert [(r.title, r.url, r.description, r.position) for r in results] == [
        ("Model Context Protocol", "https://modelcontextprotocol.io/", "The & standard.", 1),
        ("MCP on GitHub", "https://github.com/modelcontextprotocol?a=1&b=2", "Code.", 2),
    ]
    url, sent = asked[0]
    assert url == "https://www.bing.com/search"
    # Exactly these: adding a market or language makes Bing answer about one word.
    assert sent["params"] == {"q": "model context protocol", "format": "rss", "count": 2}
    assert sent["headers"]["user-agent"].startswith("RivalSearchMCP/1.0 (+https://")


@pytest.mark.parametrize(
    "page, reason",
    [
        (FakePage("<html><body>consent</body></html>"), "not a feed"),
        (FakePage(""), "not a feed"),
        (FakePage(bing_feed(), 429), "HTTP 429"),
    ],
)
async def test_bing_answers_that_are_not_a_feed_are_failures(monkeypatch, page, reason):
    serve(monkeypatch, {"bing": page})

    with pytest.raises(SearchEngineError, match=reason):
        await BingSearchEngine().search("asyncio")


async def test_a_page_two_engines_return_is_listed_once(monkeypatch):
    serve(monkeypatch, working_engines() | {"bing": FakePage(bing_hit(DOCS_URL))})

    data = await MultiSearchOrchestrator().search_all_engines("python asyncio")

    for name in ("duckduckgo", "bing"):
        assert data["results"][name]["results"][0]["url"] == DOCS_URL
    assert [r["url"] for r in data["merged_results"]].count(DOCS_URL) == 1


async def test_duckduckgo_link_is_decoded_once(monkeypatch):
    target = "https://example.org/a?q=x%26y&path=%2Fz"
    serve(monkeypatch, {"duckduckgo": FakePage(ddg_page(quote(target, safe="")))})

    results = await DuckDuckGoSearchEngine().search("asyncio")

    assert results[0].url == target


# ── web_search ───────────────────────────────────────────────────────────────


async def test_merged_results_are_kept_apart_from_the_engines(monkeypatch):
    # duckduckgo and bing return the same page.
    serve(monkeypatch, working_engines() | {"bing": FakePage(bing_hit(DOCS_URL))})

    data = await MultiSearchOrchestrator().search_all_engines("python asyncio")

    assert list(data["results"]) == ["duckduckgo", "bing", "wikipedia"]
    assert [r["engine"] for r in data["merged_results"]] == ["DuckDuckGo", "Wikipedia"]
    assert data["summary"]["total_results"] == 2
    assert data["summary"]["results_before_dedup"] == 3
    assert data["summary"]["successful_engines"] == 3


async def test_an_engine_that_is_refused_is_listed_with_the_reason(monkeypatch):
    serve(monkeypatch, working_engines() | {"bing": FakePage("", 403)})

    data = await MultiSearchOrchestrator().search_all_engines("python asyncio")

    assert data["failed_sources"] == [{"source": "bing", "reason": "HTTP 403"}]
    assert data["summary"]["successful_engines"] == 2


async def test_every_engine_failing_is_an_error_and_is_not_cached(monkeypatch, cache):
    serve(monkeypatch, blocked_engines())

    is_error, text = await call("web_search", {"query": "python asyncio"})

    assert is_error
    for name in blocked_engines():
        assert name in text
    assert "HTTP 202" in text
    assert cache.stored == {}


async def test_nothing_found_is_an_error_and_is_not_cached(monkeypatch, cache):
    pages = blocked_engines() | {"wikipedia": FakePage(WIKI_EMPTY)}
    serve(monkeypatch, pages)

    is_error, text = await call("web_search", {"query": "zzz"})

    assert is_error
    assert "no results" in text and "bing" in text
    assert cache.stored == {}


async def test_only_a_complete_answer_is_cached(monkeypatch, cache):
    serve(monkeypatch, working_engines() | {"bing": FakePage("", 500)})
    is_error, _ = await call("web_search", {"query": "python asyncio"})
    assert not is_error
    assert cache.stored == {}

    serve(monkeypatch, working_engines())
    is_error, text = await call("web_search", {"query": "python asyncio"})
    assert not is_error
    assert "Deduplicated" not in text
    assert len(cache.stored) == 1


async def test_default_call_reads_no_result_pages(monkeypatch, cache):
    serve(monkeypatch, working_engines())
    read = serve_pages(monkeypatch, lambda url: "<main>" + "text " * 200 + "</main>")

    is_error, _ = await call("web_search", {"query": "python asyncio"})

    assert not is_error
    assert read == []


async def test_extract_content_adds_an_excerpt_on_every_call(monkeypatch):
    serve(monkeypatch, working_engines())
    serve_pages(monkeypatch, lambda url: "<main>" + "asyncio " * 200 + "</main>")
    orchestrator = MultiSearchOrchestrator()

    for _ in range(2):
        data = await orchestrator.search_all_engines("python asyncio", extract_content=True)

        duckduckgo = data["results"]["duckduckgo"]["results"][0]
        assert duckduckgo["excerpt"].startswith("asyncio asyncio")
        assert len(duckduckgo["excerpt"]) == 500
        bing = data["results"]["bing"]["results"][0]
        assert bing["real_url"] == "https://realpython.com/async-io-python/"


async def test_web_search_takes_only_these_parameters():
    async with Client(app) as client:
        tools = await client.list_tools()
    schema = next(t.input_schema for t in tools if t.name == "web_search")
    assert set(schema["properties"]) == {"query", "num_results", "extract_content"}


async def test_wikipedia_is_asked_by_a_client_that_says_who_it_is(monkeypatch):
    asked = serve(monkeypatch, {"wikipedia": FakePage(WIKI_JSON)})

    results = await WikipediaSearchEngine().search("model context protocol", num_results=5)

    assert [r.title for r in results] == ["Who's who?"]
    url, sent = asked[0]
    assert url == "https://en.wikipedia.org/w/api.php"
    assert sent["headers"]["user-agent"].startswith("RivalSearchMCP/1.0 (+https://")
    assert sent["params"]["srsearch"] == "model context protocol"


async def test_wikipedia_refusing_is_a_failure_with_its_status(monkeypatch):
    serve(monkeypatch, {"wikipedia": FakePage("Please set a user agent", 403)})

    with pytest.raises(SearchEngineError, match="HTTP 403"):
        await WikipediaSearchEngine().search("model context protocol")


@pytest.mark.parametrize("query", ["connection_timeout=30", "open (", "CI/CD pipelines"])
async def test_ordinary_queries_reach_the_engines_unchanged(monkeypatch, cache, query):
    asked = serve(monkeypatch, working_engines() | {"bing": FakePage("", 500)})

    is_error, _ = await call("web_search", {"query": query})

    assert not is_error
    sent = [kwargs["params"]["q"] for url, kwargs in asked if "bing" in url]
    assert sent == [query]


def test_punctuation_is_not_part_of_a_keyword():
    assert query_keywords("what is kubernetes?") == {"kubernetes"}


def test_short_meaningful_words_survive_query_shortening():
    assert normalize_search_query("how to build AI agents in Go quickly") == "build AI agents Go"


# ── time limits ──────────────────────────────────────────────────────────────


async def test_an_engine_past_its_deadline_is_timed_out_while_the_others_answer(monkeypatch, cache):
    monkeypatch.setattr(limits, "SOURCE_TIMEOUT_SECONDS", 0.1)
    serve(monkeypatch, working_engines())
    answer = httpx.AsyncClient.get

    async def get(self, url, **kwargs):
        if "bing" in str(url):
            await asyncio.sleep(30)
        return await answer(self, url, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    is_error, text = await asyncio.wait_for(call("web_search", {"query": "python asyncio"}), 5)

    assert not is_error
    assert "**bing** could not be read: timed out" in text
    assert "duckduckgo, wikipedia" in text
    assert cache.stored == {}


@pytest.mark.parametrize("limit", ["WORK_BUDGET_SECONDS", "SOURCE_TIMEOUT_SECONDS"])
async def test_pages_not_read_in_time_are_counted_and_the_rest_kept(monkeypatch, cache, limit):
    """The budget for all the reading, and the deadline for one page."""
    monkeypatch.setattr(limits, limit, 0.3)
    serve(monkeypatch, working_engines())

    async def fetch_html(url, **kwargs):
        if "realpython" in url:
            await asyncio.sleep(30)
        return "<main>" + "asyncio " * 200 + "</main>"

    monkeypatch.setattr("rival_search_mcp.utils.scrapling_client.fetch_html", fetch_html)
    # Wikipedia's excerpt comes from its API, which answers at once here.
    monkeypatch.setattr(
        WikipediaSearchEngine, "_get_article_extract", lambda self, page_id: asyncio.sleep(0, "x")
    )

    is_error, text = await asyncio.wait_for(
        call("web_search", {"query": "python asyncio", "extract_content": True}), 5
    )

    assert not is_error
    assert "**1 of 3 result pages were not read in time**" in text
    assert text.count("**Excerpt:**") == 2
    assert cache.stored == {}


async def test_a_scientific_source_past_its_deadline_is_reported(monkeypatch):
    monkeypatch.setattr(limits, "SOURCE_TIMEOUT_SECONDS", 0.1)

    async def get(self, url, params=None, **kwargs):
        if "crossref" in str(url):
            await asyncio.sleep(30)
        response = httpx.Response(200, json={"results": [{"title": "A paper"}]})
        response.request = httpx.Request("GET", url)
        return response

    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    is_error, text = await asyncio.wait_for(
        call(
            "scientific_research",
            {"operation": "academic_search", "query": "paper", "sources": ["openalex", "crossref"]},
        ),
        5,
    )

    assert not is_error
    assert "A paper" in text
    assert "**crossref** could not be read: timed out" in text


async def test_github_past_its_deadline_is_an_error_that_says_so(monkeypatch):
    monkeypatch.setattr(limits, "SOURCE_TIMEOUT_SECONDS", 0.1)

    async def get(self, url, **kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    is_error, text = await asyncio.wait_for(call("github_search", {"query": "mcp"}), 5)

    assert is_error
    assert "timed out" in text


async def test_no_tool_timeout_is_above_the_limit():
    names = (
        "web_search",
        "social_search",
        "news_aggregation",
        "scientific_research",
        "github_search",
    )
    for name in names:
        tool = await server_app.get_tool(name)
        assert tool.timeout == limits.TOOL_TIMEOUT_SECONDS, name


# ── removed sources ──────────────────────────────────────────────────────────


async def test_removed_sources_are_in_no_tool_schema_or_description():
    async with Client(server_app) as client:
        tools = await client.list_tools()

    for tool in tools:
        published = json.dumps(tool.model_dump(mode="json")).lower()
        for source in REMOVED_SOURCES:
            assert source not in published, f"{tool.name} mentions {source}"


async def test_removed_sources_are_in_no_web_search_output(monkeypatch, cache):
    asked = serve(monkeypatch, working_engines())

    is_error, text = await call("web_search", {"query": "python asyncio"})

    assert not is_error
    for source in REMOVED_SOURCES:
        assert source not in text.lower()
        assert not [url for url, _ in asked if source in url]


# ── page to markdown ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("html", ["", "<!DOCTYPE html>", "<!-- only a comment -->"])
def test_a_page_with_no_text_is_empty_markdown(html):
    assert clean_html_to_markdown(html) == ""


def test_scripts_and_styles_do_not_leak_into_markdown():
    html = (
        "<html><head><style>.a{color:red}</style></head><body>"
        "<script>var secret = 1;</script><nav>Menu</nav><p>Hello <b>there</b></p>"
        '<script type=\'application/ld+json\'>{"@type": "x"}</script></body></html>'
    )

    markdown = clean_html_to_markdown(html)

    for leaked in ("color:red", "secret", "@type"):
        assert leaked not in markdown
    assert "Menu" in markdown and "Hello **there**" in markdown


# ── scientific_research ──────────────────────────────────────────────────────


def stub_providers(monkeypatch, orchestrator_class, per_source=2, **overrides):
    """Replace every provider's search; record which were asked."""
    asked = []

    def searcher(name):
        async def search(query, limit, **kwargs):
            asked.append(name)
            if name in overrides:
                return overrides[name]
            return [
                {
                    "title": f"{name} result {i}",
                    "url": f"https://{name}.example/{i}",
                    "source": name,
                }
                for i in range(per_source)
            ]

        return search

    for name, provider in orchestrator_class().providers.items():
        search = searcher(name)
        monkeypatch.setattr(
            type(provider),
            "search",
            lambda self, query, limit, _search=search, **kw: _search(query, limit, **kw),
        )
    return asked


async def test_dataset_discovery_asks_every_provider_by_default(monkeypatch):
    asked = stub_providers(monkeypatch, DatasetDiscoveryOrchestrator)

    is_error, text = await call(
        "scientific_research", {"operation": "dataset_discovery", "query": "images"}
    )

    assert not is_error
    assert sorted(asked) == ["huggingface", "kaggle", "zenodo"]
    assert "kaggle result 0" in text


# The fields Kaggle's list endpoint sends, with made-up values.
KAGGLE_ITEM = {
    "id": 1,
    "ref": "someone/climate-readings",
    "title": "Climate readings",
    "titleNullable": "Climate readings",
    "subtitle": "Monthly surface temperature",
    "ownerName": "Someone",
    "url": "https://www.kaggle.com/datasets/someone/climate-readings",
    "licenseName": "CC0: Public Domain",
    "totalBytes": 34794,
    "downloadCount": 20,
    "voteCount": 3,
    "lastUpdated": "2024-02-22T08:53:54.627Z",
    "tags": [{"name": "weather and climate", "ref": "weather and climate"}],
}


async def test_kaggle_is_asked_for_a_page_and_the_limit_is_applied_here(monkeypatch):
    asked = serve_api(monkeypatch, lambda url: httpx.Response(200, json=[KAGGLE_ITEM] * 20))

    datasets = await KaggleDatasetProvider().search("climate", 3)

    assert asked == [
        ("https://www.kaggle.com/api/v1/datasets/list", {"search": "climate", "page": 1})
    ]
    assert len(datasets) == 3
    assert datasets[0] == {
        "id": 1,
        "title": "Climate readings",
        "description": "Monthly surface temperature",
        "owner_name": "Someone",
        "url": "https://www.kaggle.com/datasets/someone/climate-readings",
        "license": "CC0: Public Domain",
        "size_bytes": 34794,
        "download_count": 20,
        "vote_count": 3,
        "last_updated": "2024-02-22T08:53:54.627Z",
        "tags": ["weather and climate"],
        "source": "kaggle",
    }


async def test_the_published_source_lists_are_the_ones_searched():
    async with Client(server_app) as client:
        tools = {t.name: t.input_schema["properties"] for t in await client.list_tools()}

    platforms = tools["social_search"]["platforms"]["anyOf"][0]["items"]["enum"]
    assert platforms == [
        "reddit",
        "hackernews",
        "devto",
        "stackoverflow",
        "bluesky",
        "lobsters",
    ]
    sources = tools["scientific_research"]["sources"]["anyOf"][0]["items"]["enum"]
    assert sources == [
        "openalex",
        "crossref",
        "arxiv",
        "pubmed",
        "europepmc",
        "kaggle",
        "huggingface",
        "zenodo",
    ]


async def test_academic_limit_is_shared_between_sources(monkeypatch):
    stub_providers(monkeypatch, AcademicSearchOrchestrator, per_source=5)

    papers = await AcademicSearchOrchestrator().search_academic_papers(
        "zz", ["openalex", "crossref"], limit=4
    )

    assert [p["title"] for p in papers] == [
        "openalex result 0",
        "crossref result 0",
        "openalex result 1",
        "crossref result 1",
    ]


async def test_dataset_limit_is_shared_between_sources(monkeypatch):
    stub_providers(monkeypatch, DatasetDiscoveryOrchestrator, per_source=5)

    datasets, failed = await DatasetDiscoveryOrchestrator().search_datasets(
        "zz", ["kaggle", "zenodo"], limit=4
    )

    assert [d["source"] for d in datasets] == ["kaggle", "zenodo", "kaggle", "zenodo"]
    assert failed == []


async def test_a_single_paper_is_not_filtered_away(monkeypatch):
    paper = {"title": "Unrelated title", "source": "openalex"}
    stub_providers(monkeypatch, AcademicSearchOrchestrator, openalex=[paper])

    papers = await AcademicSearchOrchestrator().search_academic_papers("transformers", ["openalex"])

    assert papers == [paper]


async def test_hyphenated_keywords_match(monkeypatch):
    match = {"title": "Self-attention networks", "source": "openalex"}
    other = {"title": "Soil chemistry", "source": "openalex"}
    stub_providers(monkeypatch, AcademicSearchOrchestrator, openalex=[match, other])

    papers = await AcademicSearchOrchestrator().search_academic_papers(
        "self-attention", ["openalex"]
    )

    assert papers == [match]


@pytest.mark.parametrize("operation", ["academic_search", "dataset_discovery"])
async def test_every_source_failing_is_an_error(monkeypatch, operation):
    serve_api(monkeypatch, lambda url: httpx.Response(503))

    is_error, text = await call("scientific_research", {"operation": operation, "query": "x"})

    assert is_error
    assert "no source could answer" in text and "HTTP 503" in text


async def test_a_failed_source_is_reported_beside_the_others(monkeypatch):
    def respond(url):
        if "openalex" in url:
            return httpx.Response(200, json={"results": [{"title": "A paper"}]})
        if "crossref" in url:
            raise httpx.ConnectTimeout("slow")
        return httpx.Response(200, text="<html>maintenance")

    asked = serve_api(monkeypatch, respond)

    papers, failed = await AcademicSearchOrchestrator().search(
        "paper", ["openalex", "crossref", "arxiv"]
    )

    assert [p["title"] for p in papers] == ["A paper"]
    assert failed == [
        {"source": "crossref", "reason": "timed out"},
        {"source": "arxiv", "reason": "unreadable response (ParseError)"},
    ]
    assert all(url.startswith("https://") for url, _ in asked)


@pytest.mark.parametrize("source", ["semanticscholar", "kaggle"])
async def test_a_source_the_operation_does_not_have_is_an_error(monkeypatch, source):
    is_error, text = await call(
        "scientific_research",
        {"operation": "academic_search", "query": "x", "sources": [source]},
    )

    assert is_error
    assert source in text


async def test_literature_review_prompt_keeps_to_the_tool_limit():
    async with Client(server_app) as client:
        with pytest.raises(Exception, match="less than or equal to 50"):
            await client.get_prompt(
                "academic_literature_review", {"research_question": "x", "max_papers": 100}
            )


# ── github_search ────────────────────────────────────────────────────────────


REPO = {"full_name": "octo/notebooks", "html_url": "https://github.com/octo/notebooks"}


async def test_github_rate_limit_is_an_error_that_says_when_it_lifts(monkeypatch):
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1798329600"}
    serve_api(monkeypatch, lambda url: httpx.Response(403, headers=headers))

    is_error, text = await call("github_search", {"query": "mcp"})

    assert is_error
    assert "rate limit" in text and "resets at 2026-12-27 00:00:00 UTC" in text


@pytest.mark.parametrize(
    "response, expected",
    [
        (httpx.Response(502), "HTTP 502"),
        (httpx.Response(200, json={"items": []}), "no repositories"),
    ],
)
async def test_github_failure_and_empty_answer_are_errors(monkeypatch, response, expected):
    serve_api(monkeypatch, lambda url: response)

    is_error, text = await call("github_search", {"query": "mcp"})

    assert is_error
    assert expected in text


async def test_github_requests_are_not_counted_here(monkeypatch):
    """GitHub enforces its own limit; a count kept here would be one instance's."""
    asked = serve_api(monkeypatch, lambda url: httpx.Response(200, json={"items": [REPO]}))
    github = GitHubSearch()

    for _ in range(61):
        assert await github.search_repositories("mcp")

    assert len(asked) == 61


async def test_github_language_with_a_space_is_one_term(monkeypatch):
    asked = serve_api(monkeypatch, lambda url: httpx.Response(200, json={"items": [REPO]}))

    is_error, _ = await call("github_search", {"query": "ml", "language": "Jupyter Notebook"})

    assert not is_error
    assert asked[0][1]["q"] == 'ml language:"Jupyter Notebook"'


@pytest.mark.parametrize("arguments", [{"max_results": 100}, {"sort": "best"}])
async def test_github_rejects_values_it_cannot_honour(monkeypatch, arguments):
    serve_api(monkeypatch, lambda url: httpx.Response(200, json={"items": [REPO]}))

    is_error, _ = await call("github_search", {"query": "mcp"} | arguments)

    assert is_error


async def test_github_keeps_the_results_when_only_the_readme_fails(monkeypatch):
    def respond(url):
        if url.endswith("/readme"):
            return httpx.Response(429, headers={"retry-after": "60"})
        return httpx.Response(200, json={"items": [REPO]})

    serve_api(monkeypatch, respond)
    rendered = []
    monkeypatch.setattr(
        "rival_search_mcp.tools.github_tool.format_github_markdown",
        lambda query, repositories: rendered.extend(repositories) or "rendered",
    )

    is_error, text = await call("github_search", {"query": "mcp", "include_readme": True})

    assert not is_error
    assert "retry in 60 seconds" in rendered[0]["readme_error"]
    assert "**README of octo/notebooks not included:**" in text
