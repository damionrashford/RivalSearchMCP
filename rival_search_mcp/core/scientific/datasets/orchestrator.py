"""
Dataset discovery orchestrator.
Coordinates searching across multiple dataset repositories.
"""

from typing import Any

from rival_search_mcp.logging.logger import logger

from ..sources import interleave_by_title, search_sources
from .providers.huggingface import HuggingFaceDatasetProvider
from .providers.kaggle import KaggleDatasetProvider
from .providers.zenodo import ZenodoDatasetProvider


class DatasetDiscoveryOrchestrator:
    """Orchestrates dataset searches across multiple repositories."""

    def __init__(self):
        self.providers = {
            "kaggle": KaggleDatasetProvider(),
            "huggingface": HuggingFaceDatasetProvider(),
            "zenodo": ZenodoDatasetProvider(),
        }

    async def search_datasets(
        self, query: str, sources: list[str], limit: int = 20
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """
        Search for datasets across multiple sources.

        Args:
            query: Search query
            sources: Provider names to search
            limit: Maximum results, per source and in total

        Returns:
            The datasets, deduplicated by title and interleaved across sources,
            and a {source, reason} entry for each source that failed.
        """
        answered, failed = await search_sources(self.providers, sources, query, limit)
        datasets = interleave_by_title(answered)
        logger.info(
            "Dataset search completed: %d unique datasets from %d sources",
            len(datasets),
            len(answered),
        )
        return datasets[:limit], failed
