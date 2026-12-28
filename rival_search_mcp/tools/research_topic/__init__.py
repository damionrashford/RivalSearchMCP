"""The two modes of the `research_topic` tool."""

from .entity_mode import run_entity_mode
from .topic_mode import run_topic_mode

__all__ = ["run_entity_mode", "run_topic_mode"]
