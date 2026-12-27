"""
Offline tests for content_operations, research_topic, document_analysis,
map_website and the page cache.

No test opens a network connection. Host names resolve from a table and the
two HTTP senders under `public_fetch` are replaced by a fake web, so the real
address check, redirect handling and tool code all run.
"""

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from rival_search_mcp.core.cache import cache_manager
from rival_search_mcp.core.conflict import find_conflicts
from rival_search_mcp.core.conflict.detect import MAX_CONFLICTS
from rival_search_mcp.core.fetch import public_fetch
from rival_search_mcp.core.fetch.public_fetch import (
    FetchedResponse,
    FetchFailed,
    ResponseTooLarge,
)
from rival_search_mcp.core.github_api.search import GitHubSearch
from rival_search_mcp.core.news.aggregator import NEWS_SOURCES, NewsAggregator
from rival_search_mcp.core.pdf import DocumentAnalyzer, analyzer
from rival_search_mcp.core.scientific.search.orchestrator import AcademicSearchOrchestrator
from rival_search_mcp.core.search.core.multi_engines import MultiSearchResult, SearchEngineError
from rival_search_mcp.core.search.engines.bing.bing_engine import BingSearchEngine
from rival_search_mcp.core.search.engines.duckduckgo.duckduckgo_engine import DuckDuckGoSearchEngine
from rival_search_mcp.core.search.engines.wikipedia.wikipedia_engine import WikipediaSearchEngine
from rival_search_mcp.core.social.bluesky import BlueskySearch
from rival_search_mcp.core.social.errors import SourceFailed
from rival_search_mcp.core.social.hackernews import HackerNewsSearch
from rival_search_mcp.core.social.reddit import RedditSearch
from rival_search_mcp.core.social.stackoverflow import StackOverflowSearch
from rival_search_mcp.core.traverse import WebsiteTraverser
from rival_search_mcp.tools import limits, pdf_tool, traversal
from rival_search_mcp.tools.analysis import register_analysis_tools
from rival_search_mcp.tools.content_operations import conflicts, fetching, validate
from rival_search_mcp.tools.multi_search import MultiSearchOrchestrator
from rival_search_mcp.tools.pdf_tool import register_pdf_tools
from rival_search_mcp.tools.research_topic import entity_mode, topic_mode
from rival_search_mcp.tools.traversal import register_traversal_tools
from rival_search_mcp.utils.deadline import run_with_deadline

SITE = "https://site.example"
PARAGRAPH = "The quarterly report shows important growth across every region this year. " * 4
PAGE = (
    f"<html><head><title>Report</title></head><body><main><p>{PARAGRAPH}</p></main></body></html>"
)


class FakeWeb:
    """URL -> (status, headers, body) or an exception to raise."""

    def __init__(self):
        self.pages = {}
        self.requests = []
        self.lookups = []

    def add(self, url, body=PAGE, status=200, content_type="text/html"):
        body = body.encode() if isinstance(body, str) else body
        self.pages[url] = (status, {"content-type": content_type}, body)

    async def send(self, target, address, **options):
        self.requests.append(target.url)
        answer = self.pages.get(target.url, (404, {}, b"missing"))
        if isinstance(answer, Exception):
            raise answer
        status, headers, body = answer
        return FetchedResponse(url=target.url, status_code=status, headers=headers, content=body)


@pytest.fixture
def web(monkeypatch):
    fake = FakeWeb()

    async def lookup(hostname, port):
        fake.lookups.append(hostname)
        if public_fetch._is_ip_literal(hostname):
            return (hostname,)
        if not hostname.endswith(".example") or hostname == "nowhere.example":
            raise FetchFailed(f"could not resolve host {hostname!r}")
        return ("93.184.216.34",)

    monkeypatch.setattr(public_fetch, "_resolve_addresses", lookup)
    monkeypatch.setattr(public_fetch, "_send_plain", fake.send)
    monkeypatch.setattr(public_fetch, "_send_with_browser_fingerprint", fake.send)
    monkeypatch.setattr(fetching, "RETRY_DELAY_SECONDS", 0)
    disabled = cache_manager.CacheManager(cache_manager.CacheConfig(enabled=False))
    monkeypatch.setattr(cache_manager, "_cache_instance", disabled)
    return fake


def make_app():
    """The tools under test without the server's response cache and rate limit."""
    app = FastMCP("content-tools", mask_error_details=True)
    register_analysis_tools(app)
    register_pdf_tools(app)
    register_traversal_tools(app)
    return app


async def call(tool, arguments, app=None):
    async with Client(app or make_app()) as client:
        return await client.call_tool(tool, arguments)


async def content_op(operation, **arguments):
    return await call("content_operations", {"operation": operation, **arguments})


def text_of(result):
    return result.content[0].text


# ── retrieve and stream ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "method, expected",
    [("auto", "quarterly report"), ("text", "quarterly report"), ("html", "<title>Report</title>")],
)
async def test_retrieve_returns_the_page(web, method, expected):
    web.add(f"{SITE}/a")
    result = await content_op("retrieve", url=f"{SITE}/a", extraction_method=method)
    assert expected in text_of(result)
    assert web.requests == [f"{SITE}/a"]


async def test_retrieve_marks_truncation(web):
    web.add(f"{SITE}/long", "<main>" + "word " * 10_000 + "</main>")
    result = await content_op("retrieve", url=f"{SITE}/long")
    assert text_of(result).startswith("[truncated:")


@pytest.mark.parametrize("operation", ["retrieve", "stream"])
async def test_missing_page_is_an_error_and_is_not_retried(web, operation):
    with pytest.raises(ToolError, match="HTTP 404. Check the URL"):
        await content_op(operation, url=f"{SITE}/gone")
    assert len(web.requests) == 1


# A connection error is also tried once with the plain client; a status is not.
@pytest.mark.parametrize(
    "operation, failure, requests",
    [
        ("retrieve", (503, {}, b"down"), 3),
        ("retrieve", FetchFailed("connection reset"), 4),
        ("stream", (503, {}, b"down"), 3),
        ("stream", FetchFailed("connection reset"), 3),
    ],
)
async def test_transient_failure_is_tried_three_times(web, operation, failure, requests):
    web.pages[f"{SITE}/flaky"] = failure
    with pytest.raises(ToolError, match="after 3 attempts"):
        await content_op(operation, url=f"{SITE}/flaky")
    assert len(web.requests) == requests


