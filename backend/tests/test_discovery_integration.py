"""End-to-end Module 3 Playwright + SQLite + FastAPI discovery integration tests."""

import asyncio
from collections.abc import Iterator
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings, get_settings
from app.core.storage import ensure_storage_directories
from app.database.base import Base
from app.database.session import dispose_engine, get_engine
from app.main import create_app
from tests.fixtures.discovery_site_server import SiteTracker, run_discovery_test_site


@pytest.fixture(scope="module")
def discovery_site() -> Iterator[tuple[str, SiteTracker]]:
    """Run controlled multi-page local HTTP test site."""
    with run_discovery_test_site() as site_info:
        yield site_info


@pytest.fixture
def discovery_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    discovery_site: tuple[str, SiteTracker],
) -> Settings:
    """Create isolated SQLite + discovery settings allowing only the local test site origin."""
    base_url, _tracker = discovery_site
    db_path = tmp_path / "discovery_integration.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{base_url}"]')
    monkeypatch.setenv("DISCOVERY_MAX_PAGES", "20")
    monkeypatch.setenv("DISCOVERY_MAX_DEPTH", "3")
    monkeypatch.setenv("DISCOVERY_MAX_DURATION_SECONDS", "60")
    monkeypatch.setenv("DISCOVERY_MAX_ELEMENTS_PER_PAGE", "100")
    monkeypatch.setenv("DISCOVERY_MAX_TEXT_LENGTH", "3000")
    monkeypatch.setenv("DISCOVERY_ALLOW_EXTERNAL_LINKS", "false")
    monkeypatch.setenv("DISCOVERY_ALLOW_FORM_SUBMISSION", "false")

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


async def _wait_for_terminal_run(client: AsyncClient, run_id: str, timeout_s: float = 25.0) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        res = await client.get(f"/api/v1/discovery/runs/{run_id}")
        assert res.status_code == 200
        data = res.json()
        if data["status"] in {"completed", "partially_completed", "failed", "cancelled"}:
            return data
        await asyncio.sleep(0.15)
    raise AssertionError(f"Discovery run {run_id} did not finish within {timeout_s}s")


async def test_full_discovery_bfs_dom_forms_workflows_and_security(
    discovery_settings: Settings,
    discovery_site: tuple[str, SiteTracker],
) -> None:
    """Verify full BFS crawl, DOM/form/workflow extraction, deduplication, and safety invariants."""
    base_url, tracker = discovery_site
    tracker.form_submissions = 0
    tracker.destructive_hits.clear()

    app: FastAPI = create_app(settings_override=discovery_settings)
    app.dependency_overrides[get_settings] = lambda: discovery_settings

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Start discovery run (non-blocking 202)
            start_res = await client.post(
                "/api/v1/discovery/runs",
                json={
                    "target_url": base_url,
                    "application_name": "Z-Test Demo App",
                    "description": "Controlled integration test app",
                },
            )
            assert start_res.status_code == 202
            run_id = start_res.json()["id"]

            # 2. Poll progress & wait for completion
            prog_res = await client.get(f"/api/v1/discovery/runs/{run_id}/progress")
            assert prog_res.status_code == 200

            final_run = await _wait_for_terminal_run(client, run_id)
            assert final_run["status"] in {"completed", "partially_completed"}
            assert final_run["pages_visited"] >= 7

            # 3. Verify zero form submissions & zero destructive route hits
            assert tracker.form_submissions == 0
            assert tracker.destructive_hits == []

            # 4. Retrieve full Application Map
            map_res = await client.get(f"/api/v1/discovery/runs/{run_id}/map")
            assert map_res.status_code == 200
            app_map = map_res.json()
            map_text = map_res.text

            # Sensitive credentials/hidden tokens must NEVER appear in map
            assert "SecretPass999!" not in map_text
            assert "HiddenSecretCSRF_XYZ" not in map_text
            assert "<html" not in map_text.lower()

            categories = {p["category"] for p in app_map["pages"]}
            assert {"dashboard", "login", "registration", "listing", "settings", "reports", "error_page"}.issubset(
                categories
            )

            # Verify duplicate structure detection between /items/1 and /items/2
            dup_pages = [p for p in app_map["pages"] if p["duplicate_of_page_id"] is not None]
            assert len(dup_pages) >= 1

            # Verify skipped destructive, download, and external edges
            edge_statuses = {e["status"] for e in app_map["navigation_relationships"]}
            assert "skipped_destructive" in edge_statuses
            assert "skipped_download" in edge_statuses
            assert "skipped_external" in edge_statuses

            # 5. Verify forms (native login + JS-driven registration) & constraints
            forms_res = await client.get(f"/api/v1/discovery/runs/{run_id}/forms")
            assert forms_res.status_code == 200
            forms = forms_res.json()
            purposes = {f["inferred_purpose"] for f in forms}
            assert {"login", "registration", "search", "settings"}.issubset(purposes)

            reg_form = next(f for f in forms if f["inferred_purpose"] == "registration")
            assert reg_form["is_native_form"] is False
            email_field = next(fld for fld in reg_form["fields"] if fld["name"] == "email")
            assert email_field["required"] is True
            assert "email_format_inferred_from_label" in email_field["inferred_constraints"]

            # 6. Verify workflows detected without execution
            wf_res = await client.get(f"/api/v1/discovery/runs/{run_id}/workflows")
            assert wf_res.status_code == 200
            wf_types = {w["workflow_type"] for w in wf_res.json()}
            assert {"login", "search", "navigation", "pagination"}.issubset(wf_types)

            # 7. Verify page list, page detail, filtering, and run listing endpoints
            pages_res = await client.get(f"/api/v1/discovery/runs/{run_id}/pages")
            assert pages_res.status_code == 200
            first_page_id = pages_res.json()[0]["id"]

            detail_res = await client.get(
                f"/api/v1/discovery/runs/{run_id}/pages/{first_page_id}"
            )
            assert detail_res.status_code == 200
            assert "elements" in detail_res.json()

            filtered_map = await client.get(
                f"/api/v1/discovery/runs/{run_id}/map",
                params={"category": "login"},
            )
            assert filtered_map.status_code == 200
            assert all(p["category"] == "login" for p in filtered_map.json()["pages"])

            runs_list = await client.get("/api/v1/discovery/runs")
            assert runs_list.status_code == 200
            assert any(r["id"] == run_id for r in runs_list.json())

    dispose_engine()
    get_settings.cache_clear()


