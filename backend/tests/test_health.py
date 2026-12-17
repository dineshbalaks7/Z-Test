"""Tests for API v1 health check, request ID middleware, error handling, and storage config."""

from pathlib import Path

from fastapi import FastAPI
from httpx import AsyncClient
import pytest

from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.core.security import AgentExecutionBounds, redact_sensitive_value, validate_target_url_policy


async def test_health_check_returns_healthy(client: AsyncClient) -> None:
    """GET /api/v1/health should report healthy SQLite and storage checks."""
    response = await client.get("/api/v1/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "healthy"
    assert payload["app_name"] == "Z-Test"
    assert payload["environment"] == "testing"
    assert payload["checks"]["database"] == {"status": "ok", "dialect": "sqlite"}
    assert payload["checks"]["storage"]["status"] == "ok"
    assert set(payload["checks"]["storage"]["directories"]) == {
        "screenshots",
        "reports",
        "traces",
        "recordings",
    }


async def test_request_id_header_generated_and_propagated(client: AsyncClient) -> None:
    """Responses should always include X-Request-ID and echo caller-supplied values."""
    auto_response = await client.get("/api/v1/health")
    assert "x-request-id" in auto_response.headers
    assert len(auto_response.headers["x-request-id"]) > 0

    custom_id = "req-ztest-12345"
    propagated_response = await client.get(
        "/api/v1/health",
        headers={"X-Request-ID": custom_id},
    )
    assert propagated_response.headers["x-request-id"] == custom_id


async def test_centralised_not_found_response_format(client: AsyncClient) -> None:
    """Unknown routes should return the standard structured error envelope with request_id."""
    response = await client.get("/api/v1/nonexistent")

    assert response.status_code == 404
    payload = response.json()
    assert payload["error"]["code"] == "HTTP_404"
    assert payload["request_id"] == response.headers["x-request-id"]


async def test_domain_exception_handler(app: FastAPI, client: AsyncClient) -> None:
    """Custom ZTestException subclasses should serialise through the domain handler."""

    @app.get("/api/v1/_test-domain-error")
    async def trigger_domain_error() -> None:
        raise NotFoundError("Sample resource missing", details={"resource": "test"})

    response = await client.get("/api/v1/_test-domain-error")
    assert response.status_code == 404
    payload = response.json()
    assert payload["error"] == {
        "code": "NOT_FOUND",
        "message": "Sample resource missing",
        "details": {"resource": "test"},
    }
    assert payload["request_id"] == response.headers["x-request-id"]


async def test_cors_allows_configured_origin(client: AsyncClient) -> None:
    """Preflight CORS requests from configured origins should include allow-origin header."""
    response = await client.options(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


async def test_default_cors_supports_both_local_frontend_addresses(monkeypatch) -> None:
    """The documented 127.0.0.1 frontend must work without a custom environment file."""
    from httpx import ASGITransport
    from app.main import create_app
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    app = create_app(Settings(_env_file=None))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as local:
        for origin in ["http://localhost:5173", "http://127.0.0.1:5173"]:
            response = await local.options("/api/v1/health", headers={
                "Origin": origin, "Access-Control-Request-Method": "GET"})
            assert response.status_code == 200
            assert response.headers.get("access-control-allow-origin") == origin
        response = await local.options("/api/v1/health", headers={
            "Origin": "https://untrusted.example", "Access-Control-Request-Method": "GET"})
        assert response.status_code == 400
        assert "access-control-allow-origin" not in response.headers


def test_storage_directories_created(test_settings: Settings) -> None:
    """Configured storage subdirectories should exist under STORAGE_DIR."""
    for name, path in test_settings.storage_subdirs.items():
        assert isinstance(path, Path)
        assert path.is_dir(), f"Missing storage subdirectory: {name}"


def test_security_foundation_helpers(test_settings: Settings) -> None:
    """Security helpers should enforce bounds, redact secrets, and validate URL schemes."""
    bounds = AgentExecutionBounds.from_settings(test_settings)
    bounds.assert_within_limits(steps=1, retries=0, llm_calls=1)

    assert redact_sensitive_value("gsk_secret_token_9876") == "*****************9876"
    assert validate_target_url_policy("https://example.com/login", test_settings) == (
        "https://example.com/login"
    )
    with pytest.raises(Exception):
        validate_target_url_policy("file:///etc/passwd", test_settings)


async def test_lifespan_initializes_and_disposes_resources(
    app: FastAPI, test_settings: Settings
) -> None:
    """FastAPI lifespan should initialize storage/DB on startup and dispose cleanly on shutdown."""
    async with app.router.lifespan_context(app):
        for path in test_settings.storage_subdirs.values():
            assert path.is_dir()

