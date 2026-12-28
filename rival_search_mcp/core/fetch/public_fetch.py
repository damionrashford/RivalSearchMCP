"""
Outbound fetching that only reaches public internet addresses.

Every URL that comes from a tool argument, a search result or a fetched page
goes through this module. Tool arguments are filled in by a model, and a model
can be steered by text it reads, so those URLs are treated as hostile input.

Each hop of a request is handled the same way:

  1. Only http and https are accepted.
  2. The host is resolved once, and every address it resolves to must be a
     public unicast address (not private, loopback, link-local, carrier NAT
     or reserved).
  3. The connection goes to that checked address, not to the host name, so a
     DNS answer that changes between the check and the connection cannot
     move the request somewhere else.
  4. The HTTP client never follows a redirect on its own. Each Location is
     put through steps 1 to 3 again.
  5. The body is read up to a byte limit.

Public API:

    resolve_public_target(url)            -> PublicTarget, or raises
    fetch_public(url, ...)                -> FetchedResponse (plain client)
    fetch_public_as_browser(url, ...)     -> FetchedResponse (browser TLS fingerprint)
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

# FastMCP ships the address check it uses for its own outbound auth fetches.
# It covers the cases a hand-written check tends to miss (carrier NAT, IPv4
# addresses wrapped in IPv6).
from fastmcp.server.auth.ssrf import format_ip_for_url, is_ip_allowed

PAGE_MAX_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 8
DEFAULT_TIMEOUT = 30.0

_DEFAULT_PORTS = {"http": 80, "https": 443}
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
# libcurl's CURLE_FILESIZE_EXCEEDED.
_CURL_FILESIZE_EXCEEDED = 63


class BlockedDestination(Exception):
    """The URL is not one this server fetches: a scheme other than http or
    https, or a host that is not on the public internet."""


class FetchFailed(Exception):
    """The request could not be completed."""


class ResponseTooLarge(FetchFailed):
    """The body is larger than the caller's byte limit."""


@dataclass(frozen=True)
class PublicTarget:
    """A URL whose host has been resolved and found to be public."""

    url: str
    scheme: str
    hostname: str
    port: int
    addresses: tuple[str, ...]


@dataclass(frozen=True)
class FetchedResponse:
    """The last response of a fetch, after any redirects."""

    url: str
    status_code: int
    headers: Mapping[str, str]
    content: bytes
    redirected: bool = False

    @property
    def text(self) -> str:
        charset = "utf-8"
        for part in self.headers.get("content-type", "").split(";")[1:]:
            name, _, value = part.strip().partition("=")
            if name.lower() == "charset" and value:
                charset = value.strip("\"' ")
        try:
            return self.content.decode(charset, "replace")
        except LookupError:
            return self.content.decode("utf-8", "replace")

    def json(self) -> Any:
        return json.loads(self.text)


async def _resolve_addresses(hostname: str, port: int) -> tuple[str, ...]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise FetchFailed(f"could not resolve host {hostname!r}") from e
    return tuple(dict.fromkeys(str(info[4][0]) for info in infos))


def _is_ip_literal(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return True


async def resolve_public_target(url: str) -> PublicTarget:
    """Check that `url` is http(s) and that its host is on the public internet.

    Raises BlockedDestination if it is not, and FetchFailed if the host does
    not resolve.
    """
    url = url.strip()
    # A backslash or a control character is read differently by different URL
    # parsers. Refusing them keeps this check and the HTTP client in agreement
    # about which host the URL names.
    if any(ch.isspace() or ord(ch) < 0x20 or ch == "\\" for ch in url):
        raise BlockedDestination("URL contains whitespace, control characters or a backslash")

    try:
        parts = urlsplit(url)
        explicit_port = parts.port
    except ValueError as e:
        raise BlockedDestination(f"URL could not be parsed: {e}") from e

    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise BlockedDestination(
            f"only http and https URLs are fetched, got {scheme or 'no scheme'!r}"
        )
    if parts.username is not None or parts.password is not None:
        raise BlockedDestination("URLs that carry a user name or password are not fetched")
    if not parts.hostname:
        raise BlockedDestination("URL has no host")

    hostname = parts.hostname
    if not _is_ip_literal(hostname):
        try:
            hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError as e:
            raise BlockedDestination("URL has an invalid host name") from e

    port = explicit_port or _DEFAULT_PORTS[scheme]
    addresses = await _resolve_addresses(hostname, port)
    if not addresses:
        raise FetchFailed(f"host {hostname!r} has no addresses")
    if not all(is_ip_allowed(address) for address in addresses):
        raise BlockedDestination(f"{hostname} is not a public internet address")

    # Rebuilt from the parsed parts so the HTTP client is handed the same host
    # that was checked here.
    host_in_url = f"[{hostname}]" if ":" in hostname else hostname
    netloc = host_in_url if port == _DEFAULT_PORTS[scheme] else f"{host_in_url}:{port}"
    normalized = urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))

    return PublicTarget(
        url=normalized, scheme=scheme, hostname=hostname, port=port, addresses=addresses
    )