async def test_retry_succeeds_on_a_later_attempt(web):
    calls = []
    web.add(f"{SITE}/once")
    good = web.send

    async def send(target, address, **options):
        calls.append(target.url)
        if len(calls) == 1:
            raise FetchFailed("connection reset")
        return await good(target, address, **options)

    public_fetch._send_with_browser_fingerprint = send
    result = await content_op("retrieve", url=f"{SITE}/once")
    assert "quarterly report" in text_of(result)
    assert len(calls) == 2


CERTIFICATE_FAILURE = FetchFailed("SSL certificate problem: unable to get local issuer")


def browser_client_fails(monkeypatch, failure):
    """The browser-fingerprint client raises; the plain one still works."""
    asked = []

    async def send(target, address, **options):
        asked.append(target.url)
        raise failure

    monkeypatch.setattr(public_fetch, "_send_with_browser_fingerprint", send)
    return asked


async def test_retrieve_uses_the_plain_client_after_a_certificate_failure(web, monkeypatch):
    web.add(f"{SITE}/a")
    browser = browser_client_fails(monkeypatch, CERTIFICATE_FAILURE)
    result = await content_op("retrieve", url=f"{SITE}/a")
    assert "quarterly report" in text_of(result)
    assert len(browser) == 3
    assert web.requests == [f"{SITE}/a"]


async def test_retrieve_reports_both_clients_failures(web, monkeypatch):
    browser_client_fails(monkeypatch, CERTIFICATE_FAILURE)
    with pytest.raises(
        ToolError, match="certificate problem.*plain client: HTTP 404.*Check the URL"
    ):
        await content_op("retrieve", url=f"{SITE}/gone")


@pytest.mark.parametrize(
    "method, answer", [("auto", "Real words"), ("markdown", "Real words"), ("text", "Real words")]
)
async def test_retrieve_drops_scripts_and_styles_with_their_contents(web, method, answer):
    web.add(
        f"{SITE}/s",
        "<html><head><style>.a{color:red}</style></head><body><main><p>Real words</p>"
        "<script>var secretScript = 1;</script></main></body></html>",
    )
    text = text_of(await content_op("retrieve", url=f"{SITE}/s", extraction_method=method))
    assert answer in text
    assert "secretScript" not in text and "color:red" not in text


async def test_retrieve_as_text_of_a_page_without_text_is_an_error(web):
    web.add(f"{SITE}/js", "<html><body><div id='root'></div><script>x()</script></body></html>")
    with pytest.raises(ToolError, match="no readable text"):
        await content_op("retrieve", url=f"{SITE}/js", extraction_method="text")


async def test_retrieve_stops_at_the_work_budget(web, monkeypatch):
    async def stall(target, address, **options):
        await asyncio.sleep(30)

    monkeypatch.setattr(public_fetch, "_send_with_browser_fingerprint", stall)
    monkeypatch.setattr(fetching, "WORK_BUDGET_SECONDS", 0.1)
    with pytest.raises(ToolError, match="no answer within 0.1 seconds"):
        await content_op("retrieve", url=f"{SITE}/a")


@pytest.mark.parametrize("operation", ["retrieve", "stream"])
async def test_oversized_page_is_not_retried(web, operation):
    web.pages[f"{SITE}/huge"] = ResponseTooLarge("response is larger than the limit")
    with pytest.raises(ToolError, match="larger than the limit"):
        await content_op(operation, url=f"{SITE}/huge")
    assert len(web.requests) == 1


@pytest.mark.parametrize("operation", ["retrieve", "stream"])
async def test_blocked_url_is_refused_without_a_retry(web, operation):
    with pytest.raises(ToolError, match="does not fetch this URL"):
        await content_op(operation, url="http://10.0.0.1/")
    assert web.lookups == ["10.0.0.1"]
    assert web.requests == []


async def test_page_without_text_is_an_error(web):
    web.add(f"{SITE}/js", "<html><body><div id='root'></div></body></html>")
    with pytest.raises(ToolError, match="no readable text"):
        await content_op("retrieve", url=f"{SITE}/js")


async def test_stream_returns_the_raw_body(web):
    web.add(f"{SITE}/raw", "<p>raw</p>")
    assert text_of(await content_op("stream", url=f"{SITE}/raw")) == "<p>raw</p>"


# ── analyze, extract, score ─────────────────────────────────────────────────


async def test_analyze_returns_markdown_and_insights(web):
    content = "This is a great success and an important result for the whole team. " * 3
    result = await content_op("analyze", content=content, analysis_type="sentiment")
    assert "Key Findings" in text_of(result)
    assert result.structured_content["insights"] == {"sentiment": "positive"}
    assert result.structured_content["key_points"]


async def test_extract_counts_links(web):
    web.add(
        f"{SITE}/links",
        '<a href="/in">in</a><a href="https://other.example/x.pdf">doc</a>'
        '<a href="http://[broken">bad</a><img src="/i.png" alt="logo">',
    )
    result = await content_op("extract", url=f"{SITE}/links")
    stats = result.structured_content["link_statistics"]
    assert (stats["total_links"], stats["internal_links"], stats["external_links"]) == (2, 1, 1)
    assert (stats["image_links"], stats["document_links"]) == (1, 1)
    assert "Link Extraction" in text_of(result)


async def test_extract_lists_as_many_links_as_max_links_allows(web):
    web.add(f"{SITE}/many", "".join(f'<a href="/p{i}">page {i}</a>' for i in range(40)))
    result = await content_op("extract", url=f"{SITE}/many", max_links=25)
    findings = result.structured_content["key_findings"]
    assert len(findings) == 25
    assert findings[-1].endswith(f"{SITE}/p24")
    assert f"{SITE}/p24" in text_of(result)


async def test_extract_of_an_unreachable_page_is_an_error(web):
    with pytest.raises(ToolError, match="Could not fetch"):
        await content_op("extract", url=f"{SITE}/gone")


async def test_score_rates_each_url(web):
    result = await content_op("score", urls=["https://www.nist.gov/a", "https://reddit.com/b"])
    assert len(result.structured_content["quality_details"]) == 2


@pytest.mark.parametrize("field", ["url", "publisher_url", "title", "doi"])
async def test_score_rejects_metadata_that_is_not_text(web, field):
    with pytest.raises(ToolError, match=rf"metadata\[0\]\.{field} must be a string"):
        await content_op("score", urls=[f"{SITE}/a"], metadata=[{field: 5}])


# ── find_conflicts, validate, bibliography ──────────────────────────────────


