"""
Search and news links that point at the engine instead of the page.

Left wrapped, the same page from two engines is not recognised as a duplicate,
and quality scoring judges the engine's domain rather than the publisher's.
"""

from urllib.parse import parse_qs, urlsplit


def unwrap_redirect(url: str) -> str:
    """The page behind a DuckDuckGo or Bing News redirect link.

    A protocol-relative link gets `https:`. Any other link, and a redirect
    whose target cannot be read from the link itself, is returned as it is.
    """
    if url.startswith("//"):
        url = "https:" + url
    try:
        target = _redirect_target(url)
    except ValueError:  # malformed link: there is nothing to unwrap
        return url
    return target if target.startswith(("http://", "https://")) else url


def _redirect_target(url: str) -> str:
    """The destination written into a redirect link, or "" if it is not one."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    # parse_qs has already percent-decoded the values: decoding them again
    # would corrupt a target that itself contains escapes.
    query = parse_qs(parts.query)

    if _is_host(host, "duckduckgo.com"):
        return query.get("uddg", [""])[0]

    if _is_host(host, "bing.com") and parts.path == "/news/apiclick.aspx":
        return query.get("url", [""])[0]

    return ""


def _is_host(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)
