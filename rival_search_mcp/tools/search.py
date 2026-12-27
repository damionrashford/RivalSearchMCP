"""
Search tools for FastMCP server.
Registers web_search across DuckDuckGo, Bing and Wikipedia.
"""

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from rival_search_mcp.tools.limits import TOOL_TIMEOUT_SECONDS
from rival_search_mcp.tools.multi_search import web_search

Query = Annotated[str, Field(description="Search query string", min_length=2, max_length=500)]
NumResults = Annotated[
    int, Field(description="Number of results per engine", ge=1, le=20, default=10)
]
ExtractContent = Annotated[
    bool,
    Field(
        description=(
            "Read each result page and add an excerpt (first 500 characters of its "
            "text) to the result. Slower; pages that cannot be read get no excerpt, "
            "and the report says how many were not read in time."
        )
    ),
]


def register_search_tools(mcp: FastMCP):
    """Register web_search."""

    @mcp.tool(
        name="web_search",
        description=(
            "Concurrent multi-engine web search across DuckDuckGo, Bing and "
            "Wikipedia. Results are deduplicated and merged; failures on any "
            "single engine do not block the others."
        ),
        tags={"search", "web", "duckduckgo", "bing", "wikipedia"},
        meta={
            "version": "2.0",
            "category": "Search",
            "engines": ["duckduckgo", "bing", "wikipedia"],
        },
        annotations={
            "title": "Web Search",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )
    async def web_search_tool(
        query: Query,
        num_results: NumResults = 10,
        extract_content: ExtractContent = False,
    ) -> str:
        """
        Multi-engine search across DuckDuckGo, Bing and Wikipedia.
        """
        return await web_search(
            query=query,
            num_results=num_results,
            extract_content=extract_content,
        )
