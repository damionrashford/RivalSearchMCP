"""
arXiv academic search provider via the public arXiv Atom XML API.

No authentication required. Rate-limited by the arXiv team to "a few
requests per second" per IP. Covers ~2.4M preprints across CS, math,
physics, quant-bio, quant-fin, stats, and EESS.
"""

import xml.etree.ElementTree as ET
from typing import Any

import httpx

from rival_search_mcp.logging.logger import logger

from ...sources import SourceError

_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
_ARXIV_API = "https://export.arxiv.org/api/query"
_MAX_PAGE = 200


class ArXivProvider:
    """Search arXiv preprints via the public Atom API."""

    def __init__(self):
        self.headers = {
            "User-Agent": (
                "rivalsearchmcp/1.0 " "(+https://github.com/damionrashford/RivalSearchMCP)"
            ),
        }

    async def search(
        self,
        query: str,
        limit: int = 20,
        sort_by: str = "relevance",
        sort_order: str = "descending",
    ) -> list[dict[str, Any]]:
        """Preprints matching `query`. Raises SourceError."""
        params = {
            "search_query": query,
            "start": 0,
            "max_results": min(limit, _MAX_PAGE),
            "sortBy": sort_by,
            "sortOrder": sort_order,
        }
        async with httpx.AsyncClient(
            headers=self.headers, timeout=30.0, follow_redirects=True
        ) as client:
            r = await client.get(_ARXIV_API, params=params)
            if r.status_code != 200:
                raise SourceError(f"HTTP {r.status_code}")
            papers = self._parse(r.text, limit)
            logger.info("arxiv: %d papers for %r", len(papers), query)
            return papers

    def _parse(self, xml_content: str, limit: int) -> list[dict[str, Any]]:
        root = ET.fromstring(xml_content)

        papers: list[dict[str, Any]] = []
        for entry in root.findall("atom:entry", _ATOM_NS)[:limit]:
            url = _text(entry.find("atom:id", _ATOM_NS))
            published = _text(entry.find("atom:published", _ATOM_NS))
            authors = [
                {"name": _text(a.find("atom:name", _ATOM_NS))}
                for a in entry.findall("atom:author", _ATOM_NS)
            ]
            papers.append(
                {
                    "title": _text(entry.find("atom:title", _ATOM_NS)),
                    "authors": [a for a in authors if a["name"]],
                    "abstract": _text(entry.find("atom:summary", _ATOM_NS)),
                    "url": url,
                    "year": published[:4] if published else None,
                    "source": "arxiv",
                    "paperId": url.rsplit("/", 1)[-1] if url else None,
                }
            )
        return papers


def _text(elem) -> str:
    """Safely extract stripped text from an ElementTree element."""
    if elem is None or elem.text is None:
        return ""
    return elem.text.strip()