def _pinned_request_parts(target: PublicTarget, address: str) -> tuple[str, str]:
    """The URL that names the checked address, and the Host header for it."""
    parts = urlsplit(target.url)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    pinned_url = f"{target.scheme}://{format_ip_for_url(address)}:{target.port}{path}"
    return pinned_url, parts.netloc


async def _read_capped(response: httpx.Response, max_bytes: int) -> bytes:
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise ResponseTooLarge(f"response is {declared} bytes, the limit is {max_bytes}")

    chunks = []
    total = 0
    # aiter_bytes yields decompressed data, so the limit also holds for a
    # small compressed body that expands to a very large one.
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ResponseTooLarge(f"response is larger than the {max_bytes} byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _lowercase_headers(headers: Any) -> Mapping[str, str]:
    return {str(name).lower(): str(value) for name, value in headers.items()}


async def _send_plain(
    target: PublicTarget,
    address: str,
    *,
    method: str,
    headers: Mapping[str, str] | None,
    timeout: float,
    max_bytes: int,
) -> FetchedResponse:
    pinned_url, host_header = _pinned_request_parts(target, address)
    request_headers = {k: v for k, v in (headers or {}).items() if k.lower() != "host"}
    request_headers["Host"] = host_header

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            async with client.stream(
                method,
                pinned_url,
                headers=request_headers,
                # The URL names an IP address, so the TLS name has to be given
                # separately for the certificate to be checked against the host.
                extensions={"sni_hostname": target.hostname},
            ) as response:
                body = b"" if method == "HEAD" else await _read_capped(response, max_bytes)
                return FetchedResponse(
                    url=target.url,
                    status_code=response.status_code,
                    headers=_lowercase_headers(response.headers),
                    content=body,
                )
    except httpx.HTTPError as e:
        raise FetchFailed(f"request to {target.hostname} failed: {e}") from e


async def _send_with_browser_fingerprint(
    target: PublicTarget,
    address: str,
    *,
    timeout: float,
    max_bytes: int,
) -> FetchedResponse:
    from curl_cffi import CurlError, CurlOpt
    from curl_cffi.requests import AsyncSession

    curl_options: dict = {
        CurlOpt.PROTOCOLS_STR: "http,https",
        CurlOpt.MAXFILESIZE_LARGE: max_bytes,
    }
    if not _is_ip_literal(target.hostname):
        # Make libcurl connect to the checked address instead of doing its own
        # DNS lookup for the host.
        curl_options[CurlOpt.RESOLVE] = [
            f"{target.hostname}:{target.port}:{format_ip_for_url(address)}"
        ]

    try:
        async with AsyncSession(
            impersonate="chrome",
            allow_redirects=False,
            timeout=timeout,
            curl_options=curl_options,
        ) as session:
            response = await session.get(
                target.url, headers={"Referer": "https://www.google.com/"}, stream=True
            )
            try:
                chunks = []
                total = 0
                async for chunk in response.aiter_content():
                    total += len(chunk)
                    if total > max_bytes:
                        raise ResponseTooLarge(
                            f"response is larger than the {max_bytes} byte limit"
                        )
                    chunks.append(chunk)
            finally:
                await response.aclose()
    except CurlError as e:
        if e.code == _CURL_FILESIZE_EXCEEDED:
            raise ResponseTooLarge(f"response is larger than the {max_bytes} byte limit") from e
        raise FetchFailed(f"request to {target.hostname} failed: {e}") from e

    return FetchedResponse(
        url=target.url,
        status_code=response.status_code,
        headers=_lowercase_headers(response.headers),
        content=b"".join(chunks),
    )


_Send = Callable[..., Awaitable[FetchedResponse]]


async def _send_to_first_reachable(
    send: _Send, target: PublicTarget, **options: Any
) -> FetchedResponse:
    last_error: FetchFailed | None = None
    for address in target.addresses:
        try:
            return await send(target, address, **options)
        except ResponseTooLarge:
            raise
        except FetchFailed as e:
            last_error = e
    assert last_error is not None
    raise last_error


async def _fetch(send: _Send, url: str, **options: Any) -> FetchedResponse:
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        target = await resolve_public_target(current)
        response = await _send_to_first_reachable(send, target, **options)
        location = response.headers.get("location")
        if response.status_code in _REDIRECT_STATUSES and location:
            current = urljoin(target.url, location)
            continue
        return replace(response, redirected=hop > 0)
    raise FetchFailed(f"more than {MAX_REDIRECTS} redirects")


async def fetch_public(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = PAGE_MAX_BYTES,
) -> FetchedResponse:
    """GET or HEAD a public URL with a plain HTTP client.

    Raises BlockedDestination, ResponseTooLarge or FetchFailed. An HTTP error
    status is returned, not raised.
    """
    return await _fetch(
        _send_plain, url, method=method, headers=headers, timeout=timeout, max_bytes=max_bytes
    )


async def fetch_public_as_browser(
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = PAGE_MAX_BYTES,
) -> FetchedResponse:
    """GET a public URL with a browser TLS fingerprint, for sites that refuse
    a plain client.

    Raises BlockedDestination, ResponseTooLarge or FetchFailed. An HTTP error
    status is returned, not raised.
    """
    return await _fetch(_send_with_browser_fingerprint, url, timeout=timeout, max_bytes=max_bytes)
