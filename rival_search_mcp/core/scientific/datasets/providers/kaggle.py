"""
Kaggle dataset search provider.

Uses Kaggle's public `/api/v1/datasets/list` endpoint. Most Kaggle
API endpoints require a signed kaggle.json key, but the list
endpoint accepts anonymous queries. Its pages hold 20 datasets and it
answers HTTP 400 to a `size` parameter, so at most 20 come back.
"""

from typing import Any

import httpx

from rival_search_mcp.logging.logger import logger

from ...sources import SourceError

_API_BASE = "https://www.kaggle.com/api/v1"


class KaggleDatasetProvider:
    """Search Kaggle datasets via the public list endpoint."""

    def __init__(self):
        self.headers = {
            "User-Agent": (
                "rivalsearchmcp/1.0 " "(+https://github.com/damionrashford/RivalSearchMCP)"
            ),
            "Accept": "application/json",
        }

    async def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Datasets matching `query`, from the first page of results. Raises
        SourceError."""
        params: dict[str, Any] = {"search": query, "page": 1}

        async with httpx.AsyncClient(
            headers=self.headers, timeout=30.0, follow_redirects=True
        ) as client:
            r = await client.get(f"{_API_BASE}/datasets/list", params=params)
            if r.status_code != 200:
                raise SourceError(f"HTTP {r.status_code}")
            datasets = r.json()
            out = [self._format(d) for d in datasets[:limit]]
            logger.info("kaggle: %d for %r", len(out), query)
            return out

    def _format(self, ds: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": ds.get("id"),
            "title": ds.get("title") or ds.get("titleNullable") or "",
            "description": ds.get("subtitle") or ds.get("subtitleNullable") or "",
            "owner_name": ds.get("ownerName") or ds.get("ownerNameNullable") or "",
            "url": ds.get("url") or ds.get("urlNullable") or "",
            "license": ds.get("licenseName") or ds.get("licenseNameNullable") or "",
            "size_bytes": ds.get("totalBytes") or ds.get("totalBytesNullable"),
            "download_count": ds.get("downloadCount", 0),
            "vote_count": ds.get("voteCount", 0),
            "last_updated": ds.get("lastUpdated"),
            "tags": [tag.get("name", "") for tag in ds.get("tags", []) if tag.get("name")],
            "source": "kaggle",
        }
