"""
Offline tests for social search, news aggregation, quality scoring, conflict
detection and the markdown formatters.

No test opens a connection: every HTTP path is replaced by default, and each
test supplies the bodies it needs.
"""

import asyncio
import json
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from rival_search_mcp.core.conflict import find_conflicts
from rival_search_mcp.core.news import NewsAggregator, aggregator
from rival_search_mcp.core.quality import assess_results, score_url, summarize_quality
from rival_search_mcp.core.quality.score import _parse_date
from rival_search_mcp.core.social import (
    DevToSearch,
    HackerNewsSearch,
    LobstersSearch,
    RedditSearch,
)
from rival_search_mcp.core.social.errors import SourceFailed
from rival_search_mcp.tools import limits
from rival_search_mcp.tools.news import register_news_tools
from rival_search_mcp.tools.social_media import register_social_media_tools
from rival_search_mcp.utils.markdown_formatter import (
    format_academic_search_markdown,
    format_dataset_discovery_markdown,
    format_github_markdown,
    format_social_media_markdown,
)

# A separate app: the real one shares a 100-requests-a-minute limit across the
# whole test run.
app = FastMCP("social-news-tests", mask_error_details=True)
register_social_media_tools(app)
register_news_tools(app)

NEWS_METHODS = ("_google_news", "_bing_news", "_duckduckgo_news")


class Web:
    """The only network the code under test can see."""

    def __init__(self):
        self.routes = {}  # substring of the URL -> (status, body)
        self.requests = []
        self.hanging = set()  # substrings of URLs that never answer
        self.delays = {}  # substring of the URL -> seconds before it answers

    async def wait_if_hanging(self, url: str):
        if any(fragment in url for fragment in self.hanging):
            await asyncio.sleep(30)
        for fragment, seconds in self.delays.items():
            if fragment in url:
                await asyncio.sleep(seconds)

    def answer(self, url: str):
        self.requests.append(url)
        for fragment, reply in self.routes.items():
            if fragment in url:
                return reply
        return 503, "unavailable"


class _Page:
    def __init__(self, status, body):
        self.status = status
        self.body = body.encode()


@pytest.fixture(autouse=True)
def web(monkeypatch):
    fake = Web()

    async def send(client, request, **kwargs):
        await fake.wait_if_hanging(str(request.url))
        status, body = fake.answer(str(request.url))
        return httpx.Response(status, text=body, request=request)

    async def fetcher_get(url, **kwargs):
        await fake.wait_if_hanging(url)
        return _Page(*fake.answer(url))

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(aggregator.AsyncFetcher, "get", fetcher_get)
    return fake


def rss(*items: str) -> str:
    return f'<rss version="2.0"><channel><title>t</title>{"".join(items)}</channel></rss>'


def item(title: str, link: str, description: str = "") -> str:
    return (
        f"<item><title>{title}</title><link>{link}</link>"
        f"<description>{description}</description></item>"
    )


def articles(source: str, count: int) -> list:
    return [
        {"title": f"{source} story number {n}", "url": f"https://{source}.example/{n}"}
        for n in range(count)
    ]


def stub_news(monkeypatch, outputs: dict):
    """Give each news source a fixed list of articles or an exception."""
    for method in NEWS_METHODS:
        value = outputs.get(method, [])

        async def fake(self, *args, _value=value):
            if isinstance(_value, Exception):
                raise _value
            return _value

        monkeypatch.setattr(NewsAggregator, method, fake)


async def call(tool: str, arguments: dict) -> str:
    async with Client(app) as client:
        result = await client.call_tool(tool, arguments)
    return result.content[0].text


# ---------------------------------------------------------------- news


async def test_news_takes_from_every_source_before_truncating(monkeypatch):
    stub_news(
        monkeypatch,
        {"_google_news": articles("google", 10), "_duckduckgo_news": articles("ddg", 3)},
    )
    found, _ = await NewsAggregator().collect_news("q", max_results=4)
    hosts = [a["url"].split("/")[2] for a in found]
    assert hosts == [
        "google.example",
        "ddg.example",
        "google.example",
        "ddg.example",
    ]


