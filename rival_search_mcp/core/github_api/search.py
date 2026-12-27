"""
GitHub repository search using public API.
No authentication required for public repository searches.
"""

import base64
from datetime import UTC, datetime
from typing import Any

import httpx
from fastmcp.exceptions import ToolError

from rival_search_mcp.logging.logger import logger
from rival_search_mcp.utils.deadline import within_source_deadline

_MAX_RESULTS = 30


class GitHubSearch:
    """Search GitHub repositories without authentication.

    GitHub limits anonymous requests per IP and says in its response when the
    limit lifts. Requests are not counted here: the count would be one
    instance's, not what GitHub sees.
    """

    def __init__(self):
        self.api_url = "https://api.github.com"
        self.headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "RivalSearchMCP/1.0",
        }

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        """GET from the GitHub API. A 404 is returned; every other failure,
        including no answer in time, raises ToolError."""
        try:
            async with httpx.AsyncClient(headers=self.headers, timeout=30.0) as client:
                response = await within_source_deadline(client.get(url, params=params))
        except (TimeoutError, httpx.TimeoutException) as e:
            raise ToolError("GitHub timed out. Try again.") from e
        except httpx.HTTPError as e:
            raise ToolError(f"Could not reach GitHub ({type(e).__name__}). Try again.") from e

        status = response.status_code
        if status in (200, 404):
            return response

        headers = response.headers
        retry_after = headers.get("retry-after")
        if status == 429 or (
            status == 403 and (retry_after or headers.get("x-ratelimit-remaining") == "0")
        ):
            raise ToolError(f"GitHub rate limit reached{_reset_hint(headers)}.")
        if status == 422:
            raise ToolError("GitHub rejected the search query (HTTP 422). Simplify the query.")
        raise ToolError(f"GitHub API returned HTTP {status}. Try again later.")

    async def search_repositories(
        self,
        query: str,
        language: str | None = None,
        sort: str = "stars",
        order: str = "desc",
        per_page: int = 10,
    ) -> list[dict[str, Any]]:
        """
        Search GitHub repositories.

        Args:
            query: Search query
            language: Filter by programming language
            sort: Sort by (stars, forks, updated)
            order: Order (desc, asc)
            per_page: Results per page (at most 30)

        Returns:
            List of repository dictionaries
        """
        # Build search query
        search_query = query
        if language:
            # Quoted so that names with spaces ("Jupyter Notebook") stay one term.
            search_query += f' language:"{language.replace(chr(34), "")}"'

        params = {
            "q": search_query,
            "sort": sort,
            "order": order,
            "per_page": min(per_page, _MAX_RESULTS),
        }
        response = await self._get(f"{self.api_url}/search/repositories", params)
        if response.status_code != 200:
            raise ToolError(f"GitHub API returned HTTP {response.status_code}. Try again later.")

        repositories = []
        for repo in response.json().get("items", []):
            repositories.append(
                {
                    "name": repo.get("full_name", ""),
                    "description": repo.get("description", ""),
                    "url": repo.get("html_url", ""),
                    "stars": repo.get("stargazers_count", 0),
                    "forks": repo.get("forks_count", 0),
                    "language": repo.get("language", ""),
                    "open_issues": repo.get("open_issues_count", 0),
                    "created_at": repo.get("created_at", ""),
                    "updated_at": repo.get("updated_at", ""),
                    "topics": repo.get("topics", []),
                    "owner": repo.get("owner", {}).get("login", ""),
                    "source": "github",
                }
            )

        logger.info(f"Found {len(repositories)} GitHub repositories for: {query}")
        return repositories

    async def get_readme(self, owner: str, repo: str) -> str | None:
        """
        Get repository README content.

        Args:
            owner: Repository owner
            repo: Repository name

        Returns:
            README content, or None when the repository has no README.

        Raises:
            ToolError: GitHub could not be asked.
        """
        response = await self._get(f"{self.api_url}/repos/{owner}/{repo}/readme")
        if response.status_code == 404:
            return None

        content = base64.b64decode(response.json().get("content", ""))
        logger.info(f"Retrieved README for {owner}/{repo}")
        return content.decode("utf-8", "replace")


def _reset_hint(headers: httpx.Headers) -> str:
    """When the limit lifts, as far as the response headers say."""
    retry_after = headers.get("retry-after", "")
    if retry_after.isdigit():
        return f", retry in {retry_after} seconds"
    reset = headers.get("x-ratelimit-reset", "")
    if reset.isdigit():
        at = datetime.fromtimestamp(int(reset), tz=UTC)
        return f", it resets at {at:%Y-%m-%d %H:%M:%S} UTC"
    return ", try again in a few minutes"
