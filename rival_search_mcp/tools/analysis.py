"""
Analysis tools for FastMCP server.
Handles content analysis and end-to-end research workflows.

The work is in `tools/content_operations/` and `tools/research_topic/`; this
module declares the two tools, checks their inputs and dispatches.
"""

from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from pydantic import Field

from rival_search_mcp.core.fetch.public_fetch import BlockedDestination
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.content_operations import (
    AnalysisType,
    BibFormat,
    ExtractionMethod,
    LinkType,
    analyze_content,
    compare_sources,
    extract_links,
    format_bibliography,
    retrieve_page,
    score_sources,
    stream_page,
    validate_urls,
)
from rival_search_mcp.tools.limits import TOOL_TIMEOUT_SECONDS
from rival_search_mcp.tools.research_topic import run_entity_mode, run_topic_mode

ContentOperation = Literal[
    "retrieve",
    "stream",
    "analyze",
    "extract",
    "score",
    "find_conflicts",
    "validate",
    "bibliography",
]
ResearchMode = Literal["topic", "entity"]

# ── content_operations parameters ────────────────────────────────────────────

OperationParam = Annotated[
    ContentOperation,
    Field(
        description=(
            "What to do:\n"
            "  retrieve       - fetch `url` and return its text/html/markdown\n"
            "  stream         - stream-fetch `url`\n"
            "  analyze        - analyze `content` for key points / sentiment\n"
            "  extract        - extract links from `url`\n"
            "  score          - rate `urls` on quality signals\n"
            "  find_conflicts - compare `urls` for numeric / date / polarity disagreements\n"
            "  validate       - bulk check `urls` (≤100) for liveness, redirects, paywalls, last-modified\n"
            "  bibliography   - format `sources` as citations; use `bib_format` for style (apa7/bibtex/chicago/json)"
        ),
    ),
]
UrlParam = Annotated[
    str | None,
    Field(description="Single URL for retrieve / stream / extract.", default=None),
]
UrlsParam = Annotated[
    list[str] | None,
    Field(
        description=(
            "List of URLs for score (≤50), find_conflicts (2-10), or validate (≤100). "
            "Ignored for single-URL operations."
        ),
        default=None,
    ),
]
ContentParam = Annotated[
    str | None,
    Field(description="Content body for `analyze` operation.", default=None),
]
ClaimParam = Annotated[
    str | None,
    Field(
        description=(
            "find_conflicts only: a specific claim to check for "
            "support vs contradiction across `urls` (e.g. 'the "
            "vaccine is safe')."
        ),
        default=None,
        max_length=300,
    ),
]
MetadataParam = Annotated[
    list[dict[str, Any]] | None,
    Field(
        description=(
            "score only: per-URL metadata aligned with `urls` "
            "(title, published, citationCount, etc.) to sharpen "
            "the freshness and corroboration signals."
        ),
        default=None,
    ),
]
ExtractionMethodParam = Annotated[
    ExtractionMethod,
    Field(description="retrieve only: output format.", default="auto"),
]
AnalysisTypeParam = Annotated[
    AnalysisType,
    Field(description="analyze only: analysis focus.", default="general"),
]
MaxLinksParam = Annotated[
    int,
    Field(description="extract only: max links returned.", default=100, ge=1, le=500),
]
LinkTypeParam = Annotated[
    LinkType,
    Field(description="extract only: which link category.", default="all"),
]
KeyPointsParam = Annotated[
    bool,
    Field(description="analyze only: extract key points.", default=True),
]
SummarizeParam = Annotated[
    bool,
    Field(description="analyze only: produce a summary.", default=True),
]
BibFormatParam = Annotated[
    BibFormat,
    Field(description="bibliography only: output style.", default="apa7"),
]
CitationSourcesParam = Annotated[
    list[dict[str, Any]] | None,
    Field(
        description=(
            "bibliography only: list of source objects to format. "
            "Each object may contain: url, title, authors (list), year, "
            "journal, volume, issue, pages, doi, publisher, accessed_date. "
            "Any subset is accepted; missing fields are omitted from the citation."
        ),
        default=None,
    ),
]

# ── research_topic parameters ────────────────────────────────────────────────

TopicParam = Annotated[
    str,
    Field(
        description=(
            "Subject of the research. A topic or question in "
            "`topic` mode (e.g. 'transformer attention'); an "
            "entity name in `entity` mode (e.g. 'OpenAI', "
            "'FastMCP', 'Linus Torvalds')."
        ),
        min_length=2,
        max_length=300,
    ),
]
ModeParam = Annotated[
    ResearchMode,
    Field(
        description=(
            "topic  - search + fetch + extract findings from top sources.\n"
            "entity - profile a named entity by fanning out across "
            "web, news, GitHub, social, and academic sources in "
            "parallel. Returns a unified multi-section report."
        ),
        default="topic",
    ),
]
# The URLs are read at once, and each may be a page of several megabytes.
MAX_TOPIC_SOURCES = 20
ResearchSourcesParam = Annotated[
    list[str] | None,
    Field(
        description=(
            "topic mode only: override the search step with these "
            f"specific URLs, at most {MAX_TOPIC_SOURCES}. Ignored in entity mode."
        ),
        default=None,
        max_length=MAX_TOPIC_SOURCES,
    ),
]
MaxSourcesParam = Annotated[
    int,
    Field(description="Upper bound on sources per section.", ge=1, le=20, default=5),
]
IncludeAnalysisParam = Annotated[
    bool,
    Field(
        description="topic mode only: run key-findings extraction on retrieved content.",
        default=True,
    ),
]


