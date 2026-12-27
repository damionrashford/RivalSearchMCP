"""
OpenAlex academic search provider.

OpenAlex (api.openalex.org) is a free, open-access catalog of ~240M
scholarly works, authors, institutions, and concepts. It is the
spiritual successor to Microsoft Academic Graph after MAG was
retired in 2021. No authentication required; including a `mailto`
parameter routes the request to the higher-throughput "polite pool".

Each work returned includes title, authors, year, venue (host
venue), citation count, abstract (reconstructed from inverted
index), DOI, and open-access PDF URL when available.
"""

from typing import Any

import httpx

from rival_search_mcp.logging.logger import logger

from ...sources import SourceError

_API_BASE = "https://api.openalex.org"
_POLITE_MAILTO = "research@rivalsearchmcp.com"
_MAX_PAGE = 200


def _abstract_from_inverted_index(idx: dict[str, list[int]]) -> str:
    """Reconstruct the abstract from OpenAlex's inverted-index storage.

    OpenAlex returns abstracts as {word: [position, position, ...]}
    for size reasons. Invert that back to plain text.
    """
    if not idx:
        return ""
    positions: list[str] = []
    for word, indices in idx.items():
        for i in indices:
            while len(positions) <= i:
                positions.append("")
            positions[i] = word
    return " ".join(w for w in positions if w)


class OpenAlexProvider:
    """Search OpenAlex via the public REST API."""

    def __init__(self):
        self.headers = {
            "User-Agent": (
                "rivalsearchmcp/1.0 " "(+https://github.com/damionrashford/RivalSearchMCP)"
            ),
            "Accept": "application/json",
        }

    async def search(self, query: str, limit: int = 20, **kwargs: Any) -> list[dict[str, Any]]:
        """Works matching `query`. Raises SourceError."""
        params = {
            "search": query,
            "per-page": min(limit, _MAX_PAGE),
            "mailto": _POLITE_MAILTO,
        }
        async with httpx.AsyncClient(
            headers=self.headers, timeout=30.0, follow_redirects=True
        ) as client:
            r = await client.get(f"{_API_BASE}/works", params=params)
            if r.status_code != 200:
                raise SourceError(f"HTTP {r.status_code}")
            results = r.json()["results"]
            papers = [self._format(w) for w in results[:limit]]
            logger.info("openalex: %d for %r", len(papers), query)
            return papers

    def _format(self, work: dict[str, Any]) -> dict[str, Any]:
        authors = []
        for a in work.get("authorships", []):
            name = (a.get("author") or {}).get("display_name")
            if name:
                authors.append({"name": name})

        host_venue = work.get("host_venue") or {}
        oa = work.get("open_access") or {}
        pdf_url = oa.get("oa_url") or ""

        return {
            "title": work.get("title") or "",
            "authors": authors,
            "abstract": _abstract_from_inverted_index(work.get("abstract_inverted_index") or {}),
            "url": work.get("doi") or work.get("id") or "",
            "pdf_url": pdf_url,
            "year": work.get("publication_year"),
            "venue": host_venue.get("display_name", ""),
            "citationCount": work.get("cited_by_count", 0),
            "doi": (work.get("doi") or "").replace("https://doi.org/", ""),
            "paperId": (work.get("id") or "").rsplit("/", 1)[-1],
            "source": "openalex",
        }
