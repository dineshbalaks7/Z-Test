"""Health check endpoint under /api/v1/health."""

from fastapi import APIRouter, Depends, Request

from app.core.config import Settings, get_settings
from app.schemas.health import HealthResponse
from app.services.health_service import HealthService

router = APIRouter(tags=["Health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="System health check",
    description="Verify API availability, SQLite database connectivity, storage readiness, and browser engine status.",
)
async def health_check(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    """Return current application health status."""
    browser_engine = getattr(request.app.state, "browser_engine", None)
    service = HealthService(settings=settings, browser_engine=browser_engine)
    return service.get_health()