async def test_news_lists_the_sources_that_could_not_be_read(monkeypatch):
    stub_news(
        monkeypatch,
        {"_google_news": articles("google", 1), "_duckduckgo_news": SourceFailed("HTTP 202")},
    )
    text = await call("news_aggregation", {"query": "q"})
    assert "## Source notes" in text
    assert "**duckduckgo_news** could not be read: HTTP 202" in text
    assert "bing_news" not in text  # it answered, with nothing


async def test_news_raises_when_no_source_can_be_read(web):
    # Every request gets a 503.
    with pytest.raises(ToolError) as error:
        await call("news_aggregation", {"query": "q"})
    for source in ("google_news", "bing_news", "duckduckgo_news"):
        assert f"{source}: HTTP 503" in str(error.value)


async def test_news_block_page_is_a_failure_not_an_empty_feed(web):
    web.routes["news.google.com"] = (200, "<html><body>Before you continue</body></html>")
    web.routes["bing.com/news"] = (200, rss())
    web.routes["duckduckgo.com"] = (200, "<html><body>checking your browser</body></html>")
    _, failures = await NewsAggregator().collect_news("q")
    reasons = {f["source"]: f["reason"] for f in failures}
    assert reasons["google_news"] == "unreadable feed"
    assert reasons["duckduckgo_news"].startswith("no readable results on the page")
    assert "bing_news" not in reasons


async def test_an_empty_body_is_an_unreadable_feed(web):
    web.routes["news.google.com"] = (200, "")
    web.routes["bing.com/news"] = (200, "")

    _, failures = await NewsAggregator().collect_news("q")

    reasons = {f["source"]: f["reason"] for f in failures}
    assert reasons["google_news"] == reasons["bing_news"] == "unreadable feed"


async def test_duckduckgo_news_links_point_at_the_article(web):
    href = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa%3Fq%3Dx%2526y&amp;rut=abc"
    web.routes["duckduckgo.com"] = (200, f'<a class="result__a" href="{href}">A headline</a>')
    found, _ = await NewsAggregator().collect_news("q")
    assert [a["url"] for a in found] == ["https://example.org/a?q=x%26y"]


async def test_news_query_parameters_are_encoded_and_bounded(web):
    web.routes["news.google.com"] = (200, rss(item("A headline", "https://example.org/1")))
    await call("news_aggregation", {"query": "a&b", "language": "fr", "country": "CA"})
    google = next(url for url in web.requests if "news.google.com" in url)
    assert "q=a%26b" in google and "ceid=CA%3Afr" in google
    for bad in ({"country": "US&x=1"}, {"language": "english"}, {"max_results": -1}):
        with pytest.raises(ToolError):
            await call("news_aggregation", {"query": "q", **bad})


async def test_bing_news_links_point_at_the_article(web):
    href = (
        "http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;aid="
        "&amp;url=https%3a%2f%2fwww.reuters.com%2fa%3fid%3d1&amp;c=2"
    )
    web.routes["bing.com/news"] = (200, rss(item("A headline", href)))
    found, _ = await NewsAggregator().collect_news("q")
    assert [a["url"] for a in found] == ["https://www.reuters.com/a?id=1"]


async def test_google_news_is_judged_and_deduplicated_by_its_publisher(web):
    link = "https://news.google.com/rss/articles/CBMi?oc=5"
    headline = "Rate decision due"
    google = item(f"{headline} - Reuters", link).replace(
        "</item>", '<source url="https://www.reuters.com">Reuters</source></item>'
    )
    web.routes["news.google.com"] = (200, rss(google))
    found, _ = await NewsAggregator().collect_news("q")

    assert found[0]["url"] == link  # still what the reader clicks
    scored = assess_results(found + [{"title": "Other", "url": "https://news.google.com/x"}])
    assert scored[0]["quality"]["tier"] == "news"
    assert summarize_quality(scored)["independent_domains"] == 2

    web.routes["bing.com/news"] = (200, rss(item(headline, "https://www.reuters.com/a")))
    found, _ = await NewsAggregator().collect_news("q")
    assert len(found) == 1


