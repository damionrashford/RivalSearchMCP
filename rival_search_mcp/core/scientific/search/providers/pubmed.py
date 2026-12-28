"""
PubMed academic search provider via NCBI E-utilities.

No API key required (NCBI allows 3 req/sec unauthenticated, 10 req/sec
with key). Two-step protocol:
  1. esearch.fcgi returns a list of PMIDs matching the query.
  2. efetch.fcgi returns full article XML for those PMIDs.

NCBI asks that callers identify themselves via UA + tool/email params
("Each request should include an email and a tool name so we can
contact you if there is a problem"). We set both.
"""

import xml.etree.ElementTree as ET
from typing import Any

import httpx

from rival_search_mcp.logging.logger import logger

from ...sources import SourceError

_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
# How many ids are asked for, and how many of them have their records fetched.
_MAX_IDS = 100
_MAX_RECORDS = 20


class PubMedProvider:
    """Search PubMed via NCBI E-utilities."""

    def __init__(self):
        self.headers = {
            "User-Agent": (
                "rivalsearchmcp/1.0 " "(+https://github.com/damionrashford/RivalSearchMCP)"
            ),
        }
        # NCBI recommends `tool` + `email` on every request.
        self.base_params = {
            "tool": "rivalsearchmcp",
            "email": "research@rivalsearchmcp.com",
        }

    async def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Articles matching `query`, at most 20 of them. Raises SourceError."""
        async with httpx.AsyncClient(
            headers=self.headers, timeout=30.0, follow_redirects=True
        ) as client:
            search_r = await client.get(
                f"{_EUTILS}/esearch.fcgi",
                params={
                    **self.base_params,
                    "db": "pubmed",
                    "term": query,
                    "retmax": min(limit, _MAX_IDS),
                    "retmode": "json",
                    "sort": "relevance",
                },
            )
            if search_r.status_code != 200:
                raise SourceError(f"HTTP {search_r.status_code}")
            ids = search_r.json()["esearchresult"]["idlist"]
            if not ids:
                logger.info("pubmed: 0 for %r", query)
                return []

            fetch_r = await client.get(
                f"{_EUTILS}/efetch.fcgi",
                params={
                    **self.base_params,
                    "db": "pubmed",
                    "id": ",".join(ids[: min(limit, _MAX_RECORDS)]),
                    "retmode": "xml",
                },
            )
            if fetch_r.status_code != 200:
                raise SourceError(f"HTTP {fetch_r.status_code}")
            papers = self._parse(fetch_r.text)
            logger.info("pubmed: %d for %r", len(papers), query)
            return papers

    def _parse(self, xml_content: str) -> list[dict[str, Any]]:
        root = ET.fromstring(xml_content)

        papers: list[dict[str, Any]] = []
        for article in root.findall(".//PubmedArticle"):
            title_el = article.find(".//ArticleTitle")
            title = (title_el.text or "").strip() if title_el is not None else ""
            if not title:
                continue

            abstract_parts = [
                (el.text or "").strip() for el in article.findall(".//AbstractText") if el.text
            ]

            authors: list[dict[str, str]] = []
            for a in article.findall(".//Author"):
                last = a.findtext("LastName") or ""
                fore = a.findtext("ForeName") or ""
                name = f"{fore} {last}".strip()
                if name:
                    authors.append({"name": name})

            pmid = (article.findtext(".//PMID") or "").strip()
            year_text = article.findtext(".//PubDate/Year")
            venue = article.findtext(".//Journal/Title") or ""

            papers.append(
                {
                    "title": title,
                    "authors": authors,
                    "abstract": " ".join(abstract_parts),
                    "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
                    "year": int(year_text) if year_text and year_text.isdecimal() else None,
                    "venue": venue.strip(),
                    "paperId": pmid,
                    "source": "pubmed",
                }
            )
        return papers
