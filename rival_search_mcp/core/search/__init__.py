"""
Multi-engine web search package for RivalSearchMCP.

`rival_search_mcp.tools.multi_search.MultiSearchOrchestrator` runs all three
engines together. The symbols re-exported here are for callers that want a
single engine.
"""

from .core import BaseSearchEngine, MultiSearchResult
from .engines import DuckDuckGoSearchEngine

__all__ = [
    "BaseSearchEngine",
    "DuckDuckGoSearchEngine",
    "MultiSearchResult",
]
