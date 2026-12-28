"""Page fetching for the content operations: failures that say why, and one
retry rule.

`scrapling_client` answers None for every failure, which cannot tell a missing
page from an oversized one, so these go to `public_fetch` directly. A URL that
is not public raises BlockedDestination, which is left to the caller.
"""

import asyncio
from collections.abc import Awaitable, Callable

from fastmcp.exceptions import ToolError

from rival_search_mcp.core.fetch.public_fetch import (
    FetchedResponse,
    FetchFailed,
    ResponseTooLarge,
    fetch_public,
    fetch_public_as_browser,
)
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import WORK_BUDGET_SECONDS
from rival_search_mcp.utils.agents import get_random_user_agent

ATTEMPTS = 3
RETRY_DELAY_SECONDS = 1.0
# Three attempts, the pauses between them and a fallback fit in the work budget.
ATTEMPT_TIMEOUT_SECONDS = 20.0
_RETRYABLE_STATUSES = frozenset({408, 425, 429})


class PageUnavailable(FetchFailed):
    """The server answered, but not with a page."""

    def __init__(self, reason: str, *, transient: bool):
        super().__init__(reason)
        self.transient = transient


def _page_body(response: FetchedResponse, *, ok: bool) -> str:
    status = response.status_code
    if not ok:
        transient = status >= 500 or status in _RETRYABLE_STATUSES
        raise PageUnavailable(f"HTTP {status}", transient=transient)
    if not response.text:
        raise PageUnavailable("empty response", transient=True)
    return response.text


async def browser_page(url: str, *, timeout: float = ATTEMPT_TIMEOUT_SECONDS) -> str:
    """The body of `url`, asked for with a browser TLS fingerprint."""
    response = await fetch_public_as_browser(url, timeout=timeout)
    return _page_body(response, ok=response.status_code == 200)


async def plain_page(
    url: str, *, timeout: float = ATTEMPT_TIMEOUT_SECONDS, user_agent: str | None = None
) -> str:
    """The body of `url`, asked for with a plain HTTP client."""
    response = await fetch_public(
        url, headers={"User-Agent": user_agent or get_random_user_agent()}, timeout=timeout
    )
    return _page_body(response, ok=response.status_code < 400)


async def fetch_with_retry(
    url: str,
    fetch: Callable[[str], Awaitable[str]],
    *,
    action: str,
    fallback: Callable[[str], Awaitable[str]] | None = None,
) -> str:
    """`fetch(url)`, tried again after a failure that may pass. When it failed
    without an answer from the server, such as on a connection or certificate
    error, `fallback(url)` is then tried once.

    A blocked URL and an oversized body are answers that no other attempt or
    client would change. A status such as 404 is not asked for again.
    """
    failed = f"Failed to {action} content from {url}"
    try:
        return await asyncio.wait_for(
            _attempts(url, fetch, fallback, failed, action), timeout=WORK_BUDGET_SECONDS
        )
    except TimeoutError as e:
        raise ToolError(
            f"{failed}: no answer within {WORK_BUDGET_SECONDS} seconds. Try again later or "
            "use another source."
        ) from e
    except ResponseTooLarge as e:
        raise ToolError(
            f"{failed}: {e}. Use a smaller page, or document_analysis for a "
            "document of up to 50MB."
        ) from e


async def _attempts(
    url: str,
    fetch: Callable[[str], Awaitable[str]],
    fallback: Callable[[str], Awaitable[str]] | None,
    failed: str,
    action: str,
) -> str:
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return await fetch(url)
        except ResponseTooLarge:
            raise
        except FetchFailed as e:
            failure = e
        permanent = isinstance(failure, PageUnavailable) and not failure.transient
        if permanent:
            break
        logger.warning("%s attempt %d for %s failed: %s", action, attempt, url, failure)
        if attempt < ATTEMPTS:
            await asyncio.sleep(RETRY_DELAY_SECONDS)

    reason = str(failure)
    # PageUnavailable means the server answered; another client is not asked.
    if fallback is not None and not isinstance(failure, PageUnavailable):
        try:
            return await fallback(url)
        except ResponseTooLarge:
            raise
        except FetchFailed as e:
            permanent = isinstance(e, PageUnavailable) and not e.transient
            if str(e) != reason:
                reason = f"{reason} (plain client: {e})"
    if permanent:
        raise ToolError(f"{failed}: {reason}. Check the URL or use another source.")
    raise ToolError(
        f"{failed} after {ATTEMPTS} attempts: {reason}. Try again later or use another source."
    )