async def test_news_does_not_count_an_unidentifiable_publisher_as_corroboration(web):
    google = item(
        "Kubernetes pricing changes announced for all users",
        "https://news.google.com/rss/articles/CBMi",
    ).replace("</item>", '<source url="http://[bad">Unknown</source></item>')
    web.routes["news.google.com"] = (200, rss(google))
    web.routes["bing.com/news"] = (
        200,
        rss(
            item("New Kubernetes pricing changes announced", "https://www.reuters.com/a"),
            item("Customers react to Kubernetes pricing changes", "https://apnews.com/b"),
        ),
    )

    text = await call("news_aggregation", {"query": "Kubernetes pricing"})

    assert "**Found 3 news articles**" in text
    assert "2 independent sources" in text
    assert "**Quality:** 40/100 (unknown)\n" in text
    assert text.count("**Quality:** 63/100 (news) · corroborated by 1 other source(s)") == 2


async def test_bing_news_is_labelled_with_the_publisher(web):
    namespace = 'xmlns:News="https://www.bing.com/news/search?q=q&amp;format=rss"'
    named = item("A headline", "https://example.org/1").replace(
        "</item>", "<News:Source>Reuters</News:Source></item>"
    )
    unnamed = item("Another headline", "https://example.org/2")
    web.routes["bing.com/news"] = (200, rss(named, unnamed).replace("<rss ", f"<rss {namespace} "))

    found, _ = await NewsAggregator().collect_news("q")

    assert [a["source"] for a in found] == ["Reuters", "Bing News"]


async def test_a_news_source_past_its_deadline_is_timed_out_while_the_others_answer(
    web, monkeypatch
):
    monkeypatch.setattr(limits, "SOURCE_TIMEOUT_SECONDS", 0.1)
    web.routes["news.google.com"] = (200, rss(item("A headline", "https://example.org/1")))
    web.hanging = {"duckduckgo.com", "bing.com/news"}

    text = await asyncio.wait_for(call("news_aggregation", {"query": "q"}), 5)

    assert "A headline" in text
    assert "**duckduckgo_news** could not be read: timed out" in text
    assert "**bing_news** could not be read: timed out" in text


async def test_news_asks_its_three_sources_and_no_other(web):
    web.routes["news.google.com"] = (200, rss(item("A headline", "https://example.org/1")))

    await call("news_aggregation", {"query": "q"})

    asked = sorted(urlsplit(url).hostname for url in web.requests)
    assert asked == ["html.duckduckgo.com", "news.google.com", "www.bing.com"]


# ---------------------------------------------------------------- social


async def test_social_lists_the_platforms_that_could_not_be_searched(web):
    web.routes["hn.algolia.com"] = (200, json.dumps({"hits": []}))
    text = await call("social_search", {"query": "q", "platforms": ["hackernews", "reddit"]})
    assert "**reddit** could not be read: HTTP 503" in text
    assert "**hackernews**" not in text


async def test_a_platform_past_its_deadline_is_timed_out_while_the_others_answer(web, monkeypatch):
    monkeypatch.setattr(limits, "SOURCE_TIMEOUT_SECONDS", 0.1)
    hit = {"title": "An answer", "objectID": "1", "points": 3}
    web.routes["hn.algolia.com"] = (200, json.dumps({"hits": [hit]}))
    web.hanging = {"stackexchange"}

    text = await asyncio.wait_for(
        call("social_search", {"query": "q", "platforms": ["stackoverflow", "hackernews"]}), 5
    )

    assert "**stackoverflow** could not be read: timed out" in text
    assert "An answer" in text


async def test_social_raises_when_no_platform_can_be_searched(web):
    platforms = [
        "reddit",
        "hackernews",
        "devto",
        "stackoverflow",
        "bluesky",
        "lobsters",
    ]
    with pytest.raises(ToolError) as error:
        await call("social_search", {"query": "q", "platforms": platforms})
    for platform in platforms:
        assert f"{platform}: HTTP 503" in str(error.value)


