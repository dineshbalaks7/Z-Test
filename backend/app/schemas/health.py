"""Schemas for the system health check endpoint."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class DatabaseHealth(BaseModel):
    """Database readiness indicator."""

    status: Literal["ok", "error"]
    dialect: str


class StorageHealth(BaseModel):
    """Artifact storage readiness indicator."""

    status: Literal["ok", "error"]
    directories: list[str] = Field(default_factory=list)


class BrowserHealth(BaseModel):
    """Playwright browser engine readiness indicator."""

    status: Literal["ok", "stopped", "error"]
    active_sessions: int = 0


class HealthChecks(BaseModel):
    """Collection of subsystem readiness checks."""

    database: DatabaseHealth
    storage: StorageHealth
    browser: BrowserHealth | None = None


class HealthResponse(BaseModel):
    """Response payload for GET /api/v1/health."""

    status: Literal["healthy", "degraded"]
    app_name: str
    environment: str
    version: str
    timestamp: datetime
    checks: HealthChecks
