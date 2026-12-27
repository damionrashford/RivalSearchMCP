"""
Zenodo dataset search provider.

Zenodo (zenodo.org) is CERN's open-science repository: datasets,
software, papers, posters, presentations, images, videos, etc. All
records are citable (DOI per record) and most are CC-licensed. No
authentication required for read-only queries.

We restrict to `type=dataset` so the dataset discovery tool stays
focused -- callers who want the other content types can use the
academic search tool instead.
"""

from typing import Any

import httpx

from rival_search_mcp.logging.logger import logger

from ...sources import SourceError

_MAX_PAGE = 100
_MAX_DESCRIPTION_CHARS = 500


class ZenodoDatasetProvider:
    """Search Zenodo datasets via the public REST API."""

    def __init__(self):
        self.api_url = "https://zenodo.org/api/records"
        self.headers = {
            "User-Agent": (
                "rivalsearchmcp/1.0 " "(+https://github.com/damionrashford/RivalSearchMCP)"
            ),
            "Accept": "application/json",
        }

    async def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Datasets matching `query`, best match first. Raises SourceError."""
        params = {
            "q": query,
            "size": min(limit, _MAX_PAGE),
            "type": "dataset",
            "sort": "bestmatch",
        }
        async with httpx.AsyncClient(
            headers=self.headers, timeout=30.0, follow_redirects=True
        ) as client:
            r = await client.get(self.api_url, params=params)
            if r.status_code != 200:
                raise SourceError(f"HTTP {r.status_code}")
            hits = r.json()["hits"]["hits"]
            out = [self._format(h) for h in hits[:limit]]
            logger.info("zenodo: %d for %r", len(out), query)
            return out

    def _format(self, hit: dict[str, Any]) -> dict[str, Any]:
        meta = hit.get("metadata") or {}
        creators = meta.get("creators") or []
        owner = creators[0].get("name", "") if creators else ""
        doi = meta.get("doi") or hit.get("doi") or ""
        url = hit.get("links", {}).get("self_html") or (f"https://doi.org/{doi}" if doi else "")
        keywords = meta.get("keywords") or []
        return {
            "id": hit.get("id"),
            "title": meta.get("title", ""),
            "description": (meta.get("description") or "").strip()[:_MAX_DESCRIPTION_CHARS],
            "owner_name": owner,
            "url": url,
            "license": (meta.get("license") or {}).get("id", ""),
            "download_count": (hit.get("stats") or {}).get("downloads", 0),
            "vote_count": (hit.get("stats") or {}).get("unique_views", 0),
            "last_updated": meta.get("publication_date"),
            "doi": doi,
            "tags": keywords,
            "source": "zenodo",
        }
