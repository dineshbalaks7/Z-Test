"""Unit tests for Module 2 security policies, redaction, and configuration validation."""

from pydantic import ValidationError
import pytest

from app.core.config import Settings
from app.core.exceptions import TargetNotAuthorisedError
from app.core.security import (
    redact_sensitive_text,
    sanitise_url,
    validate_target_url_policy,
)
from app.main import create_app


def test_production_blocks_unsafe_localhost_and_private_flags() -> None:
    """Startup configuration must reject localhost/private target flags in production."""
    with pytest.raises(ValidationError):
        Settings(APP_ENV="production", BROWSER_ALLOW_LOCALHOST=True)

    with pytest.raises(ValidationError):
        Settings(APP_ENV="production", ALLOW_PRIVATE_NETWORK_TARGETS=True)


def test_invalid_browser_allowed_origins_rejected() -> None:
    """BROWSER_ALLOWED_ORIGINS must accept only origin-only http/https URLs."""
    with pytest.raises(ValidationError):
        Settings(BROWSER_ALLOWED_ORIGINS=["https://example.com/path"])

    with pytest.raises(ValidationError):
        Settings(BROWSER_ALLOWED_ORIGINS=["ftp://example.com"])


def test_dev_api_disabled_in_production() -> None:
    """Development browser routes must not be mounted when APP_ENV=production."""
    prod_settings = Settings(APP_ENV="production", BROWSER_DEV_API_ENABLED=True)
    assert prod_settings.is_browser_dev_api_enabled is False
    prod_app = create_app(settings_override=prod_settings)
    paths = {getattr(route, "path", None) for route in prod_app.routes}
    assert "/api/v1/dev/browser/sessions" not in paths


def test_url_security_policy_blocks_ssrf_and_schemes() -> None:
    """SSRF, metadata, private IP, credential URLs, and non-http schemes must be blocked."""
    strict_settings = Settings(APP_ENV="testing", BROWSER_ALLOW_LOCALHOST=False)

    for bad_url in [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://user:pass@example.com/",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://10.0.0.5/admin",
        "http://192.168.1.10/",
        "http://[::ffff:169.254.169.254]/",
        "http://127.0.0.1:8000/",
        "http://localhost:5173/",
    ]:
        with pytest.raises(TargetNotAuthorisedError):
            validate_target_url_policy(bad_url, strict_settings)


def test_origin_allowlist_and_dev_localhost() -> None:
    """Authorised localhost and origin allowlists should permit only matching origins."""
    dev_settings = Settings(
        APP_ENV="testing",
        BROWSER_ALLOW_LOCALHOST=True,
        BROWSER_ALLOWED_ORIGINS=["http://127.0.0.1:8099"],
    )
    assert (
        validate_target_url_policy("http://127.0.0.1:8099/login", dev_settings)
        == "http://127.0.0.1:8099/login"
    )
    with pytest.raises(TargetNotAuthorisedError):
        validate_target_url_policy("http://127.0.0.1:9000/login", dev_settings)


def test_sensitive_url_and_text_redaction() -> None:
    """Sanitisation helpers must mask tokens, passwords, JWTs, and API keys."""
    clean_url = sanitise_url("https://example.com/cb?code=abc123&token=secret99&page=2")
    assert "abc123" not in clean_url
    assert "secret99" not in clean_url
    assert "page=2" in clean_url

    clean_text = redact_sensitive_text(
        "Auth failed Bearer my_secret_token password=pass123 token=gsk_abcdef1234567890"
    )
    assert "my_secret_token" not in clean_text
    assert "pass123" not in clean_text
    assert "gsk_abcdef1234567890" not in clean_text
