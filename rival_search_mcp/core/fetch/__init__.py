"""
HTTP fetch helpers. `base_fetch_url` is what the `extract` operation reads a
page with.

For TLS-fingerprint-safe fetches without the cache use
`rival_search_mcp/utils/scrapling_client.py` directly.
"""

from .base import base_fetch_url

__all__ = ["base_fetch_url"]
