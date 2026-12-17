"""Shared Pydantic schema primitives."""

from typing import Any

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    """Structured error object returned by centralised exception handlers."""

    code: str
    message: str
    details: Any = None


class ErrorResponse(BaseModel):
    """Standard API error envelope."""

    error: ErrorDetail
    request_id: str | None = None


class PaginationParams(BaseModel):
    """Standard pagination parameters for list endpoints."""

    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)