async def test_lobsters_page_without_a_story_list_is_a_failure(web):
    web.routes["lobste.rs"] = (200, "<html><body>checking your browser</body></html>")
    with pytest.raises(SourceFailed, match="unreadable response"):
        await LobstersSearch().search("q")
    web.routes["lobste.rs"] = (200, '<ol class="stories"></ol>')
    assert await LobstersSearch().search("q") == []


async def test_devto_and_reddit_distinguish_refusal_from_nothing(web):
    with pytest.raises(SourceFailed, match="HTTP 503"):
        await DevToSearch().search("q")
    with pytest.raises(SourceFailed, match="HTTP 503"):
        await RedditSearch().search("q")
    web.routes["dev.to"] = (200, "[]")
    assert await DevToSearch().search("q") == []


async def test_social_reports_exactly_as_many_results_as_it_shows(monkeypatch):
    async def search(self, query, limit=10, **kwargs):
        return [
            {
                "title": f"story {n}",
                "points": 1,
                "num_comments": 0,
                "author": "a",
                "url": "",
                "hn_url": f"https://news.ycombinator.com/item?id={n}",
            }
            for n in range(40)
        ]

    monkeypatch.setattr(HackerNewsSearch, "search", search)
    text = await call(
        "social_search",
        {"query": "q", "platforms": ["hackernews"], "max_results_per_platform": 25},
    )
    assert "**Found 25 results**" in text
    assert text.count("### ") == 25
    assert "Confidence:" in text and "**Quality:**" in text
    for bad in ({"max_results_per_platform": 51}, {"max_results": -1}, {"query": ""}):
        with pytest.raises(ToolError):
            await call("social_search", {"query": "q", "platforms": ["hackernews"], **bad})


async def test_an_unexpected_error_in_one_platform_is_reported_not_emptied(web, monkeypatch):
    web.routes["hn.algolia.com"] = (200, json.dumps({"hits": []}))

    async def search(self, query, **kwargs):
        raise TypeError("a bug")

    monkeypatch.setattr(RedditSearch, "search", search)
    text = await call("social_search", {"query": "q", "platforms": ["hackernews", "reddit"]})
    assert "**reddit** could not be read: unexpected error" in text


# ---------------------------------------------------------------- reddit

# 2026-03-14 12:00 UTC
POSTED = 1_773_489_600


def archive(*posts) -> str:
    return json.dumps({"data": list(posts)})


def post(thread: str, title: str) -> dict:
    return {
        "title": title,
        "permalink": f"/r/Python/comments/{thread}/slug/",
        "subreddit": "Python",
        "score": 512,
        "num_comments": 4,
        "author": "ada",
        "created_utc": POSTED,
        "selftext": "Body kept by the archive.",
    }


async def test_reddit_posts_are_shown_with_their_date_and_numbers(web):
    web.routes["pullpush"] = (200, archive(post("abc123", "Asyncio tips")))

    text = await call("social_search", {"query": "asyncio", "platforms": ["reddit"]})

    assert "**Found 1 results** across 1 platforms" in text
    assert "### 1. [2026-03-14] r/Python: Asyncio tips" in text
    assert "**Posted:** 2026-03-14 | **Score:** 512 | **Comments:** 4 | **Author:** u/ada" in text
    assert "https://www.reddit.com/r/Python/comments/abc123/slug/" in text
    section = text.split("## Reddit Results")[1].split("*Search completed on")[0]
    assert "open in a browser" in section and "login page" in section
    assert "content_operations" not in section


