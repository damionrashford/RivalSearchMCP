"""
Document analysis tools for FastMCP server.
Extracts text and metadata from multiple document types.
"""

import asyncio
import time
from typing import Any

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult

from rival_search_mcp.core.fetch.public_fetch import (
    BlockedDestination,
    FetchFailed,
    ResponseTooLarge,
)
from rival_search_mcp.core.pdf import DocumentAnalyzer
from rival_search_mcp.core.pdf.analyzer import DocumentError
from rival_search_mcp.logging.logger import logger
from rival_search_mcp.tools.limits import TOOL_TIMEOUT_SECONDS, WORK_BUDGET_SECONDS
from rival_search_mcp.utils.markdown_formatter import format_document_markdown

# Characters of extracted text sent as structured content. A response over
# 1 MB is cut to plain text by the server's response limit.
_STRUCTURED_TEXT_LIMIT = 100_000


def _structured(result: dict[str, Any]) -> dict[str, Any]:
    text = result["text"]
    return {
        **result,
        "text": text[:_STRUCTURED_TEXT_LIMIT],
        "text_truncated": len(text) > _STRUCTURED_TEXT_LIMIT,
    }


def register_pdf_tools(mcp: FastMCP):
    """Register document analysis tools."""

    analyzer = DocumentAnalyzer()

    @mcp.tool(
        annotations={
            "title": "Document Analysis",
            "readOnlyHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
        },
        timeout=TOOL_TIMEOUT_SECONDS,
    )
    async def document_analysis(
        url: str, max_pages: int = 10, extract_metadata: bool = True, summary_length: int = 500
    ) -> ToolResult:
        """
        Download a document and extract its text and metadata.

        Supports PDF, Word (.docx), text (.txt, .md) and images (.jpg, .png,
        .gif, .webp, .bmp). Images are read with OCR, and so are PDF pages that
        have no text layer, such as scans, from the pictures on them (JBIG2
        scans cannot be read). Files up to 50MB and images up to 40 million
        pixels. A document that cannot be downloaded and read in 90 seconds is
        an error: lower max_pages.

        Args:
            url: URL of the document to analyze (PDF, Word, Text, etc.)
            max_pages: Maximum pages to extract (for PDFs, default: 10)
            extract_metadata: Whether to extract document metadata
            summary_length: Length of text preview in output (default: 500)
        """
        if max_pages < 1:
            raise ToolError("max_pages must be at least 1")
        logger.info(f"Document analysis for: {url}")
        try:
            # The download and the parsing share one budget.
            result = await asyncio.wait_for(
                analyzer.analyze_document(
                    url=url,
                    max_pages=max_pages,
                    extract_metadata=extract_metadata,
                    deadline=time.monotonic() + WORK_BUDGET_SECONDS,
                ),
                timeout=WORK_BUDGET_SECONDS,
            )
        except TimeoutError as e:
            raise ToolError(
                f"document_analysis could not download and read this document within "
                f"{WORK_BUDGET_SECONDS} seconds. Lower max_pages (for a PDF), or link to a "
                "smaller file."
            ) from e
        except BlockedDestination as e:
            raise ToolError(f"document_analysis does not fetch this URL: {e}") from e
        except ResponseTooLarge as e:
            raise ToolError("Document too large (max 50MB). Link to a smaller file.") from e
        except (FetchFailed, httpx.InvalidURL) as e:
            raise ToolError(
                f"Could not download the document: {e}. Check the URL or try again."
            ) from e
        except DocumentError as e:
            raise ToolError(str(e)) from e

        report = format_document_markdown(result, summary_length)
        if result.get("pages_not_read"):
            report += "\n\n## Not Read\n\n" + "\n".join(
                f"- {line}" for line in result["pages_not_read"]
            )
        return ToolResult(content=report, structured_content=_structured(result))