async def test_find_conflicts_names_the_source_it_could_not_read(web):
    web.add(f"{SITE}/a")
    web.add(f"{SITE}/b")
    result = await content_op("find_conflicts", urls=[f"{SITE}/a", f"{SITE}/gone", f"{SITE}/b"])
    assert result.structured_content["unread_sources"] == [
        {"url": f"{SITE}/gone", "reason": "HTTP 404"}
    ]
    assert f"{SITE}/gone: HTTP 404" in text_of(result)
    assert "2 of 3 sources" in result.structured_content["summary"]


async def test_find_conflicts_needs_two_readable_sources(web):
    web.add(f"{SITE}/a")
    with pytest.raises(ToolError, match=f"at least two readable sources.*{SITE}/gone"):
        await content_op("find_conflicts", urls=[f"{SITE}/a", f"{SITE}/gone"])


async def test_validate_reports_each_url(web):
    web.add(f"{SITE}/ok")
    result = await content_op("validate", urls=[f"{SITE}/ok", f"{SITE}/gone"])
    assert [row["status"] for row in result.structured_content["results"]] == [200, 404]
    assert result.structured_content["summary_counts"]["live"] == 1


REFERENCES_A = (
    'References ^ "Introducing the Model Context Protocol". Anthropic. Archived from the '
    "original on 4 May 2025 . Retrieved 8 December 2026 . ^ Roth, Emma. "
    '"Protocol connects assistants to data". The Verge. Archived 2025-05-04 at the Wayback '
    "Machine. Retrieved December 8, 2026. ^ Model Context Protocol specification "
    "(accessed on 3 March 2025). Specification page last updated: 2025-06-18. This page was "
    "last edited on 8 December 2026, at 14:32 (UTC)."
)
REFERENCES_B = (
    'References ^ "Introducing the Model Context Protocol". Anthropic. Archived from the '
    "original on 27 November 2019 . Retrieved 14 December 2021 . ^ Roth, Emma. "
    '"Protocol connects assistants to data". The Verge. Archived 2019-11-27 at the Wayback '
    "Machine. Retrieved December 14, 2021. ^ Model Context Protocol specification "
    "(accessed on 9 September 2021). Specification page last updated: 2021-01-07. This page "
    "was last edited on 14 December 2021, at 09:05 (UTC)."
)


def test_retrieval_dates_in_reference_lists_are_not_conflicts():
    report = find_conflicts([REFERENCES_A, REFERENCES_B])
    assert [(c.type.value, c.value_a, c.value_b) for c in report.conflicts] == []
    assert report.omitted_count == 0


def test_a_date_of_something_that_happened_is_still_compared():
    report = find_conflicts(
        [
            "The flight recorder was retrieved from the seabed on 4 May 2010.",
            "The flight recorder was retrieved from the seabed on 9 June 2012.",
        ]
    )
    assert any(c.type.value == "date" for c in report.conflicts)
    # A sentence that says "was retrieved on <date>" is prose, not a citation.
    report = find_conflicts(
        [
            "The flight recorder was retrieved on 4 May 2010 by the navy.",
            "The flight recorder was retrieved on 9 June 2012 by the navy.",
        ]
    )
    assert any(c.type.value == "date" for c in report.conflicts)


async def test_find_conflicts_bounds_the_claim(web):
    with pytest.raises(ToolError, match="at most 300 characters"):
        await content_op("find_conflicts", urls=[f"{SITE}/a", f"{SITE}/b"], claim="x" * 301)


async def test_find_conflicts_says_how_many_conflicts_it_left_out(web):
    for name, figure in (("a", 100), ("b", 900)):
        sentences = " ".join(
            f"Company revenue growth reached {figure + i} million dollars." for i in range(6)
        )
        web.add(f"{SITE}/{name}", f"<main><p>{sentences}</p></main>")
    result = await content_op("find_conflicts", urls=[f"{SITE}/a", f"{SITE}/b"])
    omitted = result.structured_content["omitted_count"]
    assert len(result.structured_content["conflicts"]) == MAX_CONFLICTS
    assert omitted > 0
    assert f"Only {MAX_CONFLICTS} are listed; {omitted} more are omitted" in text_of(result)


def slow_urls(monkeypatch, web, *slow):
    """Requests for `slow` URLs never answer in time, on either client."""
    answer = web.send

    async def send(target, address, **options):
        if target.url in slow:
            await asyncio.sleep(30)
        return await answer(target, address, **options)

    monkeypatch.setattr(public_fetch, "_send_plain", send)
    monkeypatch.setattr(public_fetch, "_send_with_browser_fingerprint", send)


async def test_find_conflicts_lists_a_slow_source_as_timed_out(web, monkeypatch):
    for name in ("a", "b", "slow"):
        web.add(f"{SITE}/{name}")
    slow_urls(monkeypatch, web, f"{SITE}/slow")
    monkeypatch.setattr(conflicts, "SOURCE_TIMEOUT_SECONDS", 0.5)
    result = await content_op("find_conflicts", urls=[f"{SITE}/a", f"{SITE}/slow", f"{SITE}/b"])
    assert result.structured_content["unread_sources"] == [
        {"url": f"{SITE}/slow", "reason": "timed out after 0.5s"}
    ]


async def test_validate_reports_a_slow_url_as_timed_out(web, monkeypatch):
    web.add(f"{SITE}/ok")
    slow_urls(monkeypatch, web, f"{SITE}/slow")
    monkeypatch.setattr(validate, "SOURCE_TIMEOUT_SECONDS", 0.5)
    result = await content_op("validate", urls=[f"{SITE}/slow", f"{SITE}/ok"])
    slow, ok = result.structured_content["results"]
    assert (slow["url"], slow["status"], slow["error"]) == (
        f"{SITE}/slow",
        None,
        "timed out after 0.5s",
    )
    assert ok["status"] == 200
    assert result.structured_content["summary_counts"]["errored"] == 1


@pytest.mark.parametrize(
    "bib_format, expected",
    [
        ("apa7", "Ada Lovelace (1843). Notes."),
        ("bibtex", "@misc{notes1843,"),
        ("chicago", 'Ada Lovelace. "Notes."'),
        ("json", '"title": "Notes"'),
    ],
)
async def test_bibliography_formats(web, bib_format, expected):
    source = {"title": "Notes", "authors": ["Ada Lovelace"], "year": 1843}
    result = await content_op("bibliography", sources=[source, source], bib_format=bib_format)
    assert expected in text_of(result)
    assert result.structured_content["duplicates_removed"] == 1


