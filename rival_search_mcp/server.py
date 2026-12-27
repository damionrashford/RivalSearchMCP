#!/usr/bin/env python3
"""
RivalSearchMCP server: web research and content discovery over MCP.
"""

import os
from importlib.metadata import version
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.skills.provider import SkillsDirectoryProvider

from rival_search_mcp.logging.logger import logger
from rival_search_mcp.middleware import register_middleware
from rival_search_mcp.middleware.cors_validation import CORSOriginValidationMiddleware
from rival_search_mcp.middleware.null_id_validation import NullIdValidationMiddleware
from rival_search_mcp.prompts import register_prompts
from rival_search_mcp.routes.routes import register_custom_routes
from rival_search_mcp.tools.analysis import register_analysis_tools
from rival_search_mcp.tools.github_tool import register_github_tools
from rival_search_mcp.tools.news import register_news_tools
from rival_search_mcp.tools.pdf_tool import register_pdf_tools
from rival_search_mcp.tools.scientific import register_scientific_tools
from rival_search_mcp.tools.search import register_search_tools
from rival_search_mcp.tools.social_media import register_social_media_tools
from rival_search_mcp.tools.traversal import register_traversal_tools

ENVIRONMENT = os.getenv("ENVIRONMENT", "development")
# Loopback unless the operator says otherwise. A container has to set
# HOST=0.0.0.0 to be reachable from outside it.
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# Agent Skills served to clients at skill:// URIs. The same folder is what the
# plugin marketplaces install, so there is one copy of the instructions.
SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"

# Tool lists and source lists are deliberately not repeated here: each tool's
# own description is the single place that says what it does and searches.
SERVER_INSTRUCTIONS = """
Deterministic research and content discovery. No model runs inside this
server: every tool returns the same kind of structured, checkable output for
the same input, for the caller to reason over.

How to use it:
- Search with web_search, social_search, news_aggregation, github_search or
  scientific_research. Each tool's description lists the sources it queries.
- Read what you found with content_operations (operation="retrieve"),
  document_analysis (PDF, Word, text, images) or map_website (a small crawl).
- Check it with content_operations: operation="score" rates sources,
  operation="find_conflicts" compares pages for disagreements,
  operation="validate" checks that links are live.
- research_topic runs a whole search, read and summarise pass in one call.

What to expect:
- Search results carry a quality score per result and an overall confidence.
  Treat low confidence as a reason to cross-check.
- A source that could not be reached is named under "Source notes". A failed
  source is not the same as a source with no results.
- A tool that cannot do its job returns an error that says why, and what to
  change. It does not return an empty success.
- Only public http and https addresses are fetched. Private, loopback and
  link-local addresses are refused.

Skills: this server also publishes an agent skill (skill://rival-search-mcp)
with worked research workflows.
"""

# mask_error_details=True: an unexpected exception reaches the client as a
# generic failure. A message meant for the caller is raised as ToolError.
app = FastMCP(
    name="RivalSearchMCP",
    instructions=SERVER_INSTRUCTIONS,
    version=version("rivalsearchmcp"),
    website_url="https://rivalsearchmcp.com",
    providers=[SkillsDirectoryProvider(SKILLS_DIR)],
    on_duplicate="error",
    mask_error_details=True,
)

register_middleware(app)

register_search_tools(app)
register_traversal_tools(app)
register_analysis_tools(app)
register_scientific_tools(app)
register_social_media_tools(app)
register_news_tools(app)
register_github_tools(app)
register_pdf_tools(app)

register_prompts(app)
register_custom_routes(app)


def _add_http_request_checks():
    """Put the Origin and null-id checks on every HTTP app built from `app`.

    A hosting platform calls app.http_app() itself and never runs main(), so
    passing middleware to run() would not reach it. Each request is also
    handled on its own, with no session kept between requests, which is how a
    host that runs requests on different instances behaves.
    """
    from starlette.middleware import Middleware

    build_http_app = app.http_app

    def http_app(**kwargs):
        middleware = list(kwargs.pop("middleware", None) or [])
        # Inserted in reverse so the Origin check runs outermost.
        middleware.insert(0, Middleware(NullIdValidationMiddleware))
        middleware.insert(0, Middleware(CORSOriginValidationMiddleware))
        kwargs.setdefault("stateless_http", True)
        return build_http_app(middleware=middleware, **kwargs)

    app.http_app = http_app


_add_http_request_checks()


def main() -> None:
    """Serve over HTTP when ENVIRONMENT=production, over stdio otherwise."""
    if ENVIRONMENT == "production":
        logger.info(f"Starting RivalSearchMCP over HTTP on {HOST}:{PORT}")
        app.run(transport="http", host=HOST, port=PORT, log_level=LOG_LEVEL)
    else:
        logger.info("Starting RivalSearchMCP over stdio")
        app.run()


if __name__ == "__main__":
    main()
