"""The `score` operation: rule-based quality signals for a list of URLs."""

from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult

from rival_search_mcp.core.quality import assess_results, summarize_quality

from .report import report_result

# The metadata fields the scorer reads as text.
_TEXT_FIELDS = ("url", "publisher_url", "title", "doi")


async def score_sources(urls: list[str], metadata: list[dict[str, Any]] | None) -> ToolResult:
    """A 0-100 score and tier for each URL, and the confidence of the set.
    `metadata` entries are matched to `urls` by position."""
    entries = list(metadata or [])
    for index, entry in enumerate(entries):
        for field in _TEXT_FIELDS:
            value = (entry or {}).get(field)
            if value is not None and not isinstance(value, str):
                raise ToolError(f"metadata[{index}].{field} must be a string")
    entries += [{}] * (len(urls) - len(entries))

    scored = assess_results([{"url": u, **(m or {})} for u, m in zip(urls, entries)])
    confidence = summarize_quality(scored)

    return report_result(
        {
            "topic": "Source Quality Scores",
            "summary": (
                f"Confidence {confidence['confidence']} · "
                f"mean {confidence['mean_score']}/100 · "
                f"{confidence['independent_domains']} independent domains across "
                f"{confidence['result_count']} sources"
            ),
            "key_findings": [
                f"{r['quality']['score']}/100 ({r['quality']['tier']}) — {r['url']}" for r in scored
            ],
            "quality_details": [{"url": r["url"], **r["quality"]} for r in scored],
            "confidence": confidence,
            "status": "success",
        }
    )
