"""
Content processing utilities for RivalSearchMCP.
"""

from lxml import etree
from markdownify import markdownify

from .scrapling_client import without_scripts

_STRIP_TAGS = ["nav", "footer", "header", "aside", "noscript", "iframe"]


def clean_html_to_markdown(html_content: str) -> str:
    """The HTML as markdown. Scripts and styles are removed with their
    contents. The tags in `_STRIP_TAGS` lose their markup; the text inside them
    stays."""
    try:
        cleaned = without_scripts(html_content)
    except etree.ParserError:  # only comments or a doctype: there is no text to keep
        return ""
    return markdownify(cleaned, strip=_STRIP_TAGS).strip()
