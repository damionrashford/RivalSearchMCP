"""
A source that did not answer, as opposed to one that answered with nothing.

Social and news sources raise SourceFailed, so a block or an outage is never
reported to the caller as "no results".
"""

import functools
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx

from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools import limits
from rival_search_mcp.utils.deadline import within_source_deadline

_T = TypeVar("_T")


class SourceFailed(Exception):
    """The message is shown to the client: it says what happened (a status
    code, a timeout) and nothing about the server's internals."""


def failure_reason(error: BaseException) -> str:
    """A client-safe description of why a source failed."""
    if isinstance(error, SourceFailed):
        return str(error)
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return "timed out"
    if isinstance(error, httpx.HTTPError):
        return "network error"
    if isinstance(error, ValueError):
        return "unreadable response"
    return "unexpected error"


def reports_failure(
    search: Callable[..., Awaitable[_T]], *, archive: bool = False
) -> Callable[..., Awaitable[_T]]:
    """Give a source its deadline, and turn the ways it can fail (refusal, too
    slow, network, unparseable body) into SourceFailed.

    Anything else is left to propagate: the tool that fans out reports it as
    an unexpected error and logs its traceback.
    """

    @functools.wraps(search)
    async def wrapper(*args: Any, **kwargs: Any) -> _T:
        try:
            seconds = limits.ARCHIVE_SOURCE_TIMEOUT_SECONDS if archive else None
            return await within_source_deadline(search(*args, **kwargs), seconds)
        except (SourceFailed, TimeoutError, httpx.HTTPError, ValueError) as error:
            reason = failure_reason(error)
            logger.warning("%s failed: %s", search.__qualname__, reason)
            raise SourceFailed(reason) from error

    return wrapper


# For an archive that is known to answer slowly: the same, with a longer limit.
reports_archive_failure = functools.partial(reports_failure, archive=True)
