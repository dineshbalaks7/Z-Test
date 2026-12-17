"""Centralised asynchronous LLM service with bounded retries, rate-limit backoff, and budget tracking."""

import asyncio
from dataclasses import dataclass, field
import logging
from typing import TypeVar

from pydantic import BaseModel

from app.core.config import Settings
from app.core.exceptions import (
    ExecutionBoundExceededError,
    LLMError,
    LLMRateLimitError,
    LLMStructuredOutputError,
    LLMTimeoutError,
)
from app.llm.base import BaseLLMProvider, LLMTokenUsage, StructuredLLMResponse
from app.llm.groq_provider import GroqLLMProvider

logger = logging.getLogger("ztest.llm.service")
SchemaT = TypeVar("SchemaT", bound=BaseModel)


@dataclass
class LLMCallBudget:
    """Tracks per-job LLM call limits and cumulative token usage."""

    max_calls: int
    calls_made: int = 0
    records: list[tuple[str, LLMTokenUsage]] = field(default_factory=list)

    def assert_can_call(self) -> None:
        """Raise ExecutionBoundExceededError if the planning call budget is exhausted."""
        if self.calls_made >= self.max_calls:
            raise ExecutionBoundExceededError(
                f"Planning LLM call budget exceeded ({self.calls_made} >= {self.max_calls})."
            )

    def record(self, purpose: str, usage: LLMTokenUsage) -> None:
        """Record a completed LLM invocation and its token usage."""
        self.calls_made += 1
        self.records.append((purpose, usage))

    @property
    def total_tokens(self) -> int:
        return sum(u.total_tokens for _, u in self.records)


class LLMService:
    """Centralised coordinator for structured LLM calls across Z-Test."""

    def __init__(
        self,
        settings: Settings,
        provider: BaseLLMProvider | None = None,
        *,
        backoff_base_seconds: float = 0.5,
    ) -> None:
        self.settings = settings
        self.provider: BaseLLMProvider = provider or GroqLLMProvider(settings)
        self.backoff_base_seconds = backoff_base_seconds

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[SchemaT],
        purpose: str,
        budget: LLMCallBudget | None = None,
        model_name: str | None = None,
        temperature: float | None = None,
        timeout_seconds: int | None = None,
        max_tokens: int | None = None,
        max_retries: int | None = None,
    ) -> StructuredLLMResponse[SchemaT]:
        """Execute a bounded, retried structured-output call without falling back to free text."""
        if budget is not None:
            budget.assert_can_call()

        effective_model = model_name or self.settings.GROQ_MODEL
        effective_temp = self.settings.LLM_TEMPERATURE if temperature is None else temperature
        effective_timeout = timeout_seconds or self.settings.LLM_TIMEOUT_SECONDS
        effective_max_tokens = max_tokens or self.settings.PLANNING_MAX_OUTPUT_TOKENS
        effective_retries = self.settings.LLM_MAX_RETRIES if max_retries is None else max_retries

        last_exc: Exception | None = None
        for attempt in range(effective_retries + 1):
            try:
                response = await self.provider.generate_structured(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    schema=schema,
                    model_name=effective_model,
                    temperature=effective_temp,
                    timeout_seconds=effective_timeout,
                    max_tokens=effective_max_tokens,
                )
                if budget is not None:
                    budget.record(purpose, response.usage)

                logger.info(
                    "Structured LLM call completed",
                    extra={
                        "purpose": purpose,
                        "provider": response.usage.provider,
                        "model": response.usage.model_name,
                        "prompt_tokens": response.usage.prompt_tokens,
                        "completion_tokens": response.usage.completion_tokens,
                        "total_tokens": response.usage.total_tokens,
                        "latency_ms": response.usage.latency_ms,
                    },
                )
                return response
            except LLMRateLimitError as exc:
                last_exc = exc
                # A long provider cooldown is not permission to retry after only ten seconds.
                if attempt >= effective_retries or (exc.retry_after_seconds is not None and exc.retry_after_seconds > 10.0):
                    raise
                delay = (
                    min(exc.retry_after_seconds, 10.0)
                    if exc.retry_after_seconds is not None
                    else self.backoff_base_seconds * (2**attempt)
                )
                logger.warning(
                    "LLM rate limited; retrying after backoff",
                    extra={"purpose": purpose, "attempt": attempt + 1, "delay_s": delay},
                )
                await asyncio.sleep(delay)
            except (LLMTimeoutError, LLMStructuredOutputError, LLMError) as exc:
                last_exc = exc
                # Retry transient timeouts/structured-output glitches within configured retry limit
                if attempt >= effective_retries or not isinstance(
                    exc, (LLMTimeoutError, LLMStructuredOutputError)
                ):
                    raise
                logger.warning(
                    "Retrying structured LLM call",
                    extra={
                        "purpose": purpose,
                        "attempt": attempt + 1,
                        "error_code": exc.error_code,
                    },
                )
                await asyncio.sleep(self.backoff_base_seconds * (attempt + 1))

        assert last_exc is not None
        raise last_exc
