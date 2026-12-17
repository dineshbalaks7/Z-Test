"""LangChain Groq provider implementation with strict structured output and sanitised errors."""

import asyncio
import logging
import time
from typing import Any, Literal, TypeVar

import groq
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from pydantic import BaseModel

from app.core.config import Settings
from app.core.exceptions import (
    LLMConfigurationError,
    LLMError,
    LLMRateLimitError,
    LLMStructuredOutputError,
    LLMTimeoutError,
)
from app.core.security import redact_sensitive_text
from app.llm.base import BaseLLMProvider, LLMTokenUsage, StructuredLLMResponse

logger = logging.getLogger("ztest.llm.groq")
SchemaT = TypeVar("SchemaT", bound=BaseModel)


class GroqLLMProvider(BaseLLMProvider):
    """Asynchronous Groq LLM adapter using LangChain ChatGroq structured output."""

    provider_name = "groq"

    def __init__(
        self,
        settings: Settings,
        *,
        structured_method: Literal["json_schema", "function_calling", "json_mode"] = "json_schema",
    ) -> None:
        self.settings = settings
        self.structured_method = structured_method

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
        api_key = self.settings.GROQ_API_KEY.get_secret_value().strip()
        if not api_key:
            raise LLMConfigurationError(
                "GROQ_API_KEY is not configured. Set GROQ_API_KEY in environment settings before calling Groq."
            )

        client = ChatGroq(
            model=model_name,
            api_key=api_key,
            temperature=temperature,
            timeout=timeout_seconds,
            max_retries=0,  # Retries are managed centrally by LLMService
            max_tokens=max_tokens,
        )

        structured_runnable = client.with_structured_output(
            schema,
            method=self.structured_method,
            include_raw=True,
        )

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ]

        start = time.perf_counter()
        try:
            result: Any = await asyncio.wait_for(
                structured_runnable.ainvoke(messages),
                timeout=float(timeout_seconds),
            )
        except (asyncio.TimeoutError, TimeoutError, groq.APITimeoutError) as exc:
            raise LLMTimeoutError(
                f"Groq request timed out after {timeout_seconds}s."
            ) from exc
        except groq.RateLimitError as exc:
            retry_after = self._extract_retry_after(exc)
            raise LLMRateLimitError(
                "Groq rate limit exceeded.",
                retry_after_seconds=retry_after,
            ) from exc
        except groq.AuthenticationError as exc:
            raise LLMConfigurationError(
                "Groq authentication failed. Verify GROQ_API_KEY configuration."
            ) from exc
        except groq.BadRequestError as exc:
            raise LLMStructuredOutputError(
                f"Groq rejected structured output request: {redact_sensitive_text(str(exc))}"
            ) from exc
        except groq.APIError as exc:
            raise LLMError(
                f"Groq API error: {redact_sensitive_text(str(exc))}"
            ) from exc
        except Exception as exc:
            raise LLMError(
                f"Unexpected LLM invocation error: {redact_sensitive_text(str(exc))}"
            ) from exc

        latency_ms = round((time.perf_counter() - start) * 1000, 2)

        if not isinstance(result, dict):
            raise LLMStructuredOutputError("LLM provider did not return expected structured envelope.")

        parsing_error = result.get("parsing_error")
        parsed = result.get("parsed")
        raw_msg = result.get("raw")

        if parsing_error is not None or not isinstance(parsed, schema):
            err_detail = redact_sensitive_text(str(parsing_error)) if parsing_error else "Missing parsed schema output"
            raise LLMStructuredOutputError(
                f"Failed to validate structured output against {schema.__name__}: {err_detail}"
            )

        prompt_tokens, completion_tokens, total_tokens = self._extract_usage(raw_msg)
        return StructuredLLMResponse(
            parsed=parsed,
            usage=LLMTokenUsage(
                provider=self.provider_name,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                latency_ms=latency_ms,
            ),
        )

    @staticmethod
    def _extract_retry_after(exc: groq.RateLimitError) -> float | None:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        if headers:
            raw_val = headers.get("retry-after")
            if raw_val is not None:
                try:
                    return float(raw_val)
                except ValueError:
                    return None
        return None

    @staticmethod
    def _extract_usage(raw_msg: Any) -> tuple[int, int, int]:
        usage_meta = getattr(raw_msg, "usage_metadata", None)
        if isinstance(usage_meta, dict):
            pt = int(usage_meta.get("input_tokens", 0) or 0)
            ct = int(usage_meta.get("output_tokens", 0) or 0)
            tt = int(usage_meta.get("total_tokens", pt + ct) or (pt + ct))
            return pt, ct, tt

        resp_meta = getattr(raw_msg, "response_metadata", None)
        if isinstance(resp_meta, dict):
            token_usage = resp_meta.get("token_usage") or {}
            if isinstance(token_usage, dict):
                pt = int(token_usage.get("prompt_tokens", 0) or 0)
                ct = int(token_usage.get("completion_tokens", 0) or 0)
                tt = int(token_usage.get("total_tokens", pt + ct) or (pt + ct))
                return pt, ct, tt

        return 0, 0, 0
