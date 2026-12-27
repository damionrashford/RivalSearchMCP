"""The `validate` operation: liveness, redirects and paywalls for many URLs.

A URL that cannot be checked is a row with an `error`, not a failed call.
"""

import re
from typing import Any

import httpx
from fastmcp.tools import ToolResult

from rival_search_mcp.core.fetch.public_fetch import BlockedDestination, FetchFailed, fetch_public
from rival_search_mcp.tools.limits import SOURCE_TIMEOUT_SECONDS
from rival_search_mcp.utils.deadline import run_with_deadline

from .report import report_result

_PAYWALL_PATTERNS = re.compile(
    r"(login|signin|subscribe|paywall|account|register|checkout|"
    r"membership|access-denied|gate|metered)",
    re.IGNORECASE,
)
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


async def validate_urls(urls: list[str]) -> ToolResult:
    """One row per URL and the counts of live, dead, paywalled and errored."""
    # They start together, so the shared deadline is each URL's own limit.
    tasks = await run_with_deadline([_check_url(u) for u in urls], SOURCE_TIMEOUT_SECONDS)
    rows: list[dict[str, Any]] = [
        (
            {**_row(url), "error": f"timed out after {SOURCE_TIMEOUT_SECONDS}s"}
            if task.cancelled()
            else task.result()
        )
        for url, task in zip(urls, tasks)
    ]
    counts = {
        "live": sum(
            1 for r in rows if r["status"] and 200 <= r["status"] < 400 and not r["paywall"]
        ),
        "dead": sum(1 for r in rows if r["status"] and r["status"] >= 400),
        "paywalled": sum(1 for r in rows if r["paywall"]),
        "errored": sum(1 for r in rows if r["error"] and not r["status"]),
        "total": len(urls),
    }
    return report_result(
        {
            "topic": f"URL Validation ({len(urls)} URLs)",
            "summary": (
                f"{len(urls)} URLs checked: {counts['live']} live, "
                f"{counts['dead']} dead/error-status, {counts['paywalled']} paywalled, "
                f"{counts['errored']} network error or timeout."
            ),
            "results": rows,
            "summary_counts": counts,
            "status": "success",
        }
    )


def _row(target: str) -> dict[str, Any]:
    """The row for a URL about which nothing is known yet."""
    return {
        "url": target,
        "status": None,
        "redirected": False,
        "final_url": target,
        "paywall": False,
        "last_modified": None,
        "error": None,
    }


async def _check_url(target: str) -> dict[str, Any]:
    row = _row(target)
    try:
        response = await fetch_public(target, method="HEAD", headers=_BROWSER_HEADERS, timeout=10.0)
        ok_statuses = (200,)
        # Some servers reject HEAD; ask again with a one-byte GET.
        if response.status_code == 405:
            response = await fetch_public(
                target, headers={**_BROWSER_HEADERS, "Range": "bytes=0-0"}, timeout=10.0
            )
            ok_statuses = (200, 206)
    except BlockedDestination as e:
        row["error"] = f"not fetched: {e}"
        return row
    except (FetchFailed, httpx.InvalidURL) as e:
        row["error"] = str(e)
        return row

    row["status"] = response.status_code
    if response.redirected:
        row["final_url"] = response.url
        row["redirected"] = True
    row["last_modified"] = response.headers.get("last-modified")
    if response.status_code in ok_statuses:
        row["paywall"] = bool(_PAYWALL_PATTERNS.search(row["final_url"]))
    return row
