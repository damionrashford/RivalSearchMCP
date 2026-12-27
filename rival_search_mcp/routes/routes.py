"""
Monitoring routes for RivalSearchMCP: /health, /status, /metrics, /info, /tools.

These routes need no credentials, so they report only what any caller may
know: the server's name and version, how long it has been up, per-method
request counts and timings, and the tool list. They do not report the host's
environment, and a failure is logged, not returned.
"""

import time
from datetime import datetime
from importlib.metadata import version

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse

from rival_search_mcp.logging.logger import logger
from rival_search_mcp.middleware.middleware import performance_monitoring

SERVER_NAME = "RivalSearchMCP"
SERVER_VERSION = version("rivalsearchmcp")

_started_at = time.monotonic()


def register_custom_routes(mcp):
    """Register custom routes with the FastMCP server."""

    async def _tool_summaries():
        tools = await mcp.list_tools(run_middleware=False)
        return [
            {
                "name": tool.name,
                "description": (tool.description or "").strip().split("\n")[0],
                "parameters": sorted((tool.parameters or {}).get("properties", {})),
            }
            for tool in sorted(tools, key=lambda tool: tool.name)
        ]

    @mcp.custom_route("/health", methods=["GET"])
    async def health_check(request: Request) -> PlainTextResponse:
        """Health check endpoint for monitoring."""
        return PlainTextResponse(content="OK")

    @mcp.custom_route("/status", methods=["GET"])
    async def status_endpoint(request: Request) -> JSONResponse:
        """Name, version and uptime."""
        return JSONResponse(
            {
                "name": SERVER_NAME,
                "version": SERVER_VERSION,
                "status": "operational",
                "timestamp": datetime.now().isoformat(),
                "uptime_seconds": round(time.monotonic() - _started_at),
            }
        )

    @mcp.custom_route("/metrics", methods=["GET"])
    async def metrics_endpoint(request: Request) -> JSONResponse:
        """Request counts and timings per MCP method since the server started."""
        return JSONResponse(
            {
                "timestamp": datetime.now().isoformat(),
                "uptime_seconds": round(time.monotonic() - _started_at),
                "operations": performance_monitoring.get_metrics(),
            }
        )

    @mcp.custom_route("/info", methods=["GET"])
    async def info_endpoint(request: Request) -> JSONResponse:
        """Server description and the routes it serves."""
        try:
            tool_names = [tool["name"] for tool in await _tool_summaries()]
        except Exception:
            logger.exception("Info endpoint failed")
            return JSONResponse({"error": "info unavailable"}, status_code=500)
        return JSONResponse(
            {
                "name": SERVER_NAME,
                "description": "Web research and content discovery MCP server",
                "version": SERVER_VERSION,
                "license": "MIT",
                "tools": tool_names,
                "endpoints": {
                    "health": "/health",
                    "status": "/status",
                    "metrics": "/metrics",
                    "info": "/info",
                    "tools": "/tools",
                },
            }
        )

    @mcp.custom_route("/tools", methods=["GET"])
    async def tools_endpoint(request: Request) -> JSONResponse:
        """The registered tools, read from the server so the list cannot drift."""
        try:
            return JSONResponse({"tools": await _tool_summaries()})
        except Exception:
            logger.exception("Tools endpoint failed")
            return JSONResponse({"error": "tools unavailable"}, status_code=500)

    logger.info("Custom routes registered successfully")