async def test_bibliography_accepts_a_blank_title(web):
    result = await content_op(
        "bibliography", sources=[{"title": "  ", "url": f"{SITE}/a"}], bib_format="bibtex"
    )
    assert "@misc{ref1," in text_of(result)


async def test_bibliography_keeps_sources_without_url_doi_or_title(web):
    first = {"authors": ["Ada Lovelace"], "year": 1843}
    second = {"authors": ["Alan Turing"], "year": 1950}
    result = await content_op("bibliography", sources=[first, second, dict(first)])
    assert result.structured_content["source_count"] == 2
    assert result.structured_content["duplicates_removed"] == 1
    assert "Alan Turing" in text_of(result)


@pytest.mark.parametrize(
    "sources, message",
    [
        ([{}, {"title": ""}], "nothing to cite"),
        ([{"title": "x", "authors": [{"name": "y"}]}], r"authors must be a list of names"),
        ([{"title": 7}], "title must be a string"),
    ],
)
async def test_bibliography_rejects_unusable_sources(web, sources, message):
    with pytest.raises(ToolError, match=message):
        await content_op("bibliography", sources=sources)


@pytest.mark.parametrize(
    "operation, message",
    [
        ("retrieve", "URL required"),
        ("stream", "URL required"),
        ("extract", "URL required"),
        ("analyze", "Content required"),
        ("score", "urls list required"),
        ("find_conflicts", "at least 2 urls"),
        ("validate", "urls required"),
        ("bibliography", "requires `sources`"),
    ],
)
async def test_each_operation_says_which_input_is_missing(web, operation, message):
    with pytest.raises(ToolError, match=message):
        await content_op(operation)


# ── research_topic: topic mode ──────────────────────────────────────────────


async def topic(**arguments):
    return text_of(await call("research_topic", {"topic": "quarterly growth", **arguments}))


async def test_topic_mode_reads_the_given_sources(web):
    web.add(f"{SITE}/a")
    report = await topic(sources=[f"{SITE}/a", f"{SITE}/gone", "http://127.0.0.1/"])
    assert "Key Findings" in report
    assert "## Unread Sources" in report
    assert f"{SITE}/gone" in report
    assert "not fetched" in report


async def test_topic_mode_reads_at_most_20_sources(web):
    with pytest.raises(ToolError, match="at most 20 items"):
        await topic(sources=[f"{SITE}/{i}" for i in range(21)])
    assert web.requests == []
    tool = await make_app().get_tool("research_topic")
    sources = tool.parameters["properties"]["sources"]
    assert sources["anyOf"][0]["maxItems"] == 20
    assert "at most 20" in sources["description"]


async def test_topic_mode_with_no_readable_source_is_an_error(web):
    with pytest.raises(ToolError, match="could not read any source"):
        await topic(sources=[f"{SITE}/gone"])


WEB_ENGINES = (DuckDuckGoSearchEngine, BingSearchEngine, WikipediaSearchEngine)


async def _blocked(self, **kwargs):
    raise SearchEngineError("HTTP 202")


async def _nothing(self, **kwargs):
    return []


def found(url):
    return MultiSearchResult(
        title="A page", url=url, description="", engine="bing", position=1, timestamp=""
    )


async def test_topic_mode_search_survives_engines_that_cannot_answer(web, monkeypatch):
    # From the host's network only one engine answers; that must be enough.
    async def one_page(self, **kwargs):
        return [found(f"{SITE}/a")]

    web.add(f"{SITE}/a")
    monkeypatch.setattr(DuckDuckGoSearchEngine, "search", _blocked)
    monkeypatch.setattr(BingSearchEngine, "search", one_page)
    monkeypatch.setattr(WikipediaSearchEngine, "search", _nothing)
    report = await topic()
    assert "Key Findings" in report
    assert f"{SITE}/a" in report


async def test_topic_mode_search_failure_names_each_engine_and_suggests_sources(web, monkeypatch):
    for engine in WEB_ENGINES:
        monkeypatch.setattr(engine, "search", _blocked)
    with pytest.raises(
        ToolError, match="no engine could answer.*duckduckgo: HTTP 202.*bing: HTTP 202.*`sources`"
    ):
        await topic()


async def test_topic_mode_search_with_no_results_is_an_error(web, monkeypatch):
    monkeypatch.setattr(DuckDuckGoSearchEngine, "search", _blocked)
    monkeypatch.setattr(BingSearchEngine, "search", _nothing)
    monkeypatch.setattr(WikipediaSearchEngine, "search", _nothing)
    with pytest.raises(
        ToolError, match="search step found nothing.*could not answer: duckduckgo: HTTP 202"
    ):
        await topic()


def test_topic_mode_takes_results_rank_by_rank_across_engines():
    engines = {
        "first": {"results": [{"url": f"{SITE}/1"}, {"url": f"{SITE}/2"}, {"url": f"{SITE}/3"}]},
        "failed": {"results": []},
        "second": {"results": [{"url": f"{SITE}/4"}, {"url": f"{SITE}/1"}]},
    }
    assert topic_mode._top_urls(engines, 3) == [f"{SITE}/1", f"{SITE}/4", f"{SITE}/2"]


async def test_topic_mode_lists_a_slow_source_as_not_read_in_time(web, monkeypatch):
    web.add(f"{SITE}/a")
    slow_urls(monkeypatch, web, f"{SITE}/slow")
    monkeypatch.setattr(topic_mode, "SOURCE_TIMEOUT_SECONDS", 0.5)
    report = await topic(sources=[f"{SITE}/a", f"{SITE}/slow"])
    assert "Key Findings" in report
    assert f"{SITE}/slow: not read in time (0.5s limit)" in report


async def test_topic_mode_search_that_does_not_answer_is_an_error(web, monkeypatch):
    async def stall(self, query, num_results):
        await asyncio.sleep(30)

    for engine in WEB_ENGINES:
        monkeypatch.setattr(engine, "_search_results", stall)
    monkeypatch.setattr(limits, "SOURCE_TIMEOUT_SECONDS", 0.1)
    with pytest.raises(ToolError, match="no engine could answer.*duckduckgo: timed out"):
        await topic()


# ── research_topic: entity mode ─────────────────────────────────────────────


def answering(value):
    async def method(self, *args, **kwargs):
        if isinstance(value, BaseException):
            raise value
        return value

    return method


ENGINES = ("duckduckgo", "bing")


