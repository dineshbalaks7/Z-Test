"""Comprehensive Playwright browser engine unit and integration tests."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.browser.engine import BrowserEngine
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    SessionAccessDeniedError,
    SessionLimitExceededError,
    SessionNotFoundError,
    TargetNotAuthorisedError,
)
from app.core.storage import ensure_storage_directories
from app.database.session import dispose_engine
from app.main import create_app
from app.schemas.browser import LocatorSpec
from tests.fixtures.test_app_server import run_sandbox_server


@pytest.fixture(scope="module")
def sandbox_url() -> Iterator[str]:
    """Run controlled local HTML test server for Playwright tests."""
    with run_sandbox_server() as base_url:
        yield base_url


@pytest.fixture
def browser_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox_url: str) -> Settings:
    """Provide isolated test settings allowing the local sandbox origin."""
    db_path = tmp_path / "browser_test.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{sandbox_url}"]')
    monkeypatch.setenv("BROWSER_MAX_CONCURRENT_SESSIONS", "2")
    monkeypatch.setenv("BROWSER_ACTION_TIMEOUT_MS", "3000")
    monkeypatch.setenv("BROWSER_NAVIGATION_TIMEOUT_MS", "5000")
    monkeypatch.setenv("BROWSER_OBSERVATION_MAX_TEXT_LENGTH", "300")
    monkeypatch.setenv("BROWSER_DEV_API_ENABLED", "true")

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    return settings


@pytest.fixture
async def engine(browser_settings: Settings) -> AsyncIterator[BrowserEngine]:
    """Start and shut down a real Playwright BrowserEngine."""
    eng = BrowserEngine(browser_settings)
    await eng.startup()
    try:
        yield eng
    finally:
        await eng.shutdown()
        dispose_engine()
        get_settings.cache_clear()


async def test_browser_lifecycle_health_and_restart(engine: BrowserEngine) -> None:
    """BrowserEngine should start healthy, support safe restart, and shut down cleanly."""
    assert engine.browser_manager.is_healthy() is True
    assert engine.browser_manager.health_status() == "ok"

    await engine.browser_manager.restart()
    assert engine.browser_manager.is_healthy() is True


async def test_session_isolation_ownership_and_concurrency_limits(
    engine: BrowserEngine, sandbox_url: str
) -> None:
    """Sessions must isolate cookies, enforce ownership, and enforce max concurrent sessions."""
    s1 = await engine.session_manager.create_session(owner_id="alice")
    s2 = await engine.session_manager.create_session(owner_id="bob")

    # Max concurrent sessions = 2 -> 3rd session must fail
    with pytest.raises(SessionLimitExceededError):
        await engine.session_manager.create_session(owner_id="alice")

    # Ownership validation
    with pytest.raises(SessionAccessDeniedError):
        engine.session_manager.get_session(s1.session_id, owner_id="bob")

    # Cookie isolation between isolated BrowserContexts
    await engine.actions.navigate(s1, f"{sandbox_url}/set-cookie?value=alpha")
    await engine.actions.navigate(s2, f"{sandbox_url}/set-cookie?value=beta")

    await engine.actions.navigate(s1, f"{sandbox_url}/read-cookie")
    await engine.actions.navigate(s2, f"{sandbox_url}/read-cookie")

    r1 = await engine.actions.read_text(s1, LocatorSpec(strategy="test_id", value="cookie-val"))
    r2 = await engine.actions.read_text(s2, LocatorSpec(strategy="test_id", value="cookie-val"))
    assert "ztest_session=alpha" in r1.data["text"]
    assert "ztest_session=beta" not in r1.data["text"]
    assert "ztest_session=beta" in r2.data["text"]

    # Closing frees slot
    await engine.session_manager.close_session(s1.session_id, owner_id="alice")
    s3 = await engine.session_manager.create_session(owner_id="alice")
    assert s3.status == "active"
    await engine.session_manager.close_session(s2.session_id, owner_id="bob")
    await engine.session_manager.close_session(s3.session_id, owner_id="alice")


async def test_navigation_actions_observation_and_sensitive_redaction(
    engine: BrowserEngine, sandbox_url: str
) -> None:
    """Test navigation, form actions, dropdowns, checkboxes, observation, and sensitive redaction."""
    session = await engine.session_manager.create_session(owner_id="qa")

    nav = await engine.actions.navigate(session, sandbox_url)
    assert nav.status == "success"
    assert nav.data["title"] == "Z-Test Sandbox App"

    # Page observation + sensitive redaction
    obs = await engine.observer.observe(session)
    assert obs.title == "Z-Test Sandbox App"
    assert len(obs.headings) >= 2
    assert obs.text_truncated is True
    assert len(obs.visible_text) <= 300
    assert len(obs.buttons) >= 3
    assert len(obs.inputs) >= 2
    assert len(obs.dropdowns) == 1
    assert len(obs.checkboxes) == 1

    # Password value and hidden CSRF field must never appear in observation
    obs_json = obs.model_dump_json()
    assert "SuperSecretPassword123!" not in obs_json
    assert "hidden_csrf_secret_999" not in obs_json
    password_inputs = [i for i in obs.inputs if i.input_type == "password"]
    assert len(password_inputs) == 1
    assert password_inputs[0].value_redacted is True
    assert password_inputs[0].required is True

    # read_attribute must also redact password value
    pw_attr = await engine.actions.read_attribute(
        session, LocatorSpec(strategy="label", value="Password"), "value"
    )
    assert pw_attr.status == "success"
    assert pw_attr.data["value"] == "[REDACTED]"

    # Required-field validation & form interaction
    click_empty = await engine.actions.click(
        session, LocatorSpec(strategy="test_id", value="login-submit")
    )
    assert click_empty.status == "success"

    # Fill, clear, re-fill username by label & test_id
    await engine.actions.fill(
        session, LocatorSpec(strategy="label", value="Username"), "temp_user"
    )
    await engine.actions.clear(session, LocatorSpec(strategy="test_id", value="username-input"))
    await engine.actions.fill(
        session, LocatorSpec(strategy="placeholder", value="Enter username"), "qa_tester"
    )

    # Submit form and verify text
    await engine.actions.click(session, LocatorSpec(strategy="role", role="button", name="Sign In"))
    status_res = await engine.actions.read_text(session, LocatorSpec(strategy="css", value="#login-status"))
    assert status_res.data["text"] == "Signed in as qa_tester"

    # Dropdown selection, checkbox check/uncheck, keyboard press, visibility & enabled checks
    sel = await engine.actions.select_option(
        session, LocatorSpec(strategy="label", value="Environment"), "qa"
    )
    assert sel.status == "success"
    assert sel.data["selected"] == ["qa"]

    chk = await engine.actions.check(session, LocatorSpec(strategy="label", value="Accept Terms"))
    assert chk.data["checked"] is True
    unchk = await engine.actions.uncheck(
        session, LocatorSpec(strategy="label", value="Accept Terms")
    )
    assert unchk.data["checked"] is False

    vis = await engine.actions.is_visible(
        session, LocatorSpec(strategy="test_id", value="key-btn")
    )
    assert vis.data["visible"] is True

    dis = await engine.actions.is_enabled(
        session, LocatorSpec(strategy="text", value="Disabled Action")
    )
    assert dis.data["enabled"] is False

    await engine.actions.press_key(
        session, "Enter", locator=LocatorSpec(strategy="test_id", value="key-btn")
    )
    key_txt = await engine.actions.read_text(session, LocatorSpec(strategy="css", value="#key-status"))
    assert key_txt.data["text"] == "Pressed: Enter"

    # Scroll, navigate to next page, go_back, reload, get_title, get_url
    scroll_res = await engine.actions.scroll(session, scroll_y=300)
    assert scroll_res.status == "success"
    assert scroll_res.data["scroll_y"] > 0

    await engine.actions.click(session, LocatorSpec(strategy="test_id", value="next-link"))
    title_res = await engine.actions.get_title(session)
    assert title_res.data["title"] == "Z-Test Next Page"

    back_res = await engine.actions.go_back(session)
    assert back_res.data["navigated"] is True
    url_res = await engine.actions.get_url(session)
    assert url_res.data["url"].rstrip("/") == sandbox_url

    reload_res = await engine.actions.reload(session)
    assert reload_res.status == "success"


async def test_ambiguous_locator_and_stale_reference_handling(
    engine: BrowserEngine, sandbox_url: str
) -> None:
    """Ambiguous matches must fail loudly; stale element references must be rejected."""
    session = await engine.session_manager.create_session(owner_id="qa")
    await engine.actions.navigate(session, sandbox_url)

    # Duplicate buttons -> AMBIGUOUS_LOCATOR
    ambig = await engine.actions.click(
        session, LocatorSpec(strategy="text", value="Duplicate Action")
    )
    assert ambig.status == "error"
    assert ambig.error_code == "AMBIGUOUS_LOCATOR"
    assert ambig.data["match_count"] == 2
    assert len(ambig.data["candidates"]) == 2

    # Observe and verify ref_id works while DOM is intact
    obs = await engine.observer.observe(session)
    dynamic_el = next(b for b in obs.buttons if b.text == "Dynamic Target")

    # Dynamically remove the element without navigation -> ref_id becomes stale
    await engine.actions.click(
        session, LocatorSpec(strategy="test_id", value="remove-dynamic")
    )
    stale_dom = await engine.actions.click(
        session, LocatorSpec(strategy="ref_id", ref_id=dynamic_el.ref_id)
    )
    assert stale_dom.status == "error"
    assert stale_dom.error_code == "STALE_ELEMENT_REFERENCE"

    # Re-observe, then navigate away -> navigation_generation invalidates ref_id
    obs2 = await engine.observer.observe(session)
    next_link = next(l for l in obs2.links if l.text == "Next Page")
    await engine.actions.click(
        session, LocatorSpec(strategy="ref_id", ref_id=next_link.ref_id)
    )
    stale_nav = await engine.actions.click(
        session, LocatorSpec(strategy="ref_id", ref_id=obs2.buttons[0].ref_id)
    )
    assert stale_nav.status == "error"
    assert stale_nav.error_code == "STALE_ELEMENT_REFERENCE"


async def test_console_network_screenshots_and_timeouts(
    engine: BrowserEngine, sandbox_url: str, browser_settings: Settings
) -> None:
    """Verify console errors, network 4xx/5xx vs failed requests, screenshots, and action timeouts."""
    session = await engine.session_manager.create_session(owner_id="qa")
    await engine.actions.navigate(session, sandbox_url)

    # Trigger JS console warning/error + uncaught exception
    await engine.actions.click(session, LocatorSpec(strategy="test_id", value="trigger-js-error"))
    await asyncio.sleep(0.15)
    console_events = session.console_monitor.list_events()
    types = {e.event_type for e in console_events}
    assert {"console_warning", "console_error", "pageerror"}.issubset(types)
    joined_msgs = " ".join(e.message for e in console_events)
    assert "secret_jwt_value_123" not in joined_msgs
    assert "gsk_secretvalue12345" not in joined_msgs

    # Trigger HTTP 500/404 and network-level failure
    await engine.actions.click(session, LocatorSpec(strategy="test_id", value="trigger-http-error"))
    await engine.actions.click(session, LocatorSpec(strategy="test_id", value="trigger-net-fail"))
    await asyncio.sleep(0.25)
    net_events = session.network_monitor.list_events()
    http_errors = [e for e in net_events if e.event_type == "http_error"]
    req_fails = [e for e in net_events if e.event_type == "request_failed"]
    assert {e.status_code for e in http_errors} >= {404, 500}
    assert len(req_fails) >= 1

    # Screenshots: viewport, full_page, element
    vp = await engine.actions.capture_screenshot(session, screenshot_type="viewport")
    fp = await engine.actions.capture_screenshot(session, screenshot_type="full_page")
    el = await engine.actions.capture_screenshot(
        session,
        screenshot_type="element",
        locator=LocatorSpec(strategy="test_id", value="login-submit"),
    )
    for res in (vp, fp, el):
        assert res.status == "success"
        path, _meta = engine.screenshot_service.resolve_session_screenshot(
            session, res.data["screenshot_id"]
        )
        assert path.is_file()
        assert path.resolve().is_relative_to(browser_settings.storage_subdirs["screenshots"].resolve())

    # Delayed element wait succeeds; missing element times out cleanly
    await engine.actions.click(session, LocatorSpec(strategy="test_id", value="spawn-delayed"))
    wait_ok = await engine.actions.wait_for_element(
        session, LocatorSpec(strategy="test_id", value="delayed-banner"), timeout_ms=2000
    )
    assert wait_ok.status == "success"

    wait_timeout = await engine.actions.wait_for_element(
        session, LocatorSpec(strategy="test_id", value="never-exists"), timeout_ms=300
    )
    assert wait_timeout.status == "error"
    assert wait_timeout.error_code == "ACTION_TIMEOUT"


async def test_redirect_ssrf_popup_and_idle_cleanup(
    browser_settings: Settings, monkeypatch: pytest.MonkeyPatch, sandbox_url: str
) -> None:
    """Verify SSRF/redirect rejection, popup blocking, and automatic idle session expiration."""
    monkeypatch.setenv("BROWSER_SESSION_IDLE_TIMEOUT_SECONDS", "10")
    custom_settings = browser_settings.model_copy(
        update={"BROWSER_SESSION_IDLE_TIMEOUT_SECONDS": 10}
    )
    eng = BrowserEngine(custom_settings)
    await eng.startup()
    try:
        session = await eng.session_manager.create_session(owner_id="sec")

        # Invalid URL rejected
        bad_nav = await eng.actions.navigate(session, "http://169.254.169.254/latest/meta-data/")
        assert bad_nav.status == "error"
        assert bad_nav.error_code == "TARGET_NOT_AUTHORISED"

        # Blocked/unresolvable subresource aborts silently without breaking parent page load
        sub_nav = await eng.actions.navigate(session, f"{sandbox_url}/subresource-blocked")
        assert sub_nav.status == "success"
        assert session.last_security_violation is None

        # Redirect to metadata IP blocked
        await eng.actions.navigate(session, sandbox_url)
        redir_nav = await eng.actions.navigate(session, f"{sandbox_url}/redirect-metadata")
        await asyncio.sleep(0.1)
        assert redir_nav.status == "error" or session.last_security_violation is not None

        # Popup window closed automatically leaving only 1 page in context
        await eng.actions.navigate(session, sandbox_url)
        await eng.actions.click(session, LocatorSpec(strategy="test_id", value="popup-btn"))
        await asyncio.sleep(0.15)
        assert len(session.context.pages) == 1

        # Simulate idle expiration
        from datetime import timedelta

        session.last_activity_at = session.last_activity_at - timedelta(seconds=30)
        cleaned = await eng.session_manager.cleanup_expired_sessions()
        assert cleaned == 1
        with pytest.raises(SessionNotFoundError):
            eng.session_manager.get_session(session.session_id, owner_id="sec")
    finally:
        await eng.shutdown()


async def test_development_api_end_to_end(
    browser_settings: Settings, sandbox_url: str
) -> None:
    """Test /api/v1/dev/browser endpoints end-to-end with FastAPI lifespan."""
    app: FastAPI = create_app(settings_override=browser_settings)
    app.dependency_overrides[get_settings] = lambda: browser_settings

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Create session
            create_res = await client.post(
                "/api/v1/dev/browser/sessions",
                json={"owner_id": "api-tester"},
                headers={"X-Session-Owner": "api-tester"},
            )
            assert create_res.status_code == 201
            session_id = create_res.json()["session_id"]

            # Navigate
            nav_res = await client.post(
                f"/api/v1/dev/browser/sessions/{session_id}/navigate",
                json={"url": sandbox_url},
                headers={"X-Session-Owner": "api-tester"},
            )
            assert nav_res.status_code == 200
            assert nav_res.json()["status"] == "success"

            # Observe
            obs_res = await client.get(
                f"/api/v1/dev/browser/sessions/{session_id}/observe",
                headers={"X-Session-Owner": "api-tester"},
            )
            assert obs_res.status_code == 200
            assert obs_res.json()["title"] == "Z-Test Sandbox App"

            # Execute action
            act_res = await client.post(
                f"/api/v1/dev/browser/sessions/{session_id}/actions",
                json={
                    "action": "fill",
                    "locator": {"strategy": "label", "value": "Notes"},
                    "value": "Module 2 API test",
                },
                headers={"X-Session-Owner": "api-tester"},
            )
            assert act_res.status_code == 200
            assert act_res.json()["status"] == "success"

            # Capture and download screenshot
            ss_res = await client.post(
                f"/api/v1/dev/browser/sessions/{session_id}/screenshots",
                json={"screenshot_type": "viewport"},
                headers={"X-Session-Owner": "api-tester"},
            )
            assert ss_res.status_code == 200
            ss_id = ss_res.json()["screenshot_id"]

            img_res = await client.get(
                f"/api/v1/dev/browser/sessions/{session_id}/screenshots/{ss_id}",
                headers={"X-Session-Owner": "api-tester"},
            )
            assert img_res.status_code == 200
            assert img_res.headers["content-type"] == "image/png"

            # Console & network endpoints
            con_res = await client.get(
                f"/api/v1/dev/browser/sessions/{session_id}/console",
                headers={"X-Session-Owner": "api-tester"},
            )
            net_res = await client.get(
                f"/api/v1/dev/browser/sessions/{session_id}/network",
                headers={"X-Session-Owner": "api-tester"},
            )
            assert con_res.status_code == 200
            assert net_res.status_code == 200

            # Ownership rejection on wrong owner
            forbidden_res = await client.get(
                f"/api/v1/dev/browser/sessions/{session_id}/observe",
                headers={"X-Session-Owner": "intruder"},
            )
            assert forbidden_res.status_code == 403

            # Close session
            del_res = await client.delete(
                f"/api/v1/dev/browser/sessions/{session_id}",
                headers={"X-Session-Owner": "api-tester"},
            )
            assert del_res.status_code == 200
            assert del_res.json()["status"] == "closed"