def _required(value: str | None, message: str) -> str:
    if not value:
        raise ToolError(message)
    return value


# operation -> (fewest urls, message below that, most urls, message above that)
_URL_LIMITS = {
    "score": (
        1,
        "urls list required for score operation",
        50,
        "score operation accepts at most 50 urls",
    ),
    "find_conflicts": (
        2,
        "find_conflicts requires a list of at least 2 urls",
        10,
        "find_conflicts accepts at most 10 urls per call",
    ),
    "validate": (
        1,
        "urls required for validate operation",
        100,
        "validate accepts at most 100 URLs per call",
    ),
}


def _required_urls(operation: str, urls: list[str] | None) -> list[str]:
    at_least, missing, at_most, too_many = _URL_LIMITS[operation]
    if not urls or len(urls) < at_least:
        raise ToolError(missing)
    if len(urls) > at_most:
        raise ToolError(too_many)
    return urls


async def content_operations(
    operation: OperationParam,
    url: UrlParam = None,
    urls: UrlsParam = None,
    content: ContentParam = None,
    claim: ClaimParam = None,
    metadata: MetadataParam = None,
    extraction_method: ExtractionMethodParam = "auto",
    analysis_type: AnalysisTypeParam = "general",
    max_links: MaxLinksParam = 100,
    link_type: LinkTypeParam = "all",
    extract_key_points: KeyPointsParam = True,
    summarize: SummarizeParam = True,
    bib_format: BibFormatParam = "apa7",
    sources: CitationSourcesParam = None,
) -> ToolResult | str:
    """
    One tool for every URL/content-level operation. Pick `operation`,
    provide whichever of `url`, `urls`, `content` that operation
    needs, and leave the rest defaulted. Parameter annotations above
    (visible in the MCP schema) state which operation each parameter
    applies to.

    Quick map of operation -> required inputs:

      retrieve       url
      stream         url
      analyze        content
      extract        url
      score          urls              (optionally metadata)
      find_conflicts urls              (optionally claim)
      validate       urls              (≤100 URLs; checks liveness, redirects, paywalls, last-modified)
    """
    logger.info(f"Performing {operation} operation")
    try:
        if operation == "retrieve":
            target = _required(url, "URL required for retrieve operation")
            return await retrieve_page(target, extraction_method)
        if operation == "stream":
            return await stream_page(_required(url, "URL required for stream operation"))
        if operation == "analyze":
            return await analyze_content(
                _required(content, "Content required for analyze operation"),
                analysis_type,
                extract_key_points=extract_key_points,
                summarize=summarize,
            )
        if operation == "extract":
            target = _required(url, "URL required for extract operation")
            return await extract_links(target, link_type=link_type, max_links=max_links)
        if operation == "score":
            return await score_sources(_required_urls(operation, urls), metadata)
        if operation == "find_conflicts":
            return await compare_sources(_required_urls(operation, urls), claim)
        if operation == "validate":
            return await validate_urls(_required_urls(operation, urls))
        # The schema allows no other value: what is left is bibliography.
        if not sources:
            raise ToolError(
                "bibliography requires `sources` — pass a list of source objects "
                "(url, title, authors, year, journal, doi, etc.)"
            )
        return await format_bibliography(sources, bib_format)
    except BlockedDestination as e:
        raise ToolError(f"content_operations does not fetch this URL: {e}") from e


async def research_topic(
    topic: TopicParam,
    mode: ModeParam = "topic",
    sources: ResearchSourcesParam = None,
    max_sources: MaxSourcesParam = 5,
    include_analysis: IncludeAnalysisParam = True,
) -> str:
    """
    End-to-end deterministic research workflow. One tool, two modes:

      topic  - open-ended search + fetch + extract
      entity - unified cross-source profile of a named entity

    Both modes auto-attach per-result quality scores and an aggregate
    confidence signal so callers can calibrate trust. A source that does not
    answer in time is listed as not read, and the rest are returned.
    """
    if mode == "entity":
        return await run_entity_mode(topic, max_sources=max_sources)
    return await run_topic_mode(
        topic,
        sources=sources,
        max_sources=max_sources,
        include_analysis=include_analysis,
    )


def register_analysis_tools(mcp: FastMCP):
    """Register consolidated content operations tool."""
    mcp.tool(
        annotations={
            "title": "Content Operations",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )(content_operations)
    mcp.tool(
        annotations={
            "title": "Research Topic",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )(research_topic)
