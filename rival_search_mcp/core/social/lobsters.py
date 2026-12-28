"""
Lobste.rs search.

Lobste.rs exposes JSON feeds for the hot/newest lists (`/hottest.json`,
`/newest.json`) but its `/search.json` endpoint rejects the search
parameters with HTTP 400 (Rails' form-param validator). The real
search is only available via the HTML page at `/search`. We parse
that page for the story list.

When `query` is empty we fall back to `/hottest.json` as a pure JSON
discovery feed.
"""

from typing import Any
from urllib.parse import quote_plus

import httpx
from scrapling.parser import Selector

from rival_search_mcp.core.social.errors import SourceFailed, reports_failure
from rival_search_mcp.logging.logger import logger


def _first(node, selector: str):
    """The first element matching `selector`, or None."""
    matches = node.css(selector)
    return matches[0] if matches else None


def _parse_story(li) -> dict[str, Any]:
    link = _first(li, ".link a.u-url")
    title = link.get_all_text(strip=True) if link else ""
    url = link.attrib.get("href", "") if link else ""
    upvoter = _first(li, ".voters a.upvoter")
    score = 0
    if upvoter:
        try:
            score = int(upvoter.get_all_text(strip=True))
        except ValueError:
            score = 0
    tags = [t.get_all_text(strip=True) for t in li.css(".tags a.tag")]
    byline = _first(li, ".byline")
    byline_text = byline.get_all_text(" ", strip=True) if byline else ""
    comments_link = _first(li, ".comments_label a")
    comments_url = ""
    comments_count = 0
    if comments_link:
        href = comments_link.attrib.get("href", "")
        comments_url = href if href.startswith("http") else f"https://lobste.rs{href}"
        label = comments_link.get_all_text(strip=True)
        for tok in label.split():
            if tok.isdigit():
                comments_count = int(tok)
                break
    return {
        "title": title,
        "url": url,
        "score": score,
        "tags": tags,
        "byline": byline_text,
        "comments_url": comments_url,
        "comments_count": comments_count,
        "source": "lobsters",
    }


class LobstersSearch:
    """Search Lobste.rs stories (HTML scrape) with a hot-feed fallback."""

    def __init__(self):
        self.base_url = "https://lobste.rs"
        self.headers = {
            "User-Agent": (
                "rivalsearchmcp/1.0 (+https://github.com/damionrashford/RivalSearchMCP)"
            ),
        }

    @reports_failure
    async def search(
        self, query: str, limit: int = 10, what: str = "stories"
    ) -> list[dict[str, Any]]:
        """
        Search Lobste.rs stories.

        Args:
            query: Search query (empty returns hottest stories)
            limit: Max results
            what: "stories" or "comments" (stories only by default)
        """
        async with httpx.AsyncClient(
            headers=self.headers, timeout=30.0, follow_redirects=True
        ) as client:
            if query:
                url = (
                    f"{self.base_url}/search?q={quote_plus(query)}"
                    f"&what={quote_plus(what)}&order=relevance"
                )
                r = await client.get(url)
                if r.status_code != 200:
                    raise SourceFailed(f"HTTP {r.status_code}")
                sel = Selector(content=r.text)
                # The story list is on the page even when a search finds nothing.
                if not sel.css("ol.stories"):
                    raise SourceFailed("unreadable response")
                stories = sel.css("ol.stories li.story")[:limit]
                results = [_parse_story(s) for s in stories]
                logger.info("Found %d Lobste.rs stories for %r", len(results), query)
                return results

            # Empty query → hottest feed (JSON)
            r = await client.get(f"{self.base_url}/hottest.json")
            if r.status_code != 200:
                raise SourceFailed(f"HTTP {r.status_code}")
            data = r.json()
            results = []
            for story in data[:limit]:
                submitter = story.get("submitter_user") or {}
                if isinstance(submitter, dict):
                    author = submitter.get("username", "")
                else:
                    author = str(submitter)
                results.append(
                    {
                        "title": story.get("title", ""),
                        "url": story.get("url") or story.get("short_id_url", ""),
                        "score": story.get("score", 0),
                        "tags": story.get("tags", []),
                        "byline": author,
                        "comments_url": story.get("comments_url", ""),
                        "comments_count": story.get("comment_count", 0),
                        "source": "lobsters",
                    }
                )
            logger.info("Found %d Lobste.rs hot stories", len(results))
            return results
