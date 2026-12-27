"""
Offline tests for `rival_search_mcp.core.fetch.public_fetch` and the tools
that fetch through it.

No test here opens a network connection. Host names are resolved by a lookup
table, the request senders are replaced by stand-ins, and a URL whose host is
an IP literal is refused before any connection is attempted.
"""

import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from rival_search_mcp.core.content.extractors import UnifiedContentExtractor
from rival_search_mcp.core.fetch import public_fetch
from rival_search_mcp.core.fetch.public_fetch import (
    BlockedDestination,
    FetchedResponse,
    FetchFailed,
    PublicTarget,
    ResponseTooLarge,
    fetch_public,
    resolve_public_target,
)

PUBLIC_ADDRESS = "93.184.216.34"


@pytest.fixture
def dns(monkeypatch):
    """Replace DNS with a table of host name -> addresses. An IP literal
    resolves to itself, as it does with a real resolver."""
    table = {}

    async def lookup(hostname, port):
        if public_fetch._is_ip_literal(hostname):
            return (hostname,)
        if hostname not in table:
            raise FetchFailed(f"could not resolve host {hostname!r}")
        return tuple(table[hostname])

    monkeypatch.setattr(public_fetch, "_resolve_addresses", lookup)
    return table


@pytest.fixture
def app():
    from rival_search_mcp.server import app as server_app

    return server_app


# ── resolve_public_target ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://127.0.0.1:8080/admin",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[::ffff:127.0.0.1]/",
    ],
)
async def test_non_public_ip_literals_are_refused(url):
    with pytest.raises(BlockedDestination):
        await resolve_public_target(url)


async def test_decimal_form_of_loopback_is_not_fetched():
    # 2130706433 is 127.0.0.1 written as one number. Depending on the platform
    # resolver it is read as that address or not resolved at all; either way
    # it must not be fetched.
    with pytest.raises((BlockedDestination, FetchFailed)):
        await resolve_public_target("http://2130706433/")


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/hosts",
        "ftp://example.com/file",
        "gopher://example.com/",
        "javascript:alert(1)",
        "example.com/no-scheme",
    ],
)
async def test_schemes_other_than_http_are_refused(url, dns):
    dns["example.com"] = [PUBLIC_ADDRESS]
    with pytest.raises(BlockedDestination):
        await resolve_public_target(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://user:secret@example.com/",
        "http://example.com\\@127.0.0.1/",
        "http://exa mple.com/",
        "http://example.com/\r\nHost: other",
    ],
)
async def test_credentials_and_ambiguous_characters_are_refused(url, dns):
    dns["example.com"] = [PUBLIC_ADDRESS]
    with pytest.raises(BlockedDestination):
        await resolve_public_target(url)


async def test_host_that_resolves_to_a_private_address_is_refused(dns):
    dns["intranet.example"] = ["10.1.2.3"]
    with pytest.raises(BlockedDestination):
        await resolve_public_target("https://intranet.example/")


async def test_one_private_answer_among_public_ones_is_refused(dns):
    dns["mixed.example"] = [PUBLIC_ADDRESS, "127.0.0.1"]
    with pytest.raises(BlockedDestination):
        await resolve_public_target("https://mixed.example/")


async def test_public_host_is_accepted_and_normalized(dns):
    dns["example.com"] = [PUBLIC_ADDRESS]
    target = await resolve_public_target("HTTPS://Example.COM")
    assert target == PublicTarget(
        url="https://example.com/",
        scheme="https",
        hostname="example.com",
        port=443,
        addresses=(PUBLIC_ADDRESS,),
    )


async def test_unresolvable_host_is_a_fetch_failure(dns):
    with pytest.raises(FetchFailed):
        await resolve_public_target("https://nowhere.example/")


# ── pinning and the size limit ──────────────────────────────────────────────


def _target(url="https://example.com/a?b=1", port=443, scheme="https"):
    return PublicTarget(
        url=url, scheme=scheme, hostname="example.com", port=port, addresses=(PUBLIC_ADDRESS,)
    )


def test_request_goes_to_the_checked_address_with_the_original_host():
    pinned_url, host_header = public_fetch._pinned_request_parts(_target(), PUBLIC_ADDRESS)
    assert pinned_url == f"https://{PUBLIC_ADDRESS}:443/a?b=1"
    assert host_header == "example.com"


def test_non_default_port_and_ipv6_address_are_kept():
    target = _target(url="http://example.com:8080/", port=8080, scheme="http")
    pinned_url, host_header = public_fetch._pinned_request_parts(target, "2606:2800:220:1::1")
    assert pinned_url == "http://[2606:2800:220:1::1]:8080/"
    assert host_header == "example.com:8080"


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


async def test_body_under_the_limit_is_returned():
    response = httpx.Response(200, stream=_Chunks([b"a" * 40, b"b" * 40]))
    assert await public_fetch._read_capped(response, 100) == b"a" * 40 + b"b" * 40


async def test_body_over_the_limit_is_refused_while_streaming():
    response = httpx.Response(200, stream=_Chunks([b"a" * 60, b"b" * 60]))
    with pytest.raises(ResponseTooLarge):
        await public_fetch._read_capped(response, 100)


async def test_declared_length_over_the_limit_is_refused_before_reading():
    response = httpx.Response(200, headers={"content-length": "5000"}, stream=_Chunks([]))
    with pytest.raises(ResponseTooLarge):
        await public_fetch._read_capped(response, 100)


# ── redirects ───────────────────────────────────────────────────────────────


