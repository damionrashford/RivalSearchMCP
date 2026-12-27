#!/usr/bin/env python3
"""Check RivalSearchMCP the way a deployed client reaches it: over HTTP.

    python scripts/deployed_format_check.py            # start a local server and check it
    python scripts/deployed_format_check.py <mcp-url>  # check a running deployment

An in-process test proves the code runs. It does not prove the server works
when each request arrives on its own over HTTP with no session, or that the
sources answer from where the server is hosted. This script makes one small
call per tool over Streamable HTTP and prints, for every tool and every
source, whether it answered, how long it took and how much came back.

With no URL it builds the HTTP application the way a hosting platform does
(`app.http_app()`) and sends the requests through it in this process. No port
is opened and nothing is left running.

Exit status is 1 if any tool failed outright, 0 otherwise. A source that
could not be read is reported but does not fail the run.
"""

from __future__ import annotations

import asyncio
import re
import sys
import time

from fastmcp import Client
from fastmcp.exceptions import ToolError

TOOL_CALLS: list[tuple[str, str, dict]] = [
    ("web_search", "web_search", {"query": "model context protocol", "num_results": 3}),
    (
        "web_search + excerpts",
        "web_search",
        {"query": "python asyncio tutorial", "num_results": 2, "extract_content": True},
    ),
    (
        "social_search",
        "social_search",
        {"query": "rust programming", "max_results_per_platform": 2},
    ),
    ("news_aggregation", "news_aggregation", {"query": "open source software", "max_results": 5}),
    (
        "scientific_research papers",
        "scientific_research",
        {"query": "transformer attention", "operation": "academic_search", "max_results": 5},
    ),
    (
        "scientific_research datasets",
        "scientific_research",
        {"query": "climate temperature", "operation": "dataset_discovery", "max_results": 5},
    ),
    ("github_search", "github_search", {"query": "fastmcp", "max_results": 3}),
    (
        "content_operations retrieve",
        "content_operations",
        {"operation": "retrieve", "url": "https://en.wikipedia.org/wiki/Web_scraping"},
    ),
    (
        "content_operations validate",
        "content_operations",
        {"operation": "validate", "urls": ["https://www.python.org/", "https://example.com/"]},
    ),
    (
        "document_analysis",
        "document_analysis",
        {"url": "https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf"},
    ),
    (
        "map_website",
        "map_website",
        {"url": "https://www.python.org/", "max_pages": 2, "max_depth": 1},
    ),
    (
        "research_topic",
        "research_topic",
        {"topic": "what is the model context protocol", "max_sources": 2},
    ),
]

_FAILED_SOURCE = re.compile(r"^- \*\*(.+?)\*\* could not be read: (.+)$", re.MULTILINE)


def _text_of(result) -> str:
    return "\n".join(block.text for block in result.content if hasattr(block, "text"))


async def check(client: Client, where: str) -> bool:
    all_tools_answered = True
    async with client:
        tools = sorted(tool.name for tool in await client.list_tools())
        print(f"server: {where}")
        print(f"tools ({len(tools)}): {', '.join(tools)}")

        resources = [str(r.uri) for r in await client.list_resources()]
        skills = sorted(uri for uri in resources if uri.startswith("skill://"))
        print(f"skills: {', '.join(skills) if skills else 'none published'}\n")

        header = f"{'call':<30} {'result':<7} {'seconds':>7} {'chars':>7}"
        print(f"{header}  sources that could not be read")
        for label, tool, arguments in TOOL_CALLS:
            started = time.perf_counter()
            try:
                result = await client.call_tool(tool, arguments)
            except ToolError as error:
                all_tools_answered = False
                elapsed = time.perf_counter() - started
                print(f"{label:<30} {'FAILED':<7} {elapsed:>7.1f} {'-':>7}  {str(error)[:150]}")
                continue
            elapsed = time.perf_counter() - started
            text = _text_of(result)
            failed = "; ".join(
                f"{source} ({reason[:60]})" for source, reason in _FAILED_SOURCE.findall(text)
            )
            print(f"{label:<30} {'ok':<7} {elapsed:>7.1f} {len(text):>7}  {failed or '-'}")
    return all_tools_answered


async def main() -> int:
    if len(sys.argv) > 1:
        url = sys.argv[1]
        return 0 if await check(Client(url), url) else 1

    from fastmcp.utilities.tests import asgi_server

    from rival_search_mcp.server import app

    async with asgi_server(app) as running:
        ok = await check(running.client(), "this checkout, over in-process HTTP")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
