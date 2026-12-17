"""FastAPI application entry point and lifecycle management."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.v1.router import build_api_v1_router
from app.browser.engine import BrowserEngine
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestIDMiddleware
from app.core.storage import ensure_storage_directories
from app.database.session import check_database_health, dispose_engine
from app.services.discovery_service import DiscoveryCoordinator
from app.services.execution_service import ExecutionCoordinator
from app.services.planning_service import PlanningCoordinator

logger = logging.getLogger("ztest.app")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage startup and shutdown initialization cleanly."""
    settings = getattr(app.state, "settings", None) or get_settings()
    configure_logging(settings.LOG_LEVEL)

    storage_paths = ensure_storage_directories(settings)
    db_ok, dialect = check_database_health()

    browser_engine = getattr(app.state, "browser_engine", None)
    if browser_engine is None:
        browser_engine = BrowserEngine(settings)
        app.state.browser_engine = browser_engine
    await browser_engine.startup()

    discovery_coordinator = getattr(app.state, "discovery_coordinator", None)
    if discovery_coordinator is None:
        discovery_coordinator = DiscoveryCoordinator(browser_engine, settings)
        app.state.discovery_coordinator = discovery_coordinator
    recovered_runs = discovery_coordinator.recover_on_startup()

    planning_coordinator = getattr(app.state, "planning_coordinator", None)
    if planning_coordinator is None:
        planning_coordinator = PlanningCoordinator(settings)
        app.state.planning_coordinator = planning_coordinator
    recovered_plans = planning_coordinator.recover_on_startup()

    execution_coordinator = getattr(app.state, "execution_coordinator", None)
    if execution_coordinator is None:
        execution_coordinator = ExecutionCoordinator(settings, browser_engine=browser_engine)
        app.state.execution_coordinator = execution_coordinator
    recovered_executions = execution_coordinator.recover_on_startup()

    logger.info(
        "Application startup complete",
        extra={
            "app_name": settings.APP_NAME,
            "environment": settings.APP_ENV,
            "version": __version__,
            "database_ready": db_ok,
            "database_dialect": dialect,
            "storage_root": str(storage_paths.root),
            "browser_ready": browser_engine.browser_manager.is_healthy(),
            "recovered_discovery_runs": recovered_runs,
            "recovered_planning_jobs": recovered_plans,
            "recovered_executions": recovered_executions,
        },
    )

    try:
        yield
    finally:
        await execution_coordinator.shutdown()
        await planning_coordinator.shutdown()
        await discovery_coordinator.shutdown()
        await browser_engine.shutdown()
        dispose_engine()
        logger.info("Application shutdown complete")


def create_app(settings_override: Settings | None = None) -> FastAPI:
    """Application factory creating a configured FastAPI instance."""
    settings = settings_override or get_settings()
    configure_logging(settings.LOG_LEVEL)

    app = FastAPI(
        title=settings.APP_NAME,
        description="Autonomous AI Software Testing Platform — API",
        version=__version__,
        debug=settings.APP_DEBUG,
        lifespan=lifespan,
    )
    app.state.settings = settings
    browser_engine = BrowserEngine(settings)
    app.state.browser_engine = browser_engine
    app.state.discovery_coordinator = DiscoveryCoordinator(browser_engine, settings)
    app.state.planning_coordinator = PlanningCoordinator(settings)
    app.state.execution_coordinator = ExecutionCoordinator(settings, browser_engine=browser_engine)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(RequestIDMiddleware)

    register_exception_handlers(app)
    app.include_router(build_api_v1_router(settings))

    @app.get("/", tags=["Root"], summary="API metadata")
    async def root() -> dict[str, str]:
        return {
            "app": settings.APP_NAME,
            "version": __version__,
            "health": "/api/v1/health",
        }

    return app


app = create_app()
