#!/usr/bin/env python3
"""
Unified content extractors for RivalSearchMCP.
"""

from lxml import etree
from scrapling.parser import Selector

from rival_search_mcp.logging.logger import logger


class UnifiedContentExtractor:
    """Extracts readable text from HTML using Scrapling's Selector."""

    def extract(self, content: str) -> str:
        if not content:
            return ""
        try:
            sel = Selector(content=content)
            for css in (
                "main",
                '[role="main"]',
                ".main-content",
                ".content",
                ".post-content",
                ".article-content",
                "#content",
                "#main",
                ".entry-content",
                ".post-body",
                ".article-body",
                "body",
            ):
                matches = sel.css(css)
                el = matches[0] if matches else None
                if el:
                    text = el.get_all_text(
                        separator=" ",
                        strip=True,
                        ignore_tags=("script", "style", "nav", "footer", "header", "aside"),
                    )
                    if len(text) > 100:
                        return text
            logger.warning("UnifiedContentExtractor: no content area found")
            return ""
        except (ValueError, RecursionError, etree.LxmlError) as e:
            # Markup the parser cannot read, such as an XML declaration or very deep nesting.
            logger.error("Content extraction failed: %s", e)
            return ""
