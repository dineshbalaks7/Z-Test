"""Top-level router for API v1."""

from fastapi import APIRouter

from app.api.v1.endpoints.browser_dev import router as browser_dev_router
from app.api.v1.endpoints.discovery import router as discovery_router
from app.api.v1.endpoints.evidence import router as evidence_router
from app.api.v1.endpoints.execution import router as execution_router
from app.api.v1.endpoints.healing import router as healing_router
from app.api.v1.endpoints.health import router as health_router
from app.api.v1.endpoints.planning import router as planning_router
from app.api.v1.endpoints.rca import router as rca_router
from app.api.v1.endpoints.test_data import router as test_data_router
from app.api.v1.endpoints.workspace import router as workspace_router
from app.core.config import Settings, get_settings


def build_api_v1_router(settings: Settings | None = None) -> APIRouter:
    """Build API v1 router, mounting development endpoints only when explicitly enabled."""
    active_settings = settings or get_settings()
    router = APIRouter(prefix="/api/v1")
    router.include_router(health_router)
    router.include_router(discovery_router)
    router.include_router(planning_router)
    router.include_router(execution_router)
    router.include_router(test_data_router)
    router.include_router(healing_router)
    router.include_router(evidence_router)
    router.include_router(rca_router)
    router.include_router(workspace_router)
    if active_settings.is_browser_dev_api_enabled:
        router.include_router(browser_dev_router)
    return router


api_v1_router = build_api_v1_router()
