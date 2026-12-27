"""
GitHub repository search tools for FastMCP server.
Searches public GitHub repositories without authentication.
"""

from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from rival_search_mcp.core.github_api import GitHubSearch
from rival_search_mcp.core.quality import assess_results
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import TOOL_TIMEOUT_SECONDS
from rival_search_mcp.utils.markdown_formatter import format_github_markdown

_README_PREVIEW_CHARS = 1000


def register_github_tools(mcp: FastMCP):
    """Register GitHub repository search tools."""

    github_api = GitHubSearch()

    @mcp.tool(
        annotations={
            "title": "GitHub Search",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )
    async def github_search(
        query: Annotated[
            str, Field(description='Search query, e.g. "web framework" or "machine learning"')
        ],
        language: Annotated[
            str | None,
            Field(description='Programming language, e.g. "Python" or "Jupyter Notebook"'),
        ] = None,
        sort: Annotated[
            Literal["stars", "forks", "updated"], Field(description="Sort order, highest first")
        ] = "stars",
        max_results: Annotated[
            int, Field(description="Maximum repositories to return", ge=1, le=30)
        ] = 10,
        include_readme: Annotated[
            bool,
            Field(
                description=(
                    "Also fetch the README of the top result only (one more request "
                    "against the rate limit)"
                )
            ),
        ] = False,
    ) -> str:
        """
        Search GitHub repositories without authentication.

        Searches public GitHub repositories using the public API.
        No authentication token required. `include_readme` fetches the README of
        the top result only.
        """
        logger.info("GitHub search for: %s", query)

        repositories = await github_api.search_repositories(
            query=query, language=language, sort=sort, per_page=max_results
        )
        if not repositories:
            raise ToolError(
                f"github_search found no repositories for {query!r}. "
                "Try fewer words or drop the `language` filter."
            )

        # Optionally fetch README for top result
        readme_note = ""
        if include_readme:
            top_repo = repositories[0]
            owner, repo_name = top_repo["name"].split("/")
            try:
                readme = await github_api.get_readme(owner, repo_name)
            except ToolError as e:
                # The search itself succeeded; keep it and say why the README is missing.
                top_repo["readme_error"] = str(e)
                # The formatter does not render `readme_error`.
                readme_note = f"\n\n**README of {top_repo['name']} not included:** {e}"
            else:
                if readme:
                    top_repo["readme"] = readme[:_README_PREVIEW_CHARS]

        report = format_github_markdown(query, assess_results(repositories, skip_bad_urls=True))
        return report + readme_note
