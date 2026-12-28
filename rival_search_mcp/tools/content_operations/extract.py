"""The `extract` operation: the links on one page."""

from typing import Any, Literal
from urllib.parse import urljoin, urlparse

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from lxml import etree
from scrapling.parser import Selector

from rival_search_mcp.core.fetch import base_fetch_url

from .report import report_result

LinkType = Literal["all", "internal", "external", "images", "documents"]

_DOCUMENT_EXTENSIONS = (
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".zip",
)

Links = dict[str, list[dict[str, str]]]


async def extract_links(url: str, *, link_type: LinkType, max_links: int) -> ToolResult:
    """Link counts for the page at `url` and the first links of `link_type`."""
    html = await base_fetch_url(url)
    if not html:
        raise ToolError(
            f"Could not fetch {url} to extract its links (the request failed, the status was "
            "not successful or the page was too large). Check the URL or try again later."
        )
    try:
        links = _collect_links(str(html), url)
    except (ValueError, RecursionError, etree.LxmlError) as e:
        raise ToolError(
            f"Fetched {url} but could not parse it for links ({type(e).__name__}). "
            "Use operation='retrieve' with extraction_method='html' to read the raw page."
        ) from e
    return report_result(_link_report(url, links, link_type, max_links))


def _absolute(base: str, reference: str) -> str | None:
    try:
        return urljoin(base, reference)
    except ValueError:
        # A malformed link on the page, such as an unclosed IPv6 bracket.
        return None


def _collect_links(html: str, url: str) -> Links:
    page = Selector(content=html)
    links: Links = {"all": [], "internal": [], "external": [], "images": [], "documents": []}
    base_domain = urlparse(url).netloc

    for anchor in page.css("a[href]"):
        href = str(anchor.attrib.get("href", ""))
        target = None if not href or href.startswith("#") else _absolute(url, href)
        if target is None:
            continue
        kind = "internal" if urlparse(target).netloc == base_domain else "external"
        link = {
            "url": target,
            "text": anchor.get_all_text(strip=True)[:100] or "No text",
            "type": kind,
        }
        links["all"].append(link)
        links[kind].append(link)
        if target.lower().endswith(_DOCUMENT_EXTENSIONS):
            links["documents"].append(link)

    for image in page.css("img[src]"):
        source = _absolute(url, str(image.attrib.get("src", "")))
        if source is None:
            continue
        alt = str(image.attrib.get("alt", "No alt text"))
        links["images"].append({"url": source, "alt": alt, "type": "image"})

    return links


def _link_report(url: str, links: Links, link_type: LinkType, max_links: int) -> dict[str, Any]:
    selected = links[link_type][:max_links]
    summary = f"Extracted {len(selected)} {link_type} links from {url}"
    if link_type == "all":
        summary += (
            f" ({len(links['internal'])} internal, {len(links['external'])} external, "
            f"{len(links['images'])} images, {len(links['documents'])} documents)"
        )
    return {
        "topic": f"Link Extraction: {url}",
        "summary": summary,
        "key_findings": [
            f"{link.get('text', link.get('alt', 'Link'))}: {link['url']}" for link in selected
        ],
        "link_statistics": {
            "total_links": len(links["all"]),
            "internal_links": len(links["internal"]),
            "external_links": len(links["external"]),
            "image_links": len(links["images"]),
            "document_links": len(links["documents"]),
            "extracted_type": link_type,
            "extracted_count": len(selected),
        },
        "status": "success",
    }
