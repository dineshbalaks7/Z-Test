"""Foundational bounded-execution contract for future LangGraph agents."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from app.core.security import AgentExecutionBounds


@dataclass(frozen=True, slots=True)
class AgentRuntimeConfig:
    """Configuration snapshot passed to future agent workflows."""

    model_name: str
    bounds: AgentExecutionBounds


class BaseAgent(ABC):
    """Abstract base interface for future autonomous testing agents."""

    def __init__(self, config: AgentRuntimeConfig) -> None:
        self.config = config

    @abstractmethod
    async def run(self, context: dict[str, Any]) -> dict[str, Any]:
        """Execute the agent workflow within configured execution bounds."""