async def test_reddit_asks_only_the_archive_with_its_filters(web):
    web.routes["pullpush"] = (200, archive())

    await RedditSearch().search("asyncio", subreddit="python", time_filter="week", limit=7)

    assert len(web.requests) == 1
    url = urlsplit(web.requests[0])
    assert url.hostname == "api.pullpush.io"
    asked = parse_qs(url.query)
    after = int(asked.pop("after")[0])
    assert abs(after - (time.time() - 604_800)) < 60
    assert asked == {
        "q": ["asyncio"],
        "size": ["7"],
        "sort": ["desc"],
        "sort_type": ["score"],
        "subreddit": ["python"],
    }

    web.requests.clear()
    await RedditSearch().search("asyncio")

    assert "after=" not in web.requests[0] and "subreddit=" not in web.requests[0]


@pytest.mark.parametrize(
    "reply, reason",
    [
        ((503, ""), "HTTP 503"),
        ((200, "<html><title>Welcome to Reddit</title></html>"), "unreadable response"),
        ((200, json.dumps({"error": "busy"})), "unreadable response"),
        (None, "timed out"),
    ],
)
async def test_reddit_fails_when_the_archive_does(web, monkeypatch, reply, reason):
    monkeypatch.setattr(limits, "ARCHIVE_SOURCE_TIMEOUT_SECONDS", 0.2)
    if reply:
        web.routes["pullpush"] = reply
    else:
        web.hanging = {"pullpush"}

    with pytest.raises(ToolError, match=f"reddit: {reason}"):
        await asyncio.wait_for(
            call("social_search", {"query": "asyncio", "platforms": ["reddit"]}), 5
        )


