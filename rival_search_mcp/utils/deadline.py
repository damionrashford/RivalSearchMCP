"""
The two ways this server stops waiting: one upstream source gets its own
deadline, and several pieces of work can share one. The limits themselves are
in `tools/limits.py`.
"""

import asyncio
from collections.abc import Awaitable, Iterable
from typing import TypeVar

from rival_search_mcp.tools import limits

T = TypeVar("T")


async def run_with_deadline(
    work: Iterable[Awaitable[T]], seconds: float
) -> list["asyncio.Future[T]"]:
    """Run `work` together and stop whatever is still running after `seconds`.

    Returns one task per item, in order. A task that was stopped is
    `cancelled()`; each of the others holds its result or its exception.
    """
    tasks = [asyncio.ensure_future(item) for item in work]
    if tasks:
        try:
            await asyncio.wait(tasks, timeout=seconds)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    return tasks


async def within_source_deadline(call: Awaitable[T], seconds: float | None = None) -> T:
    """What `call` returns. It is cancelled, and TimeoutError raised, when it
    takes longer than `seconds`: by default what one upstream source gets."""
    if seconds is None:
        seconds = limits.SOURCE_TIMEOUT_SECONDS
    return await asyncio.wait_for(call, seconds)
