"""
Scientific research tools for FastMCP server.
Registers scientific_research: academic paper search and dataset discovery.
"""

from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from rival_search_mcp.core.quality import assess_results, summarize_quality
from rival_search_mcp.core.scientific.datasets.orchestrator import DatasetDiscoveryOrchestrator
from rival_search_mcp.core.scientific.search.orchestrator import AcademicSearchOrchestrator
from rival_search_mcp.core.scientific.sources import describe_failures
from rival_search_mcp.tools.limits import TOOL_TIMEOUT_SECONDS
from rival_search_mcp.utils.markdown_formatter import (
    format_academic_search_markdown,
    format_dataset_discovery_markdown,
)

AcademicSource = Literal["openalex", "crossref", "arxiv", "pubmed", "europepmc"]
DatasetSource = Literal["kaggle", "huggingface", "zenodo"]
Source = Literal[AcademicSource, DatasetSource]

_SOURCES_BY_OPERATION = {
    "academic_search": get_args(AcademicSource),
    "dataset_discovery": get_args(DatasetSource),
}
_DEFAULT_SOURCES = {
    "academic_search": ["openalex", "crossref", "arxiv"],
    "dataset_discovery": list(get_args(DatasetSource)),
}


Operation = Annotated[
    Literal["academic_search", "dataset_discovery"],
    Field(description="Operation type: 'academic_search' or 'dataset_discovery'"),
]
Query = Annotated[str, Field(description="Search query", min_length=1, max_length=500)]
MaxResults = Annotated[int, Field(description="Maximum results to return", ge=1, le=50, default=10)]
Sources = Annotated[
    list[Source] | None,
    Field(
        description=(
            "Sources to query. academic_search: openalex, crossref, arxiv, pubmed, "
            "europepmc (default: openalex, crossref, arxiv). dataset_discovery: "
            "kaggle, huggingface, zenodo (default: all three)."
        )
    ),
]


def _sources_for(operation: str, requested: list[str] | None) -> list[str]:
    """The sources to query. Raises ToolError for one the operation lacks."""
    valid = _SOURCES_BY_OPERATION[operation]
    sources = requested or _DEFAULT_SOURCES[operation]
    wrong = [s for s in sources if s not in valid]
    if wrong:
        raise ToolError(
            f"{', '.join(wrong)} cannot be used with {operation}. "
            f"Its sources are: {', '.join(valid)}."
        )
    return sources


def _format_report(
    operation: str,
    query: str,
    sources: list[str],
    items: list[dict[str, Any]],
    failed: list[dict[str, str]],
) -> str:
    """Score the papers or datasets and render them as markdown."""
    items = assess_results(items, skip_bad_urls=True)
    failed_names = {f["source"] for f in failed}
    data: dict[str, Any] = {
        "query": query,
        "failed_sources": failed,
        "metadata": {
            "total_results": len(items),
            "sources_searched": [s for s in sources if s not in failed_names],
            "timestamp": datetime.now().isoformat(),
            "confidence": summarize_quality(items),
        },
    }
    if operation == "academic_search":
        data["results"] = items
        report = format_academic_search_markdown(data)
    else:
        data["datasets"] = items
        report = format_dataset_discovery_markdown(data)
    # Neither formatter renders `failed_sources`.
    if failed:
        notes = "".join(f"\n- **{f['source']}** could not be read: {f['reason']}" for f in failed)
        report += f"\n\n## Source notes\n{notes}"
    return report


def register_scientific_tools(mcp: FastMCP):
    """Register scientific_research."""

    academic_orchestrator = AcademicSearchOrchestrator()
    dataset_orchestrator = DatasetDiscoveryOrchestrator()

    @mcp.tool(
        annotations={
            "title": "Scientific Research",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )
    async def scientific_research(
        operation: Operation,
        query: Query,
        max_results: MaxResults = 10,
        sources: Sources = None,
    ) -> str:
        """
        Scientific research tool for academic papers and datasets.

        Supports two operations:
        - academic_search: Search for academic papers across multiple sources
        - dataset_discovery: Discover datasets from various repositories

        Sources for academic_search (all keyless, queried concurrently):
          - openalex         ~240M works, strong full-text search, OA-aware
          - crossref         ~140M DOI-registered works (journals, books,
                             conference proceedings, preprints)
          - arxiv            physics/math/CS/stats/q-bio/q-fin preprints
          - pubmed           NCBI biomedical index
          - europepmc        biomedical + bioRxiv/medRxiv preprints

        Sources for dataset_discovery:
          - kaggle           Kaggle datasets list endpoint
          - huggingface      HuggingFace Hub datasets
          - zenodo           CERN's open-science repository (CC-licensed)

        Results are interleaved across sources. A source that fails is listed
        with its reason; the call fails when nothing is found.
        """
        sources = _sources_for(operation, sources)

        if operation == "academic_search":
            items, failed = await academic_orchestrator.search(
                query=query, sources=sources, limit=max_results
            )
        else:
            items, failed = await dataset_orchestrator.search_datasets(
                query=query, sources=sources, limit=max_results
            )

        if not items:
            raise ToolError(_nothing_found_message(query, sources, failed))

        return _format_report(operation, query, sources, items, failed)


def _nothing_found_message(query: str, sources: list[str], failed: list[dict[str, str]]) -> str:
    """Why there is nothing to report: every source failed, or none had a match."""
    if len(failed) == len(sources):
        return (
            f"scientific_research failed, no source could answer ({describe_failures(failed)}). "
            "Retry in a few minutes or pick other `sources`."
        )
    message = f"scientific_research found nothing for {query!r}."
    if failed:
        message += f" Sources that could not answer: {describe_failures(failed)}."
    return message + " Try a broader query or other `sources`."
