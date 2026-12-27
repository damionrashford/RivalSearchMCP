"""
Utility functions for RivalSearchMCP.
"""

import re

from .agents import get_enhanced_ua_list, get_random_user_agent
from .content import clean_html_to_markdown


def clean_text(text: str) -> str:
    """Collapse runs of whitespace to one space and strip the ends."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


__all__ = [
    "clean_html_to_markdown",
    "clean_text",
    "get_enhanced_ua_list",
    "get_random_user_agent",
]
