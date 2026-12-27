"""
Academic search orchestrator.
Coordinates searching across multiple academic paper providers.
"""

import re
from typing import Any

from rival_search_mcp.logging.logger import logger
from rival_search_mcp.utils.query import query_keywords

from ..sources import SourceError, describe_failures, interleave_by_title, search_sources
from .providers.arxiv import ArXivProvider
from .providers.crossref import CrossRefProvider
from .providers.europepmc import EuropePMCProvider
from .providers.openalex import OpenAlexProvider
from .providers.pubmed import PubMedProvider

_WORD = re.compile(r"[^\W_]+")
# The relevance filter is skipped rather than leave fewer papers than this (or
# than half of them, whichever is smaller).
_MIN_KEPT_PAPERS = 3


class AcademicSearchOrchestrator:
    """Orchestrates academic paper searches across 5 providers:
    OpenAlex, CrossRef, arXiv, PubMed, Europe PMC. (Semantic Scholar
    was removed -- its anonymous API is 429-rate-limited into
    uselessness and OpenAlex covers the same ~240M-work surface.)
    """

    def __init__(self):
        self.providers = {
            "openalex": OpenAlexProvider(),
            "crossref": CrossRefProvider(),
            "arxiv": ArXivProvider(),
            "pubmed": PubMedProvider(),
            "europepmc": EuropePMCProvider(),
        }

    async def search(
        self, query: str, sources: list[str], limit: int = 20
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """
        Search for academic papers across multiple sources.

        Args:
            query: Search query
            sources: Provider names to search
            limit: Maximum results, per source and in total

        Returns:
            The papers, deduplicated by title and interleaved across sources,
            and a {source, reason} entry for each source that failed.
        """
        answered, failed = await search_sources(self.providers, sources, query, limit)
        papers = _keep_relevant(query, interleave_by_title(answered))
        logger.info(
            "Academic search completed: %d unique papers from %d sources",
            len(papers),
            len(answered),
        )
        return papers[:limit], failed

    async def search_academic_papers(
        self, query: str, sources: list[str] | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        """`search` for callers that only want the papers.

        Raises SourceError when every source failed.
        """
        sources = sources or list(self.providers)
        papers, failed = await self.search(query, sources, limit)
        if len(failed) == len(sources):
            raise SourceError(describe_failures(failed))
        return papers


def _keep_relevant(query: str, papers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop papers that share too few words with the query, unless that would
    leave too little."""
    # A hyphenated or dotted keyword counts when all of its parts are present.
    keywords = [
        parts for kw in query_keywords(query, min_length=4) if (parts := set(_WORD.findall(kw)))
    ]
    if not keywords or not papers:
        return papers

    threshold = max(1, min(2, len(keywords) // 4))

    def hits(paper: dict[str, Any]) -> int:
        text = " ".join(
            [
                paper.get("title") or "",
                paper.get("abstract") or "",
                *(paper.get("keywords") or []),
            ]
        ).lower()
        words = set(_WORD.findall(text))
        return sum(1 for parts in keywords if parts <= words)

    relevant = [p for p in papers if hits(p) >= threshold]
    # Never over-filter a sparse result set.
    if relevant and len(relevant) >= min(_MIN_KEPT_PAPERS, len(papers) // 2):
        logger.info(
            "Academic relevance filter: %d → %d papers (threshold=%d)",
            len(papers),
            len(relevant),
            threshold,
        )
        return relevant
    return papers
