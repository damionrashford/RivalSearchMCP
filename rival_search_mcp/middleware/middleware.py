"""
Production middleware for RivalSearchMCP.

One custom middleware class lives here: PerformanceMonitoringMiddleware
(powers /metrics). Everything else in the stack is the FastMCP built-in
version -- see register_middleware() at the bottom.

Which addresses a tool may fetch is not decided here. That check sits in
rival_search_mcp.core.fetch.public_fetch, next to the request, so it also
covers redirects.
"""

import logging
import os
import tempfile
import time
from collections import defaultdict
from typing import Any

from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import Middleware, MiddlewareContext


class PerformanceMonitoringMiddleware(Middleware):
    """Middleware for performance monitoring and metrics collection."""

    def __init__(self):
        self.operation_times = defaultdict(list)
        self.operation_counts = defaultdict(int)
        self.error_counts = defaultdict(int)
        self.logger = logging.getLogger("performance")

    async def on_request(self, context: MiddlewareContext, call_next):
        start_time = time.perf_counter()
        operation = context.method

        try:
            result = await call_next(context)
            duration = time.perf_counter() - start_time

            self.operation_times[operation].append(duration)
            self.operation_counts[operation] += 1

            if len(self.operation_times[operation]) > 100:
                self.operation_times[operation] = self.operation_times[operation][-100:]

            return result

        except Exception:
            duration = time.perf_counter() - start_time
            self.error_counts[operation] += 1
            self.operation_times[operation].append(duration)
            self.operation_counts[operation] += 1
            raise

    def get_metrics(self) -> dict[str, Any]:
        """Get current performance metrics."""
        metrics = {}

        for operation in self.operation_counts:
            times = self.operation_times[operation]
            if times:
                metrics[operation] = {
                    "count": self.operation_counts[operation],
                    "error_count": self.error_counts[operation],
                    "avg_time_ms": (sum(times) / len(times)) * 1000,
                    "min_time_ms": min(times) * 1000,
                    "max_time_ms": max(times) * 1000,
                    "success_rate": 1
                    - (self.error_counts[operation] / self.operation_counts[operation]),
                }

        return metrics


# One instance, kept at module level so the /metrics route can read it.
performance_monitoring = PerformanceMonitoringMiddleware()


# Set by the hosting gateway after it has authenticated the caller. It strips
# any copy a client sends, so the value can be trusted.
GATEWAY_ACTOR_HEADER = "horizon-actor"


def caller_identity(context: MiddlewareContext) -> str:
    """Rate-limit key: who the request came from, as well as that is known.

    In order: the caller the hosting gateway authenticated, when gateway
    authentication is on; otherwise the network address. Behind a proxy the
    peer address is the proxy's, so the last entry of X-Forwarded-For is used
    when present. That entry is written by the proxy nearest this server, so
    a caller cannot forge it (earlier entries are whatever the caller sent).

    The counters live in this process. A host that runs requests on several
    instances therefore counts per instance; a limit shared by all instances
    would need storage outside the process.
    """
    try:
        request = get_http_request()
    except RuntimeError:
        # stdio transport: a single local client.
        return "local"
    actor = request.headers.get(GATEWAY_ACTOR_HEADER, "").strip()
    if actor:
        return f"actor:{actor}"
    forwarded_for = request.headers.get("x-forwarded-for", "")
    if forwarded_for.strip():
        return forwarded_for.rsplit(",", 1)[-1].strip()
    return request.client.host if request.client else "unknown"