def web_answer(results, failed):
    return {
        "results": {name: {"results": results if name == "bing" else []} for name in ENGINES},
        "merged_results": results,
        "failed_sources": failed,
    }


@pytest.fixture
def entity_sources(monkeypatch):
    """Every entity source answers with nothing until a test says otherwise."""
    targets = {
        "web": (MultiSearchOrchestrator, "search_all_engines", web_answer([], [])),
        "news": (NewsAggregator, "collect_news", ([], [])),
        "hn": (HackerNewsSearch, "search", []),
        "so": (StackOverflowSearch, "search", []),
        "bsky": (BlueskySearch, "search", []),
        "academic": (AcademicSearchOrchestrator, "search_academic_papers", []),
        "github": (GitHubSearch, "search_repositories", []),
    }

    def answer(name, value):
        cls, method, _ = targets[name]
        monkeypatch.setattr(cls, method, answering(value))

    for name, (_, _, empty) in targets.items():
        answer(name, empty)
    return answer


async def entity():
    return text_of(await call("research_topic", {"topic": "Acme", "mode": "entity"}))


async def test_entity_mode_does_not_ask_reddit(web, entity_sources, monkeypatch):
    asked = []

    async def search(self, *args, **kwargs):
        asked.append(kwargs)
        return []

    monkeypatch.setattr(RedditSearch, "search", search)
    entity_sources("web", web_answer([{"title": "t", "url": "https://acme.example/"}], []))
    await entity()
    assert asked == []


async def test_entity_mode_lists_failed_sources(web, entity_sources):
    hit = {"title": "Acme homepage", "url": "https://acme.example/", "description": "About"}
    blocked = [{"source": "duckduckgo", "reason": "HTTP 202"}]
    entity_sources("web", web_answer([hit], blocked))
    entity_sources("news", ([], [{"source": "bing_news", "reason": "HTTP 429"}]))
    entity_sources("github", ToolError("GitHub API returned HTTP 403. Try again later."))
    report = await entity()
    assert "Acme homepage" in report
    notes = report.split("Source Notes")[1]
    assert "web/duckduckgo**: HTTP 202" in notes
    assert "news/bing_news**: HTTP 429" in notes
    assert "github**: GitHub API returned HTTP 403" in notes


async def test_entity_mode_fails_when_every_source_fails(web, entity_sources):
    blocked = [{"source": name, "reason": "HTTP 429"} for name in ENGINES]
    entity_sources("web", web_answer([], blocked))
    every_news = [{"source": name, "reason": "HTTP 503"} for name in NEWS_SOURCES]
    entity_sources("news", ([], every_news))
    for name in ("hn", "so", "bsky", "academic", "github"):
        entity_sources(name, SourceFailed("HTTP 503"))
    with pytest.raises(ToolError, match="every source failed.*HTTP 503"):
        await entity()


async def test_entity_mode_with_nothing_found_is_an_error(web, entity_sources):
    entity_sources("hn", SourceFailed("HTTP 500"))
    with pytest.raises(ToolError, match="found nothing about 'Acme'.*HTTP 500"):
        await entity()


async def test_entity_mode_does_not_report_a_bug_as_a_failed_source(web, entity_sources):
    entity_sources("web", web_answer([{"title": "t", "url": "https://acme.example/"}], []))
    entity_sources("news", TypeError("secret internal detail"))
    with pytest.raises(ToolError) as error:
        await entity()
    assert "secret internal detail" not in str(error.value)


async def test_entity_mode_returns_what_answered_by_the_budget(web, entity_sources, monkeypatch):
    async def stall(self, *args, **kwargs):
        await asyncio.sleep(30)

    hit = {"title": "Acme homepage", "url": "https://acme.example/"}
    entity_sources("web", web_answer([hit], []))
    monkeypatch.setattr(GitHubSearch, "search_repositories", stall)
    monkeypatch.setattr(entity_mode, "WORK_BUDGET_SECONDS", 0.2)
    report = await entity()
    assert "Acme homepage" in report
    assert "github**: not read in time (0.2s limit)" in report


# ── deadlines ───────────────────────────────────────────────────────────────


async def test_run_with_deadline_says_which_work_finished():
    async def after(seconds, value):
        await asyncio.sleep(seconds)
        return value

    async def fails():
        raise ValueError("no")

    fast, slow, broken = await run_with_deadline([after(0, 1), after(30, 2), fails()], 0.2)
    assert fast.result() == 1
    assert slow.cancelled()
    assert isinstance(broken.exception(), ValueError)


async def test_no_tool_may_run_longer_than_the_host_allows():
    tools = await make_app().list_tools()
    assert {tool.name: tool.timeout for tool in tools} == {
        name: limits.TOOL_TIMEOUT_SECONDS
        for name in ("content_operations", "research_topic", "document_analysis", "map_website")
    }
    assert limits.WORK_BUDGET_SECONDS < limits.TOOL_TIMEOUT_SECONDS < 170


async def test_no_tool_takes_a_context_or_include_metadata():
    for tool in await make_app().list_tools():
        assert not {"ctx", "include_metadata"} & set(tool.parameters["properties"])


# ── document_analysis ───────────────────────────────────────────────────────


