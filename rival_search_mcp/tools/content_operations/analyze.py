"""The `analyze` operation: rule-based key points, summary and insights."""

import re
from typing import Any, Literal

from fastmcp.tools import ToolResult

from .report import report_result

AnalysisType = Literal["general", "sentiment", "technical", "business"]

_IMPORTANT_WORDS = (
    "important",
    "key",
    "critical",
    "essential",
    "significant",
    "major",
    "primary",
)
_POSITIVE_WORDS = (
    "good",
    "great",
    "excellent",
    "amazing",
    "wonderful",
    "positive",
    "happy",
    "success",
)
_NEGATIVE_WORDS = (
    "bad",
    "terrible",
    "awful",
    "negative",
    "sad",
    "failure",
    "problem",
    "issue",
)
_TECHNICAL_PATTERNS = (
    r"\b[A-Z]{2,}\b",
    r"\b\w+\.\w+\b",
    r"\b\d+\.\d+\b",
    r"\b[A-Z][a-z]+(?:[A-Z][a-z]+)*\b",
)


async def analyze_content(
    content: str,
    analysis_type: AnalysisType,
    *,
    extract_key_points: bool,
    summarize: bool,
) -> ToolResult:
    """Key points and a summary of `content`, plus what `analysis_type` asks
    for, which is returned in the structured content under `insights`."""
    analysis: dict[str, Any] = {
        "content_length": len(content),
        "word_count": len(content.split()),
        "analysis_type": analysis_type,
        "key_points": _key_points(content) if extract_key_points else [],
        "summary": _summary(content) if summarize else "",
        "insights": _insights(content, analysis_type),
    }
    topic = f"Content Analysis: {content[:50]}{'...' if len(content) > 50 else ''}"
    return report_result(
        analysis,
        shown={
            "topic": topic,
            "summary": analysis["summary"],
            "key_findings": analysis["key_points"],
            "status": "success",
        },
    )


def _sentences(content: str, longer_than: int) -> list[str]:
    parts = (s.strip() for s in re.split(r"[.!?]+", content))
    return [s for s in parts if len(s) > longer_than]


def _key_points(content: str) -> list[str]:
    """The five sentences that score highest on length and emphasis words."""

    def weight(sentence: str) -> float:
        lower = sentence.lower()
        return len(sentence) * 0.3 + 10 * sum(1 for word in _IMPORTANT_WORDS if word in lower)

    return sorted(_sentences(content, 30), key=weight, reverse=True)[:5]


def _summary(content: str) -> str:
    """First, middle and last sentence, or the content itself when short."""
    sentences = _sentences(content, 20)
    if len(sentences) <= 3:
        return content
    return ". ".join([sentences[0], sentences[len(sentences) // 2], sentences[-1]])


def _insights(content: str, analysis_type: AnalysisType) -> dict[str, Any]:
    if analysis_type == "sentiment":
        lower = content.lower()
        positive = sum(lower.count(word) for word in _POSITIVE_WORDS)
        negative = sum(lower.count(word) for word in _NEGATIVE_WORDS)
        if positive > negative:
            return {"sentiment": "positive"}
        return {"sentiment": "negative" if negative > positive else "neutral"}

    if analysis_type == "technical":
        terms = {m for pattern in _TECHNICAL_PATTERNS for m in re.findall(pattern, content)}
        # Sorted, so the same content gives the same ten terms in every process.
        return {"technical_terms": sorted(terms)[:10]}

    if analysis_type == "business":
        return {
            "business_metrics": {
                "monetary_values": re.findall(r"\$[\d,]+(?:\.\d{2})?", content)[:5],
                "percentages": re.findall(r"\d+(?:\.\d+)?%", content)[:5],
                "dates": re.findall(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b", content)[:5],
            }
        }

    return {}