def register_middleware(mcp) -> None:
    """Register the production middleware stack.

    Order is load-bearing: error handling must be outermost to catch
    everything below; rate limiting must precede caching so cache hits
    don't bypass quotas; caching must precede performance/timing so
    metrics reflect handler work, not cache-hit speed; response-limiting
    is innermost so it sees the final payload before it leaves.
    """
    from pathlib import Path

    from fastmcp.server.middleware.caching import (
        CallToolSettings,
        GetPromptSettings,
        ListPromptsSettings,
        ListResourcesSettings,
        ListToolsSettings,
        ReadResourceSettings,
        ResponseCachingMiddleware,
    )
    from fastmcp.server.middleware.error_handling import (
        ErrorHandlingMiddleware as BuiltinErrorHandlingMiddleware,
    )
    from fastmcp.server.middleware.logging import LoggingMiddleware as BuiltinLoggingMiddleware
    from fastmcp.server.middleware.rate_limiting import (
        SlidingWindowRateLimitingMiddleware,
    )
    from fastmcp.server.middleware.response_limiting import ResponseLimitingMiddleware
    from fastmcp.server.middleware.timing import TimingMiddleware as BuiltinTimingMiddleware

    mcp.add_middleware(
        BuiltinErrorHandlingMiddleware(
            include_traceback=False,
            transform_errors=False,
        )
    )

    # Sliding window so burst traffic can't mask sustained abuse. One bucket
    # per caller address: without get_client_id the limiter uses a single
    # bucket for everyone, and one busy caller locks all the others out.
    mcp.add_middleware(
        SlidingWindowRateLimitingMiddleware(
            max_requests=100,
            window_minutes=1,
            get_client_id=caller_identity,
        )
    )

    try:
        from key_value.aio.stores.filetree import (
            FileTreeStore,
            FileTreeV1CollectionSanitizationStrategy,
            FileTreeV1KeySanitizationStrategy,
        )

        # The temp directory is the one place that is writable on every host
        # this runs on, including the hosted runtime. A fixed name there can
        # be created first by another local account, which could then read or
        # replace cached tool results, so the folder is per user and is used
        # only if this user owns it and nobody else can open it.
        cache_dir = Path(tempfile.gettempdir()) / f"rivalsearch-response-cache-{os.getuid()}"
        cache_dir.mkdir(mode=0o700, exist_ok=True)
        owner = cache_dir.stat()
        if owner.st_uid == os.getuid() and not owner.st_mode & 0o077:
            cache_store = FileTreeStore(
                data_directory=cache_dir,
                key_sanitization_strategy=FileTreeV1KeySanitizationStrategy(cache_dir),
                collection_sanitization_strategy=FileTreeV1CollectionSanitizationStrategy(
                    cache_dir
                ),
            )
            caching_kwargs = {"cache_storage": cache_store}
        else:
            logging.getLogger("middleware").warning(
                "%s is not private to this user; caching tool results in memory", cache_dir
            )
            caching_kwargs = {}
    except ImportError:
        caching_kwargs = {}

    # Caching tools/list (the library default) freezes tool schemas
    # against the client until the TTL expires -- annotation or param
    # edits won't propagate. Same for the other list/read/get surfaces.
    # Only call_tool is safe to cache, and only for the two URL-
    # fetching tools whose output is a near-pure function of the URL;
    # caching search-family tools serves stale results and masks
    # transient source flakes (a 0-result Reddit response stays for 5m).
    _disabled = {"enabled": False}
    mcp.add_middleware(
        ResponseCachingMiddleware(
            list_tools_settings=ListToolsSettings(**_disabled),
            list_resources_settings=ListResourcesSettings(**_disabled),
            list_prompts_settings=ListPromptsSettings(**_disabled),
            read_resource_settings=ReadResourceSettings(**_disabled),
            get_prompt_settings=GetPromptSettings(**_disabled),
            call_tool_settings=CallToolSettings(
                ttl=300,
                included_tools=["content_operations", "document_analysis"],
            ),
            **caching_kwargs,
        )
    )

    mcp.add_middleware(performance_monitoring)
    mcp.add_middleware(BuiltinTimingMiddleware())
    mcp.add_middleware(
        BuiltinLoggingMiddleware(
            include_payloads=True,
            max_payload_length=500,
        )
    )

    mcp.add_middleware(
        ResponseLimitingMiddleware(
            max_size=1_000_000,
            tools=["content_operations", "map_website", "document_analysis"],
        )
    )

    logging.getLogger("middleware").info(
        "Middleware stack registered: error, rate-limit, cache, "
        "perf, timing, logging, response-limit"
    )
