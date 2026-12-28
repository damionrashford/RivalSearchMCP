"""The result shape shared by the operations that build a payload."""

from typing import Any

from fastmcp.tools import ToolResult

from rival_search_mcp.utils.markdown_formatter import format_research_analysis_markdown


def report_result(payload: dict[str, Any], *, shown: dict[str, Any] | None = None) -> ToolResult:
    """Markdown for the reader and `payload` as structured content.

    `shown` replaces `payload` in the markdown when the two differ.
    """
    return ToolResult(
        content=format_research_analysis_markdown(shown or payload, "Content Operations"),
        structured_content=payload,
    )
