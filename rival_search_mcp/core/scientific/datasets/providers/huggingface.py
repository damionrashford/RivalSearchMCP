"""
HuggingFace Hub dataset search provider.

Public `/api/datasets` endpoint; no authentication required.
Supports full-text search via the `search` query parameter and
returns up to 100 dataset records with downloads, likes, tags,
and last-modified timestamps.
"""

from typing import Any

import httpx

from rival_search_mcp.logging.logger import logger

from ...sources import SourceError

_API_BASE = "https://huggingface.co/api"

_MAX_PAGE = 100
_MAX_DESCRIPTION_CHARS = 500


class HuggingFaceDatasetProvider:
    """Search HuggingFace Hub datasets."""

    def __init__(self):
        self.headers = {
            "User-Agent": (
                "rivalsearchmcp/1.0 " "(+https://github.com/damionrashford/RivalSearchMCP)"
            ),
            "Accept": "application/json",
        }

    async def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Datasets matching `query`. Raises SourceError."""
        params = {"search": query, "limit": min(limit, _MAX_PAGE)}
        async with httpx.AsyncClient(
            headers=self.headers, timeout=30.0, follow_redirects=True
        ) as client:
            r = await client.get(f"{_API_BASE}/datasets", params=params)
            if r.status_code != 200:
                raise SourceError(f"HTTP {r.status_code}")
            datasets = r.json()
            out = [self._format(d) for d in datasets[:limit]]
            logger.info("huggingface: %d for %r", len(out), query)
            return out

    def _format(self, dataset: dict[str, Any]) -> dict[str, Any]:
        ds_id = dataset.get("id", "")
        title = ds_id.split("/")[-1] if ds_id else ""
        description = (dataset.get("description") or "").strip()[:_MAX_DESCRIPTION_CHARS]
        return {
            "id": ds_id,
            "title": title,
            "description": description,
            "author": dataset.get("author"),
            "url": f"https://huggingface.co/datasets/{ds_id}" if ds_id else "",
            "downloads": dataset.get("downloads", 0),
            "likes": dataset.get("likes", 0),
            "last_modified": dataset.get("lastModified"),
            "tags": dataset.get("tags", []),
            "source": "huggingface",
        }
