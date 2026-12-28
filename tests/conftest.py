"""
Pytest configuration.

Everything under tests/tools/ calls real sites, so it is marked `live`:
`pytest -m "not live"` runs only the tests that need no network.
"""

from pathlib import Path

import pytest

from rival_search_mcp.core.search.engines.duckduckgo import duckduckgo_request

_LIVE_DIR = Path(__file__).parent / "tools"


def pytest_configure(config):
    """Register the marker here so that `--strict-markers` accepts it."""
    config.addinivalue_line("markers", "live: needs the internet (everything under tests/tools/)")


def pytest_collection_modifyitems(items):
    """Mark the live tests by where they are, so a new one cannot be missed."""
    for item in items:
        if _LIVE_DIR in item.path.parents:
            item.add_marker(pytest.mark.live)


@pytest.fixture(autouse=True)
def no_duckduckgo_cooldown(monkeypatch):
    """One test's refused search must not silence DuckDuckGo in the next."""
    monkeypatch.setattr(duckduckgo_request, "cooldown", duckduckgo_request.Cooldown())
