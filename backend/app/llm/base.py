"""Abstract LLM provider contract and structured response metadata."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Generic, TypeVar

from pydantic import BaseModel

SchemaT = TypeVar("SchemaT", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class LLMTokenUsage:
    """Token consumption and latency recorded for a single LLM call."""

    provider: str
    model_name: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float


@dataclass(frozen=True, slots=True)
class StructuredLLMResponse(Generic[SchemaT]):
    """Validated Pydantic output paired with token and latency metrics."""

    parsed: SchemaT
    usage: LLMTokenUsage


class BaseLLMProvider(ABC):
    """Dependency-injection interface for structured asynchronous LLM providers."""

    provider_name: str = "base"

    @abstractmethod
    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[SchemaT],
        model_name: str,
        temperature: float,
        timeout_seconds: int,
        max_tokens: int,
    ) -> StructuredLLMResponse[SchemaT]:
        """Invoke the LLM and return a strictly validated Pydantic instance."""
