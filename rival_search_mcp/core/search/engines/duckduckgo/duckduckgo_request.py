"""
The one way this server asks html.duckduckgo.com for a result page.

DuckDuckGo turns requests away for two reasons, both measured:

- The headers are not a browser's. A browser user agent is not enough: without
  both the `Sec-Fetch-*` and the `sec-ch-ua*` headers the answer is always 202.
  Scrapling's AsyncFetcher sends Chrome's full set. The TLS handshake makes no
  difference. A GET is served; the form's POST is not.
- The address has asked too much lately. A cloud host's shared address gets far
  fewer searches than a home one. It answers 202, or 200 with an error page, and
  403 when it keeps being asked. A home address was served again after three
  quiet minutes; a cloud one was still refused after five.

Headers do not change the second, so after being turned away nothing is sent until a
cool-down ends. Web and news searches share it, because they share the address.
"""

import math
import time
from typing import Any
from urllib.parse import urlencode

from curl_cffi import CurlError
from scrapling.fetchers import AsyncFetcher
from scrapling.parser import Selector

from rival_search_mcp.logging.logger import logger

SEARCH_URL = "https://html.duckduckgo.com/html/"
_TURNED_AWAY = frozenset({202, 403, 429})
_UNREADABLE = "no readable results on the page (blocked or layout changed)"

# Single refusals that clear by themselves do happen, so the first pause is
# short. Each refusal in a row doubles it.
FIRST_PAUSE_SECONDS = 60
LONGEST_PAUSE_SECONDS = 3600


class DuckDuckGoUnavailable(Exception):
    """The message is shown to the client."""


class Cooldown:
    """How long to leave DuckDuckGo alone after it turned a request away.

    Kept in memory: each instance of the server has its own address, and it is
    the address that is limited. Wall-clock time, because the host can pause the
    process between requests.
    """

    def __init__(self) -> None:
        self._until = 0.0
        self._pause = FIRST_PAUSE_SECONDS

    def seconds_left(self) -> float:
        return max(0.0, self._until - time.time())

    def turned_away(self) -> None:
        # Searches already under way when the pause began count as one refusal.
        if self.seconds_left():
            return
        self._until = time.time() + self._pause
        self._pause = min(self._pause * 2, LONGEST_PAUSE_SECONDS)

    def served(self) -> None:
        self._until = 0.0
        self._pause = FIRST_PAUSE_SECONDS


cooldown = Cooldown()


def _pause_note() -> str:
    return f"will not be asked again for {math.ceil(cooldown.seconds_left() / 60)} min"


async def duckduckgo_results_page(query: str) -> Selector:
    """The result page for `query`: it has result cards, or says there are none.

    Raises DuckDuckGoUnavailable when there is no such page, without sending
    anything while a cool-down is running.
    """
    if cooldown.seconds_left():
        raise DuckDuckGoUnavailable(f"rate limited, {_pause_note()}")

    try:
        response = await AsyncFetcher.get(
            f"{SEARCH_URL}?{urlencode({'q': query})}", stealthy_headers=True
        )
    except CurlError as e:
        raise DuckDuckGoUnavailable("network error") from e

    if response.status == 200:
        page = _parse(response)
        if page.css("a.result__a, .no-results, .result--no-result"):
            cooldown.served()
            return page
        reason = _UNREADABLE
    elif response.status in _TURNED_AWAY:
        reason = f"rate limited (HTTP {response.status})"
    else:
        raise DuckDuckGoUnavailable(f"HTTP {response.status}")

    cooldown.turned_away()
    message = f"{reason}, {_pause_note()}"
    logger.warning("DuckDuckGo: %s", message)
    raise DuckDuckGoUnavailable(message)


def _parse(response: Any) -> Selector:
    return Selector(content=response.body.decode("utf-8", "replace") or "<html></html>")