def _sender(responses, calls):
    """A stand-in for the HTTP client: answers by URL and records what it was
    asked to send."""

    async def send(target, address, **options):
        calls.append((target.url, address))
        status, headers, body = responses[target.url]
        return FetchedResponse(url=target.url, status_code=status, headers=headers, content=body)

    return send


async def test_redirect_to_a_private_address_is_refused(dns, monkeypatch):
    dns["public.example"] = [PUBLIC_ADDRESS]
    calls = []
    responses = {
        "https://public.example/": (302, {"location": "http://169.254.169.254/latest/"}, b"")
    }
    monkeypatch.setattr(public_fetch, "_send_plain", _sender(responses, calls))

    with pytest.raises(BlockedDestination):
        await fetch_public("https://public.example/")
    # Only the public hop was sent. The redirect target was never contacted.
    assert calls == [("https://public.example/", PUBLIC_ADDRESS)]


async def test_redirect_between_public_hosts_is_followed(dns, monkeypatch):
    dns["a.example"] = [PUBLIC_ADDRESS]
    dns["b.example"] = ["93.184.216.35"]
    calls = []
    responses = {
        "http://a.example/": (301, {"location": "https://b.example/page"}, b""),
        "https://b.example/page": (200, {"content-type": "text/html"}, b"<p>hello</p>"),
    }
    monkeypatch.setattr(public_fetch, "_send_plain", _sender(responses, calls))

    response = await fetch_public("http://a.example/")
    assert response.status_code == 200
    assert response.url == "https://b.example/page"
    assert response.redirected is True
    assert response.text == "<p>hello</p>"
    assert [address for _, address in calls] == [PUBLIC_ADDRESS, "93.184.216.35"]


async def test_redirect_loop_stops(dns, monkeypatch):
    dns["loop.example"] = [PUBLIC_ADDRESS]
    calls = []
    responses = {"https://loop.example/": (302, {"location": "https://loop.example/"}, b"")}
    monkeypatch.setattr(public_fetch, "_send_plain", _sender(responses, calls))

    with pytest.raises(FetchFailed, match="redirects"):
        await fetch_public("https://loop.example/")
    assert len(calls) == public_fetch.MAX_REDIRECTS + 1


# ── page parsing (Selector.css_first does not exist in Scrapling 0.4.x) ──────


def test_content_extractor_returns_the_main_text():
    html = "<html><body><nav>menu</nav><main>" + "research finding " * 12 + "</main></body></html>"
    text = UnifiedContentExtractor().extract(html)
    assert "research finding" in text
    assert "menu" not in text


async def test_fetch_text_reads_a_page_through_the_browser_path(dns, monkeypatch):
    from rival_search_mcp.utils.scrapling_client import fetch_text

    dns["news.example"] = [PUBLIC_ADDRESS]
    calls = []
    page = b"<html><body><main>The headline of the day.</main></body></html>"
    responses = {"https://news.example/story": (200, {"content-type": "text/html"}, page)}
    monkeypatch.setattr(public_fetch, "_send_with_browser_fingerprint", _sender(responses, calls))

    assert await fetch_text("https://news.example/story") == "The headline of the day."


# ── the tools, through the MCP protocol path ────────────────────────────────


@pytest.mark.parametrize(
    "arguments",
    [
        {"operation": "retrieve", "url": "http://127.0.0.1:8080/"},
        {"operation": "stream", "url": "http://169.254.169.254/latest/meta-data/"},
        {"operation": "extract", "url": "http://10.0.0.1/"},
        {"operation": "find_conflicts", "urls": ["http://127.0.0.1/a", "http://192.168.0.1/b"]},
    ],
)
async def test_content_operations_refuses_non_public_urls(app, arguments):
    async with Client(app) as client:
        with pytest.raises(ToolError, match="does not fetch this URL"):
            await client.call_tool("content_operations", arguments)


async def test_validate_reports_non_public_urls_without_contacting_them(app):
    async with Client(app) as client:
        result = await client.call_tool(
            "content_operations",
            {"operation": "validate", "urls": ["http://127.0.0.1:22/", "http://192.168.0.1/"]},
        )
    rows = result.structured_content["results"]
    assert len(rows) == 2
    for row in rows:
        assert row["status"] is None
        assert row["error"].startswith("not fetched")


async def test_document_analysis_refuses_non_public_urls(app):
    async with Client(app) as client:
        with pytest.raises(ToolError, match="not a public internet address"):
            await client.call_tool(
                "document_analysis", {"url": "http://169.254.169.254/latest/meta-data/"}
            )


async def test_map_website_refuses_non_public_urls(app):
    async with Client(app) as client:
        with pytest.raises(ToolError, match="does not fetch this URL"):
            await client.call_tool("map_website", {"url": "http://10.0.0.1/"})


async def test_map_website_page_count_is_bounded(app):
    async with Client(app) as client:
        with pytest.raises(ToolError):
            await client.call_tool(
                "map_website", {"url": "https://example.com/", "max_pages": 100000}
            )


async def test_document_analysis_refuses_file_urls(app):
    async with Client(app) as client:
        with pytest.raises(ToolError, match="only http and https"):
            await client.call_tool("document_analysis", {"url": "file:///etc/hosts"})


async def test_text_that_mentions_code_or_sql_is_not_rejected(app):
    # A substring blocklist used to refuse any request containing strings
    # such as "eval(" or "drop table", which a research tool sees often.
    text = "Explain why eval( is risky in JavaScript and what DROP TABLE does in SQL. " * 3
    async with Client(app) as client:
        result = await client.call_tool(
            "content_operations", {"operation": "analyze", "content": text}
        )
    assert "blocked" not in result.content[0].text.lower()