def make_pdf(text):
    """A one-page PDF with `text` on it, or a blank page when it is empty."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    start = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.write(b"".join(b"%010d 00000 n \n" % offset for offset in offsets))
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1))
    out.write(b"startxref\n%d\n%%%%EOF\n" % start)
    return out.getvalue()


def make_docx(text):
    from docx import Document

    document = Document()
    document.add_paragraph(text)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


async def document(url, **arguments):
    return await call("document_analysis", {"url": url, **arguments})


@pytest.mark.parametrize(
    "name, body, kind",
    [
        ("a.pdf", make_pdf("Hello from a PDF"), "pdf"),
        ("a.docx", make_docx("Hello from Word"), "docx"),
        ("a.txt", b"Hello from a text file", "txt"),
        ("a.md", b"# Hello from markdown", "markdown"),
    ],
)
async def test_document_analysis_extracts_text(web, name, body, kind):
    web.add(f"{SITE}/{name}", body, content_type="application/octet-stream")
    result = await document(f"{SITE}/{name}")
    assert result.structured_content["document_type"] == kind
    assert "Hello from" in result.structured_content["text"]
    assert result.structured_content["text_truncated"] is False
    assert f"Document Analysis ({kind.upper()})" in text_of(result)


async def test_document_structured_text_is_bounded(web):
    web.add(f"{SITE}/big.txt", "a" * 250_000, content_type="text/plain")
    result = await document(f"{SITE}/big.txt")
    assert len(result.structured_content["text"]) == 100_000
    assert result.structured_content["text_length"] == 250_000
    assert result.structured_content["text_truncated"] is True


@pytest.mark.parametrize(
    "name, body, message",
    [
        ("broken.pdf", b"this is not a pdf", "Could not read this PDF"),
        ("blank.pdf", make_pdf(""), "No text found .* by OCR"),
        ("broken.docx", b"not a zip", "Could not read this Word document"),
        ("old.doc", b"\xd0\xcf\x11\xe0\x00\x00binary", "binary file"),
        ("empty.txt", b"   ", "No text could be read"),
        ("broken.png", b"not an image", "Could not read this image"),
    ],
)
async def test_unreadable_document_is_an_error(web, name, body, message):
    web.add(f"{SITE}/{name}", body, content_type="application/octet-stream")
    with pytest.raises(ToolError, match=message):
        await document(f"{SITE}/{name}")


async def test_document_download_failures_are_errors(web):
    web.pages[f"{SITE}/huge.pdf"] = ResponseTooLarge("too big")
    for url, message in [
        (f"{SITE}/gone.pdf", "HTTP 404"),
        (f"{SITE}/huge.pdf", "too large"),
        ("https://nowhere.example/a.pdf", "Could not download"),
    ]:
        with pytest.raises(ToolError, match=message):
            await document(url)


async def test_document_max_pages_must_be_positive(web):
    with pytest.raises(ToolError, match="max_pages"):
        await document(f"{SITE}/a.pdf", max_pages=0)


def png():
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(out, "PNG")
    return out.getvalue()


SCANNED_LINE = "Quarterly revenue grew 42 percent"


def text_image(text=SCANNED_LINE, size=(900, 260), mode="RGB"):
    """One line of black text on white."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text(
        (30, size[1] // 3), text, fill="black", font=ImageFont.load_default(size=44)
    )
    return image.convert(mode)


def saved(image, kind="PNG", **options):
    out = io.BytesIO()
    image.save(out, kind, **options)
    return out.getvalue()


def words(text):
    return "".join(text.lower().split())


@pytest.fixture
def offline(monkeypatch):
    """Any attempt to open a connection fails the test."""
    import socket

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.mark.parametrize("mode", ["RGB", "L", "1", "P", "RGBA"])
async def test_ocr_reads_the_text_in_an_image(web, offline, mode):
    web.add(f"{SITE}/a.png", saved(text_image(mode=mode)), content_type="image/png")
    result = await document(f"{SITE}/a.png")
    assert words(SCANNED_LINE) in words(result.structured_content["text"])
    assert result.structured_content["ocr_used"] is True
    assert result.structured_content["image_size"] == "900x260"


async def test_ocr_scales_a_large_image_down_first(web, monkeypatch):
    seen = []
    engine = analyzer._ocr_engine()

    def spy(image):
        seen.append(image.size)
        return engine(image)

    monkeypatch.setattr(analyzer, "_ocr_engine", lambda: spy)
    large = text_image().resize((3600, 1040))
    web.add(f"{SITE}/large.png", saved(large), content_type="image/png")
    result = await document(f"{SITE}/large.png")
    assert seen == [(2000, 578)]
    assert result.structured_content["image_size"] == "3600x1040"
    assert words(SCANNED_LINE) in words(result.structured_content["text"])


@pytest.mark.parametrize("size, expected", [((2000, 40), (2000, 500)), ((30, 900), (225, 900))])
def test_a_thin_strip_is_padded_before_ocr(size, expected):
    from PIL import Image

    assert analyzer._prepare_for_ocr(Image.new("RGB", size, "white")).size == expected


async def test_an_image_over_the_pixel_limit_is_refused(web, monkeypatch):
    monkeypatch.setattr(analyzer, "MAX_IMAGE_PIXELS", 100_000)
    monkeypatch.setattr(analyzer, "_ocr_engine", lambda: pytest.fail("the engine was used"))
    web.add(f"{SITE}/a.png", saved(text_image()), content_type="image/png")
    with pytest.raises(ToolError, match="900x260, over the limit of 100,000 pixels"):
        await document(f"{SITE}/a.png")


async def test_an_engine_that_cannot_be_loaded_is_an_error(web, monkeypatch):
    def broken():
        raise ImportError("libGL.so.1: secret path")

    monkeypatch.setattr(analyzer, "_ocr_engine", broken)
    web.add(f"{SITE}/a.png", saved(text_image()), content_type="image/png")
    with pytest.raises(ToolError, match="OCR engine could not be loaded") as error:
        await document(f"{SITE}/a.png")
    assert "secret" not in str(error.value)


def scanned_pdf(*pages, mode="RGB"):
    """A PDF whose pages are pictures of `pages`, with no text layer."""
    images = [text_image(text, mode=mode) for text in pages]
    return saved(images[0], "PDF", save_all=True, append_images=images[1:])


# "1" is what a black-and-white scanner writes: CCITT-compressed.
@pytest.mark.parametrize("mode", ["RGB", "1"])
async def test_a_scanned_pdf_is_read_with_ocr_up_to_max_pages(web, offline, mode):
    body = scanned_pdf("First page of the scan", "Second page", "Third page", mode=mode)
    web.add(f"{SITE}/scan.pdf", body, content_type="application/pdf")
    result = await document(f"{SITE}/scan.pdf", max_pages=2)
    data = result.structured_content
    assert words("First page of the scan") in words(data["text"])
    assert words("Second page") in words(data["text"])
    assert words("Third page") not in words(data["text"])
    assert (data["ocr_used"], data["ocr_pages"], data["total_pages"]) == (True, [1, 2], 3)


async def test_a_rotated_scan_is_turned_upright(web):
    from pypdf import PdfReader, PdfWriter

    # The picture is stored on its side and the page says to turn it back.
    sideways = text_image().rotate(90, expand=True)
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(saved(sideways, "PDF"))))
    writer.pages[0].rotate(90)
    out = io.BytesIO()
    writer.write(out)
    web.add(f"{SITE}/turned.pdf", out.getvalue(), content_type="application/pdf")
    result = await document(f"{SITE}/turned.pdf")
    assert words(SCANNED_LINE) in words(result.structured_content["text"])