async def test_reddit_alone_is_given_the_longer_archive_limit(web, monkeypatch):
    monkeypatch.setattr(limits, "SOURCE_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(limits, "ARCHIVE_SOURCE_TIMEOUT_SECONDS", 2)
    web.routes["pullpush"] = (200, archive(post("abc123", "A slow answer")))
    web.routes["hn.algolia.com"] = (200, json.dumps({"hits": []}))
    web.delays = {"pullpush": 0.4, "hn.algolia.com": 0.4}

    text = await call("social_search", {"query": "asyncio", "platforms": ["reddit", "hackernews"]})

    assert "A slow answer" in text
    assert "**hackernews** could not be read: timed out" in text


def test_the_archive_limit_is_longer_and_fits_inside_a_tool():
    assert limits.ARCHIVE_SOURCE_TIMEOUT_SECONDS == 30
    assert limits.SOURCE_TIMEOUT_SECONDS < limits.ARCHIVE_SOURCE_TIMEOUT_SECONDS
    assert limits.ARCHIVE_SOURCE_TIMEOUT_SECONDS < limits.TOOL_TIMEOUT_SECONDS


async def test_reddit_can_be_asked_for_the_last_month(web):
    """How research_topic's entity mode calls it."""
    web.routes["pullpush"] = (200, archive())

    found = await RedditSearch().search(query="Acme", subreddit="all", limit=5, time_filter="month")

    assert found == []
    assert "after=" in web.requests[0]


async def test_default_social_search_leaves_reddit_and_devto_alone(web):
    web.routes["hn.algolia.com"] = (200, json.dumps({"hits": []}))

    await call("social_search", {"query": "q"})

    asked = {urlsplit(url).hostname for url in web.requests}
    assert asked == {"hn.algolia.com", "api.stackexchange.com", "api.bsky.app", "lobste.rs"}
    async with Client(app) as client:
        tools = await client.list_tools()
    schema = next(t for t in tools if t.name == "social_search").input_schema
    described = schema["properties"]["platforms"]["description"]
    assert "Default: hackernews, stackoverflow, bluesky, lobsters." in described
    assert "reddit are searched only when asked for" in described
    assert "add up to 30 seconds" in described


async def test_devto_sends_every_word_to_its_search(web):
    article = {"title": "Async Rust", "url": "https://dev.to/a/async-rust", "tag_list": ["rust"]}
    web.routes["dev.to"] = (200, json.dumps([article]))

    found = await DevToSearch().search("rust async programming", per_page=5)

    assert [a["title"] for a in found] == ["Async Rust"]
    assert len(web.requests) == 1
    url = urlsplit(web.requests[0])
    assert (url.hostname, url.path) == ("dev.to", "/api/articles/search")
    assert parse_qs(url.query) == {"q": ["rust async programming"], "per_page": ["5"]}


async def test_devto_answer_that_is_not_a_list_is_a_failure(web):
    web.routes["dev.to"] = (200, json.dumps({"error": "nope"}))

    with pytest.raises(SourceFailed, match="unreadable response"):
        await DevToSearch().search("rust")


def test_social_next_steps_do_not_promise_that_any_link_can_be_retrieved():
    story = {"title": "t", "points": 1, "num_comments": 0, "author": "a", "hn_url": "u"}
    text = format_social_media_markdown("q", {"hackernews": {"count": 1, "results": [story]}})

    assert "require sign-in and cannot be retrieved" in text
    assert "works on links to public pages" in text
    assert "from discussion URLs" not in text


async def test_reddit_description_says_it_is_an_archive():
    async with Client(app) as client:
        tools = await client.list_tools()
    tool = next(t for t in tools if t.name == "social_search")
    description = " ".join(tool.description.split())
    for claim in (
        "public archive of Reddit (PullPush)",
        "does not serve unauthenticated clients",
        "weeks to months behind",
        "past discussion, not current threads",
        "as recorded by the archive",
    ):
        assert claim in description, claim
    assert "web search" not in description
    time_filter = tool.input_schema["properties"]["time_filter"]["description"]
    assert "by post date" in time_filter and "usually return nothing" in time_filter


# ---------------------------------------------------------------- quality


@pytest.mark.parametrize(
    "value",
    ["Sat, 26 Dec 2026 10:00:00 GMT", "26 Dec 2026 10:00:00 +0000"],
)
def test_feed_date_formats_keep_the_day(value):
    parsed = _parse_date(value)
    assert parsed == datetime(2026, 12, 26, 10, tzinfo=UTC)


@pytest.mark.parametrize("key", ["created_at", "created_utc", "creation_date", "updated_at"])
def test_provider_date_fields_are_read(key):
    value = 1_700_000_000 if key in ("created_utc", "creation_date") else "2023-11-14T22:00:00Z"
    signals = score_url("https://example.org", {key: value}).signals
    assert signals["published"].startswith("2023-11-14")


@pytest.mark.parametrize("url", ["https://who.int/news", "https://un.org/", "https://europa.eu/x"])
def test_bare_government_domains_are_primary(url):
    assert score_url(url).tier.value == "primary"


def test_one_shared_word_is_not_corroboration():
    scored = assess_results(
        [
            {"title": "Kubernetes", "url": "https://a.example/1"},
            {"title": "Kubernetes pricing changes announced", "url": "https://b.example/2"},
            {"title": "Acme announces Kubernetes pricing changes", "url": "https://c.example/3"},
        ]
    )
    counts = [r["quality"]["signals"]["corroboration"] for r in scored]
    assert counts == [0, 1, 1]


@pytest.mark.parametrize("bad_url", ["http://[bad", "/relative", ""])
@pytest.mark.parametrize(
    "match", [{"title": "Kubernetes pricing changes announced"}, {"doi": "10.1234/example"}]
)
def test_unknown_domains_do_not_corroborate_results(bad_url, match):
    scored = assess_results(
        [
            {"url": bad_url, **match},
            {"url": "https://a.example/1", **match},
            {"url": "https://b.example/2", **match},
            {"url": "https://a.example/3", **match},
        ],
        skip_bad_urls=True,
    )

    assert [r["quality"]["signals"]["corroboration"] for r in scored] == [0, 1, 1, 1]


def test_a_bad_link_from_a_source_does_not_lose_the_other_results():
    results = [{"title": "a", "url": "http://[bad"}, {"title": "b", "url": "https://nist.gov/b"}]

    scored = assess_results(results, skip_bad_urls=True)

    assert [r["quality"]["tier"] for r in scored] == ["unknown", "primary"]
    assert summarize_quality(scored)["independent_domains"] == 1
    # A URL the caller typed is still reported.
    with pytest.raises(ValueError):
        assess_results(results)


# ---------------------------------------------------------------- conflicts


def test_negation_is_matched_as_whole_words():
    claim = "the drug is safe"
    now_safe = find_conflicts(["the drug is safe", "the drug is now safe"], claim=claim)
    assert now_safe.conflicts == []
    assert now_safe.agreements[0]["sources"] == [0, 1]

    for wording in ("notably", "known to be", "north of"):
        report = find_conflicts(["the drug is safe", f"the drug is {wording} safe"], claim=claim)
        assert report.conflicts == [], wording

    not_safe = find_conflicts(["the drug is safe", "the drug is not safe"], claim=claim)
    assert [c.type.value for c in not_safe.conflicts] == ["polarity"]

    unsafe = find_conflicts(["the drug is safe", "the drug is unsafe"], claim=claim)
    assert unsafe.agreements == []


def test_conflict_report_is_bounded_on_long_number_heavy_texts():
    def page(offset: int) -> str:
        return " ".join(
            f"Acme Robotics quarterly revenue reached {offset + n * 7} million in {1950 + n % 70}."
            for n in range(150)
        )

    claim = "Acme is profitable"
    report = find_conflicts(
        [f"{claim}. {page(100)}", f"Acme is not profitable. {page(9000)}"], claim=claim
    )
    assert len(report.conflicts) == 10
    assert report.omitted_count > 0
    assert report.conflicts[0].type.value == "polarity"
    assert len(json.dumps([c.as_dict() for c in report.conflicts])) < 8_000


# ---------------------------------------------------------------- formatter


def test_academic_report_shows_the_fields_providers_return():
    paper = {
        "title": "A paper",
        "source": "crossref",
        "citationCount": 41,
        "url": "https://doi.org/10.1/x",
        "year": 2025,
    }
    text = format_academic_search_markdown(
        {
            "status": "success",
            "query": "q",
            "results": assess_results([paper]),
            "metadata": {"confidence": {"confidence": "low", "mean_score": 50}},
        }
    )
    assert "**Found 1 papers** from crossref" in text
    assert "**Citations:** 41" in text
    assert "Confidence:** low" in text and "**Quality:**" in text


def test_dataset_report_shows_the_fields_providers_return():
    kaggle = {
        "title": "Kaggle set",
        "source": "kaggle",
        "owner_name": "ada",
        "size_bytes": 3 * 1024 * 1024,
        "download_count": 7,
        "vote_count": 5,
    }
    hf = {
        "title": "HF set",
        "source": "huggingface",
        "author": "grace",
        "downloads": 901,
        "likes": 12,
    }
    text = format_dataset_discovery_markdown(
        {"status": "success", "query": "q", "datasets": assess_results([kaggle, hf])}
    )
    for expected in (
        "from huggingface, kaggle",
        "**Owner:** ada (kaggle)",
        "**Owner:** grace (huggingface)",
        "**Size:** 3.0 MB",
        "7 downloads",
        "901 downloads",
        "5 upvotes",
        "12 likes",
        "**Quality:**",
    ):
        assert expected in text, expected


def test_readme_cannot_break_out_of_its_preview():
    readme = "intro\n```bash\nmake\n```\nmore"
    repo = {"name": "a/b", "url": "https://github.com/a/b", "readme": readme}
    text = format_github_markdown("q", assess_results([repo]))
    assert "````\nintro" in text and "...\n````" in text
    assert "Confidence:" in text and "**Quality:**" in text
    assert "entity_research" not in text
    assert 'research_topic(mode="entity")' in text


def test_external_post_body_cannot_open_a_fence():
    post = {
        "title": "t",
        "subreddit": "s",
        "score": 1,
        "num_comments": 0,
        "author": "a",
        "url": "https://reddit.com/x",
        "selftext": "```python\nprint(1)",
    }
    text = format_social_media_markdown("q", {"reddit": {"count": 1, "results": [post]}})
    assert "```" not in text
