"""Pytest fixtures for Z-Test backend tests."""

from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings, get_settings
from app.core.storage import ensure_storage_directories
from app.database.session import dispose_engine
from app.main import create_app


@pytest.fixture(autouse=True)
def prevent_live_provider_calls(monkeypatch: pytest.MonkeyPatch):
    """Local .env keys must never turn an automated test into a paid provider call."""
    monkeypatch.setenv("GROQ_API_KEY", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def test_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Provide isolated SQLite database and storage settings per test."""
    db_path = tmp_path / "test_ztest.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:5173"]')

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    return settings


@pytest.fixture
def app(test_settings: Settings) -> FastAPI:
    """Create a FastAPI app configured with isolated test settings."""
    application = create_app(settings_override=test_settings)
    application.dependency_overrides[get_settings] = lambda: test_settings
    return application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Yield an async HTTPX client wired directly to the ASGI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client

    dispose_engine()
    get_settings.cache_clear()

