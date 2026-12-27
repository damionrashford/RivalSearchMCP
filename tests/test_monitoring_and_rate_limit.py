"""
Offline tests for the monitoring routes and the rate-limit key.
"""

from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from rival_search_mcp.middleware import middleware


@pytest.fixture(scope="module")
def http():
    from rival_search_mcp.server import app

    with TestClient(app.http_app()) as client:
        yield client


# ── rate-limit key ──────────────────────────────────────────────────────────


def _request(headers=None, peer="198.51.100.20"):
    return SimpleNamespace(headers=headers or {}, client=SimpleNamespace(host=peer))


def test_stdio_has_one_local_caller(monkeypatch):
    def no_request():
        raise RuntimeError("No active HTTP request found.")

    monkeypatch.setattr(middleware, "get_http_request", no_request)
    assert middleware.caller_identity(None) == "local"


def test_direct_connection_is_keyed_by_peer_address(monkeypatch):
    monkeypatch.setattr(middleware, "get_http_request", lambda: _request())
    assert middleware.caller_identity(None) == "198.51.100.20"


def test_proxied_request_is_keyed_by_the_address_the_proxy_reported(monkeypatch):
    request = _request({"x-forwarded-for": "203.0.113.7"}, peer="10.0.0.2")
    monkeypatch.setattr(middleware, "get_http_request", lambda: request)
    assert middleware.caller_identity(None) == "203.0.113.7"


def test_gateway_authenticated_caller_is_the_key(monkeypatch):
    request = _request({"horizon-actor": "usr_123", "x-forwarded-for": "203.0.113.7"})
    monkeypatch.setattr(middleware, "get_http_request", lambda: request)
    assert middleware.caller_identity(None) == "actor:usr_123"


def test_caller_cannot_pick_its_own_bucket(monkeypatch):
    # A caller can send any X-Forwarded-For it likes; the proxy appends the
    # address it actually saw. Only that last entry is trusted.
    request = _request({"x-forwarded-for": "1.1.1.1, 8.8.8.8, 203.0.113.7"}, peer="10.0.0.2")
    monkeypatch.setattr(middleware, "get_http_request", lambda: request)
    assert middleware.caller_identity(None) == "203.0.113.7"


async def test_one_caller_reaching_the_limit_does_not_block_another(monkeypatch):
    from fastmcp.server.middleware.rate_limiting import (
        RateLimitError,
        SlidingWindowRateLimitingMiddleware,
    )

    limiter = SlidingWindowRateLimitingMiddleware(
        max_requests=1, window_minutes=1, get_client_id=middleware.caller_identity
    )

    async def handled(context):
        return "ok"

    def calling_from(address):
        request = _request({"x-forwarded-for": address})
        monkeypatch.setattr(middleware, "get_http_request", lambda: request)

    calling_from("203.0.113.7")
    assert await limiter.on_request(None, handled) == "ok"
    with pytest.raises(RateLimitError):
        await limiter.on_request(None, handled)

    calling_from("203.0.113.8")
    assert await limiter.on_request(None, handled) == "ok"


# ── monitoring routes ───────────────────────────────────────────────────────


def test_health(http):
    response = http.get("/health")
    assert response.status_code == 200
    assert response.text == "OK"


def test_status_reports_identity_and_uptime_only(http):
    body = http.get("/status").json()
    assert set(body) == {"name", "version", "status", "timestamp", "uptime_seconds"}
    assert body["name"] == "RivalSearchMCP"


def test_metrics_reports_request_counts_not_the_host(http):
    body = http.get("/metrics").json()
    assert set(body) == {"timestamp", "uptime_seconds", "operations"}


def test_tools_route_lists_the_registered_tools(http):
    tools = {tool["name"]: tool for tool in http.get("/tools").json()["tools"]}
    assert {"web_search", "content_operations", "document_analysis", "map_website"} <= set(tools)
    # Read from the live tool, so it names the real parameter.
    assert tools["document_analysis"]["parameters"][-1] == "url"


def test_info_lists_the_same_tools(http):
    info = http.get("/info").json()
    listed = [tool["name"] for tool in http.get("/tools").json()["tools"]]
    assert info["tools"] == listed


@pytest.mark.parametrize("path", ["/performance", "/metrics/prometheus"])
def test_routes_that_only_served_empty_data_are_gone(http, path):
    assert http.get(path).status_code == 404