async def test_a_scanned_page_over_the_pixel_limit_is_reported(web, monkeypatch):
    monkeypatch.setattr(analyzer, "MAX_IMAGE_PIXELS", 100_000)
    web.add(f"{SITE}/scan.pdf", scanned_pdf("words"), content_type="application/pdf")
    with pytest.raises(ToolError, match="Page 1: .*over the limit of 100,000 pixels"):
        await document(f"{SITE}/scan.pdf")


async def test_a_page_with_a_text_layer_is_not_ocred(web, monkeypatch):
    monkeypatch.setattr(analyzer, "_ocr_engine", lambda: pytest.fail("the engine was used"))
    web.add(f"{SITE}/a.pdf", make_pdf("Hello from a PDF"), content_type="application/pdf")
    result = await document(f"{SITE}/a.pdf")
    assert result.structured_content["ocr_used"] is False


async def test_a_document_too_slow_to_download_is_an_error(web, monkeypatch):
    slow_urls(monkeypatch, web, f"{SITE}/a.pdf")
    monkeypatch.setattr(pdf_tool, "WORK_BUDGET_SECONDS", 0.2)
    with pytest.raises(ToolError, match="could not download and read .* within 0.2 seconds"):
        await document(f"{SITE}/a.pdf")


async def test_a_document_too_slow_to_parse_is_an_error(web, monkeypatch):
    def slow(image, deadline):
        time.sleep(0.6)
        return "words"

    monkeypatch.setattr(analyzer, "_image_text", slow)
    monkeypatch.setattr(pdf_tool, "WORK_BUDGET_SECONDS", 0.2)
    web.add(f"{SITE}/a.png", saved(text_image()), content_type="image/png")
    started = time.monotonic()
    with pytest.raises(ToolError, match="within 0.2 seconds"):
        await document(f"{SITE}/a.png")
    assert time.monotonic() - started < 2


def test_parsing_stops_between_pages_once_the_deadline_has_passed():
    with pytest.raises(analyzer.DocumentTooSlow):
        DocumentAnalyzer()._analyze_pdf(scanned_pdf("a"), "u", 10, False, time.monotonic() - 1)


ROOT = Path(__file__).resolve().parent.parent


def run_python(code):
    """Run `code` in a fresh interpreter and return the JSON it prints last."""
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_starting_the_server_loads_nothing_of_ocr():
    loaded = run_python(
        "import json, sys\n"
        "import server\n"
        "print(json.dumps(sorted({m.split('.')[0] for m in sys.modules} "
        "& {'rapidocr', 'onnxruntime', 'cv2'})))"
    )
    assert loaded == []


def test_the_engine_is_built_once_and_needs_no_network():
    """The real engine in a fresh process with connections refused."""
    measured = run_python("""
import io, json, math, resource, socket, sys, time

def refuse(*args, **kwargs):
    raise AssertionError("network")

socket.socket.connect = refuse
socket.getaddrinfo = refuse

from PIL import Image, ImageDraw, ImageFont
from rival_search_mcp.core.pdf import analyzer

image = Image.new("RGB", (900, 260), "white")
font = ImageFont.load_default(size=44)
ImageDraw.Draw(image).text((30, 86), "Quarterly revenue grew 42 percent", fill="black", font=font)
started = time.monotonic()
engine = analyzer._ocr_engine()
load = time.monotonic() - started
started = time.monotonic()
text = analyzer._image_text(image, math.inf)
took = time.monotonic() - started
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
peak /= 1024 * 1024 if sys.platform == "darwin" else 1024
print(json.dumps({"text": text, "same": engine is analyzer._ocr_engine(),
                  "load": load, "image": took, "peak_mb": peak}))
""")
    assert words(SCANNED_LINE) in words(measured["text"])
    assert measured["same"] is True
    print(
        f"OCR load {measured['load']:.2f}s, image {measured['image']:.2f}s, "
        f"peak {measured['peak_mb']:.0f}MB"
    )


@pytest.mark.parametrize(
    "url, content_type, expected",
    [
        ("https://x.example/paper.PDF", "application/octet-stream", "pdf"),
        ("https://x.example/get?id=1", "application/pdf; charset=binary", "pdf"),
        ("https://x.example/login?next=.pdf", "text/html", "unknown"),
        ("https://x.example/a.pdf.html", "text/html", "unknown"),
        ("https://cmd.example/page", "text/html", "unknown"),
        ("https://x.example/a.docx", "", "docx"),
        ("https://x.example/a.doc", "", "doc"),
        ("https://x.example/a.jpeg?w=1", "", "image"),
        ("https://x.example/readme", "text/markdown", "markdown"),
    ],
)
def test_document_type_comes_from_the_path_and_content_type(url, content_type, expected):
    assert DocumentAnalyzer()._detect_document_type(url, content_type) == expected


# ── map_website ─────────────────────────────────────────────────────────────


async def site_map(url=f"{SITE}/", **arguments):
    return await call("map_website", {"url": url, **arguments})


async def test_map_website_returns_pages_and_structured_content(web):
    links = '<a href="/child">c</a><a href="/gone">g</a></body>'
    web.add(f"{SITE}/", PAGE.replace("</body>", links))
    web.add(f"{SITE}/child", PAGE)
    result = await site_map(max_depth=1, generate_llms_txt=True)
    data = result.structured_content
    assert [p["url"] for p in data["pages"]] == [f"{SITE}/", f"{SITE}/child"]
    assert data["total_pages"] == 2
    assert f"{SITE}/child" in data["llms_txt"]
    assert "Website Traversal Results" in text_of(result)


async def test_map_website_bounds_structured_page_content(web):
    web.add(f"{SITE}/", "<main>" + "word " * 5_000 + "</main>")
    result = await site_map(max_depth=0)
    assert "[truncated:" in result.structured_content["pages"][0]["content"]
    assert len(result.structured_content["pages"][0]["content"]) < 5_100


@pytest.mark.parametrize(
    "url, message",
    [
        (f"{SITE}/gone", "could not read the start page.*HTTP 404"),
        ("https://nowhere.example/", "could not resolve host"),
    ],
)
async def test_map_website_unreachable_start_page_is_an_error(web, url, message):
    with pytest.raises(ToolError, match=message):
        await site_map(url)


async def test_map_website_start_page_redirecting_inside_is_refused(web):
    web.pages[f"{SITE}/"] = (302, {"location": "http://127.0.0.1/"}, b"")
    with pytest.raises(ToolError, match="does not fetch this URL"):
        await site_map()


async def test_map_website_without_readable_text_is_an_error(web):
    web.add(f"{SITE}/", "<html><body></body></html>")
    with pytest.raises(ToolError, match="no readable text"):
        await site_map(max_depth=0)


