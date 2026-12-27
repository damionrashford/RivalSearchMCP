"""
The server as a deployed client reaches it: over Streamable HTTP, with each
request handled on its own and no session kept between requests.

These tests build the real HTTP application (`app.http_app()`, the same call a
hosting platform makes) and send requests through it in-process with FastMCP's
`asgi_client` / `asgi_server` helpers. No socket is opened and no network is
used: the tool calls here are ones that are refused or answered locally.
"""

import pytest
from fastmcp.exceptions import ToolError
from fastmcp.utilities.tests import asgi_client, asgi_server

EXPECTED_TOOLS = {
    "web_search",
    "social_search",
    "news_aggregation",
    "github_search",
    "scientific_research",
    "content_operations",
    "research_topic",
    "document_analysis",
    "map_website",
}


@pytest.fixture
def app():
    from rival_search_mcp.server import app as server_app

    return server_app


async def test_tools_are_listed_over_http(app):
    async with asgi_client(app) as client:
        tools = await client.list_tools()
    assert {tool.name for tool in tools} == EXPECTED_TOOLS


async def test_requests_do_not_depend_on_a_session(app):
    # Each client here is a separate connection with nothing shared, which is
    # what consecutive requests look like on a host that runs every request on
    # a different instance.
    async with asgi_server(app) as running:
        async with running.client() as first:
            first_tools = {tool.name for tool in await first.list_tools()}
        async with running.client() as second:
            result = await second.call_tool(
                "content_operations",
                {"operation": "analyze", "content": "Rust is fast. Rust is safe. " * 5},
            )
    assert first_tools == EXPECTED_TOOLS
    assert result.content[0].text


async def test_refusal_reaches_the_client_as_an_error_over_http(app):
    async with asgi_client(app) as client:
        with pytest.raises(ToolError, match="does not fetch this URL"):
            await client.call_tool(
                "content_operations",
                {"operation": "retrieve", "url": "http://169.254.169.254/latest/meta-data/"},
            )


async def test_agent_skill_is_published(app):
    async with asgi_client(app) as client:
        uris = {str(resource.uri) for resource in await client.list_resources()}
        assert "skill://rival-search-mcp/SKILL.md" in uris
        contents = await client.read_resource("skill://rival-search-mcp/SKILL.md")
    assert "name: rival-search-mcp" in contents[0].text


async def test_monitoring_routes_and_origin_check(app):
    async with asgi_server(app) as running, running.http_client() as http:
        assert (await http.get("/health")).text == "OK"
        status = (await http.get("/status")).json()
        assert status["name"] == "RivalSearchMCP"

        blocked = await http.post(
            "/mcp",
            headers={"Origin": "https://attacker.example", "Content-Type": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert blocked.status_code == 403
