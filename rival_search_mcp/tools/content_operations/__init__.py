"""The operations behind the `content_operations` tool, one function each.

Each returns what the tool sends back and raises ToolError when it cannot do
what was asked.
"""

from .analyze import AnalysisType, analyze_content
from .bibliography import BibFormat, format_bibliography
from .conflicts import compare_sources
from .extract import LinkType, extract_links
from .retrieve import ExtractionMethod, retrieve_page, stream_page
from .score import score_sources
from .validate import validate_urls

__all__ = [
    "AnalysisType",
    "BibFormat",
    "ExtractionMethod",
    "LinkType",
    "analyze_content",
    "compare_sources",
    "extract_links",
    "format_bibliography",
    "retrieve_page",
    "score_sources",
    "stream_page",
    "validate_urls",
]