async def test_map_website_returns_the_pages_read_before_the_budget(web, monkeypatch):
    web.add(f"{SITE}/", PAGE.replace("</body>", '<a href="/slow">s</a></body>'))
    slow_urls(monkeypatch, web, f"{SITE}/slow")
    monkeypatch.setattr(traversal, "WORK_BUDGET_SECONDS", 1.5)
    result = await site_map(max_depth=1)
    data = result.structured_content
    assert data["partial"] is True
    assert [p["url"] for p in data["pages"]] == [f"{SITE}/"]
    assert "cut short by the 1.5-second time limit after 1 pages" in data["summary"]
    assert "cut short" in text_of(result)


async def test_map_website_with_a_start_page_too_slow_is_an_error(web, monkeypatch):
    slow_urls(monkeypatch, web, f"{SITE}/")
    monkeypatch.setattr(traversal, "WORK_BUDGET_SECONDS", 0.2)
    with pytest.raises(ToolError, match="start page .* within 0.2 seconds"):
        await site_map()


async def test_map_website_converts_pages_to_markdown_once_and_without_scripts(web):
    web.add(
        f"{SITE}/",
        "<html><body><main><p>snake_case and 2*3 are written once.</p>"
        "<script>var secretScript = 1;</script><style>.a{}</style></main></body></html>",
    )
    result = await site_map(max_depth=0)
    content = result.structured_content["pages"][0]["content"]
    assert content == r"snake\_case and 2\*3 are written once."
    assert result.structured_content["partial"] is False


def linking(*hrefs):
    return PAGE.replace("</body>", "".join(f'<a href="{href}">l</a>' for href in hrefs) + "</body>")


async def test_map_website_records_the_depth_each_page_was_found_at(web):
    web.add(f"{SITE}/", linking("/one"))
    web.add(f"{SITE}/one", linking("/two"))
    web.add(f"{SITE}/two", PAGE)
    result = await site_map(max_depth=2)
    pages = result.structured_content["pages"]
    assert [(p["url"], p["depth"]) for p in pages] == [
        (f"{SITE}/", 0),
        (f"{SITE}/one", 1),
        (f"{SITE}/two", 2),
    ]
    assert "**Depth:** 2" in text_of(result)


async def test_map_website_reads_a_page_once_whatever_its_fragment_or_slash(web):
    web.add(f"{SITE}/", linking("#content", "/#top", "/docs/", "/docs", "/docs/#part", "docs/#x"))
    web.add(f"{SITE}/docs/", linking("/", "../docs#again", "/docs/?page=2"))
    web.add(f"{SITE}/docs", PAGE)
    web.add(f"{SITE}/docs/?page=2", PAGE)
    result = await site_map(url=f"{SITE}/#start", max_depth=2, max_pages=10)
    urls = [p["url"] for p in result.structured_content["pages"]]
    assert urls == [f"{SITE}/", f"{SITE}/docs/", f"{SITE}/docs/?page=2"]
    assert web.requests == urls


async def test_traversal_of_a_densely_linked_site_finishes_at_the_page_limit(web):
    """Parents used to hold a request slot while waiting for their children,
    so a site like this never finished."""

    async def send(target, address, **options):
        base = target.url.rstrip("/")
        links = "".join(f'<a href="{base}/{i}">l</a>' for i in range(10))
        return FetchedResponse(url=target.url, status_code=200, headers={}, content=links.encode())

    public_fetch._send_plain = send
    traverser = WebsiteTraverser()
    pages = await asyncio.wait_for(traverser.traverse_website(f"{SITE}/", 3, 50, 0), timeout=20)
    assert len(pages) == 50


# ── page cache ──────────────────────────────────────────────────────────────


@pytest.fixture
def temp_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(cache_manager.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(cache_manager, "_cache_instance", None)
    return tmp_path


async def test_cache_lives_in_a_private_temp_folder(temp_dir):
    cache = cache_manager.get_cache_manager()
    folder = temp_dir / f"rivalsearch-page-cache-{os.getuid()}"
    assert folder.stat().st_mode & 0o777 == 0o700
    assert await cache.set("k", "value")
    assert await cache.get("k") == "value"
    assert (await cache.get_stats())["total_files"] == 1


async def test_damaged_and_expired_entries_are_misses(temp_dir):
    cache = cache_manager.get_cache_manager()
    await cache.set("k", "value")
    file = next(cache.backend.cache_dir.glob("*.cache"))
    file.write_bytes(b"not gzip")
    assert await cache.get("k") is None
    await cache.set("old", "value", ttl_seconds=-1)
    assert await cache.backend.cleanup_expired() == 2
    assert list(cache.backend.cache_dir.glob("*.cache")) == []


async def test_cache_folder_is_capped_and_drops_the_oldest(tmp_path):
    cache = cache_manager.CacheManager(
        cache_manager.CacheConfig(max_size_mb=1, compression=False, file_cache_dir=str(tmp_path))
    )
    for number in range(5):
        assert await cache.set(f"k{number}", "x" * 400_000)
        newest = max(tmp_path.glob("*.cache"), key=lambda p: p.stat().st_mtime_ns)
        os.utime(newest, (number, number))
    assert sum(p.stat().st_size for p in tmp_path.glob("*.cache")) <= 1024 * 1024
    assert await cache.get("k0") is None
    assert await cache.get("k4") is not None
    assert cache_manager.CacheConfig().max_size_mb == cache_manager.MAX_CACHE_MB


@pytest.mark.parametrize("problem", ["not a directory", "open to others"])
async def test_without_a_usable_folder_fetching_still_works(web, temp_dir, monkeypatch, problem):
    if problem == "not a directory":
        blocker = temp_dir / "file"
        blocker.write_text("")
        monkeypatch.setattr(cache_manager.tempfile, "gettempdir", lambda: str(blocker))
    else:
        folder = temp_dir / f"rivalsearch-page-cache-{os.getuid()}"
        folder.mkdir()
        folder.chmod(0o755)
    monkeypatch.setattr(cache_manager, "_cache_instance", None)

    cache = cache_manager.get_cache_manager()
    assert cache.backend is None
    assert await cache.set("k", "value") is False
    assert await cache.get("k") is None
    assert (await cache.get_stats())["status"] == "unavailable"

    web.add(f"{SITE}/a")
    result = await content_op("extract", url=f"{SITE}/a")
    assert result.structured_content["status"] == "success"