async def test_crawl_limits_and_cancellation(
    discovery_settings: Settings,
    discovery_site: tuple[str, SiteTracker],
) -> None:
    """Verify max_pages, max_depth bounds, unauthorised URL rejection, and run cancellation."""
    base_url, _tracker = discovery_site
    app: FastAPI = create_app(settings_override=discovery_settings)
    app.dependency_overrides[get_settings] = lambda: discovery_settings

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # SSRF / unauthorised target rejected before starting
            bad_res = await client.post(
                "/api/v1/discovery/runs",
                json={"target_url": "http://169.254.169.254/latest/meta-data/"},
            )
            assert bad_res.status_code == 403

            # Page limit max_pages=2 & max_depth=1
            limited_res = await client.post(
                "/api/v1/discovery/runs",
                json={"target_url": base_url, "max_pages": 2, "max_depth": 1},
            )
            assert limited_res.status_code == 202
            limited_id = limited_res.json()["id"]
            limited_done = await _wait_for_terminal_run(client, limited_id)
            assert limited_done["status"] == "partially_completed"
            assert limited_done["pages_visited"] == 2
            assert any("max page count" in lim.lower() for lim in limited_done["coverage_limitations"])

            # Cancel an active run cleanly
            cancel_start = await client.post(
                "/api/v1/discovery/runs",
                json={"target_url": base_url, "max_pages": 20, "max_depth": 3},
            )
            assert cancel_start.status_code == 202
            cancel_id = cancel_start.json()["id"]

            cancel_res = await client.post(f"/api/v1/discovery/runs/{cancel_id}/cancel")
            # If it finished ultra-fast before cancel arrived, handle both cleanly; otherwise cancelled
            if cancel_res.status_code == 200:
                cancelled_done = await _wait_for_terminal_run(client, cancel_id)
                assert cancelled_done["status"] in {"cancelled", "completed", "partially_completed"}

    dispose_engine()
    get_settings.cache_clear()


async def test_deterministic_depth_zero_and_cancellation(
    discovery_settings: Settings,
    discovery_site: tuple[str, SiteTracker],
) -> None:
    """Deterministically verify max_depth=0 stops at root and cancel_event aborts mid-crawl."""
    import asyncio
    from app.browser.engine import BrowserEngine
    from app.discovery.crawler import BoundedBFSCrawler

    base_url, _tracker = discovery_site
    engine = BrowserEngine(discovery_settings)
    await engine.startup()
    try:
        crawler = BoundedBFSCrawler(engine, discovery_settings)

        # max_depth=0 should visit only the start page
        depth0 = await crawler.crawl(
            target_url=base_url,
            max_pages=10,
            max_depth=0,
            max_duration_seconds=30,
            cancel_event=asyncio.Event(),
        )
        assert len(depth0.pages) == 1
        assert depth0.status == "partially_completed"
        assert any("max crawl depth (0)" in lim.lower() for lim in depth0.limitations)

        # Cancel immediately after first page is captured
        cancel_ev = asyncio.Event()

        async def _cancel_on_first(_rec, _prog) -> None:
            cancel_ev.set()

        cancelled_outcome = await crawler.crawl(
            target_url=base_url,
            max_pages=10,
            max_depth=3,
            max_duration_seconds=30,
            cancel_event=cancel_ev,
            on_page_captured=_cancel_on_first,
        )
        assert cancelled_outcome.status == "cancelled"
        assert len(cancelled_outcome.pages) == 1
    finally:
        await engine.shutdown()
        dispose_engine()
        get_settings.cache_clear()
