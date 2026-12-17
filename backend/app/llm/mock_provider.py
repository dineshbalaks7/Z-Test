"""Deterministic mock LLM provider for offline automated testing (zero Groq token usage)."""

from collections.abc import Callable
from dataclasses import dataclass
import json
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.exceptions import LLMStructuredOutputError
from app.llm.base import BaseLLMProvider, LLMTokenUsage, StructuredLLMResponse

SchemaT = TypeVar("SchemaT", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class MockLLMCallRecord:
    """Metadata recorded for test assertions without persisting sensitive prompt payloads."""

    schema_name: str
    model_name: str
    temperature: float
    prompt_chars: int


class MockLLMProvider(BaseLLMProvider):
    """Scriptable mock LLM provider supporting valid outputs, JSON strings, and fault injection."""

    provider_name = "mock"

    def __init__(
        self,
        responses: list[Any] | None = None,
        *,
        handler: Callable[[type[BaseModel], str, str], Any] | None = None,
    ) -> None:
        self._queue: list[Any] = list(responses or [])
        self._handler = handler
        self.calls: list[MockLLMCallRecord] = []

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
        self.calls.append(
            MockLLMCallRecord(
                schema_name=schema.__name__,
                model_name=model_name,
                temperature=temperature,
                prompt_chars=len(system_prompt) + len(user_prompt),
            )
        )

        if self._queue:
            item = self._queue.pop(0)
        elif self._handler is not None:
            item = self._handler(schema, system_prompt, user_prompt)
        else:
            raise LLMStructuredOutputError(f"MockLLMProvider has no response configured for {schema.__name__}.")

        if isinstance(item, BaseException):
            raise item

        if isinstance(item, str):
            try:
                raw_obj = json.loads(item)
                parsed = schema.model_validate(raw_obj)
            except (json.JSONDecodeError, ValidationError) as exc:
                raise LLMStructuredOutputError(
                    f"Mock LLM returned invalid JSON for {schema.__name__}: {exc}"
                ) from exc
        elif isinstance(item, schema):
            parsed = item
        elif isinstance(item, dict):
            try:
                parsed = schema.model_validate(item)
            except ValidationError as exc:
                raise LLMStructuredOutputError(
                    f"Mock LLM dict failed schema validation for {schema.__name__}: {exc}"
                ) from exc
        else:
            raise LLMStructuredOutputError(
                f"Unsupported mock payload type '{type(item).__name__}' for {schema.__name__}."
            )

        est_prompt = max(1, (len(system_prompt) + len(user_prompt)) // 4)
        est_comp = max(1, len(parsed.model_dump_json()) // 4)
        return StructuredLLMResponse(
            parsed=parsed,
            usage=LLMTokenUsage(
                provider=self.provider_name,
                model_name=model_name,
                prompt_tokens=est_prompt,
                completion_tokens=est_comp,
                total_tokens=est_prompt + est_comp,
                latency_ms=2.5,
            ),
        )
