"""Health verification service checking database, storage, and browser readiness."""

from app import __version__
from app.browser.engine import BrowserEngine
from app.core.config import Settings
from app.core.storage import check_storage_health
from app.database.session import check_database_health
from app.schemas.health import (
    BrowserHealth,
    DatabaseHealth,
    HealthChecks,
    HealthResponse,
    StorageHealth,
)
from app.utils.datetime import utc_now


class HealthService:
    """Computes live readiness status for core platform subsystems."""

    def __init__(self, settings: Settings, browser_engine: BrowserEngine | None = None) -> None:
        self.settings = settings
        self.browser_engine = browser_engine

    def get_health(self) -> HealthResponse:
        """Inspect database connectivity, storage directories, and browser engine status."""
        db_ok, dialect = check_database_health()
        storage_ok, ready_dirs = check_storage_health(self.settings)

        browser_health: BrowserHealth | None = None
        browser_ok = True
        if self.browser_engine is not None:
            b_status = self.browser_engine.browser_manager.health_status()
            active = self.browser_engine.session_manager.active_session_count()
            browser_health = BrowserHealth(status=b_status, active_sessions=active)
            browser_ok = b_status != "error"

        overall_status = "healthy" if (db_ok and storage_ok and browser_ok) else "degraded"

        return HealthResponse(
            status=overall_status,
            app_name=self.settings.APP_NAME,
            environment=self.settings.APP_ENV,
            version=__version__,
            timestamp=utc_now(),
            checks=HealthChecks(
                database=DatabaseHealth(
                    status="ok" if db_ok else "error",
                    dialect=dialect,
                ),
                storage=StorageHealth(
                    status="ok" if storage_ok else "error",
                    directories=ready_dirs,
                ),
                browser=browser_health,
            ),
        )
