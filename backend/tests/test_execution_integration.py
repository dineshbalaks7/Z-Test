"""End-to-end Module 3 discovery -> Module 4 planning -> Module 5 LangGraph + Playwright integration tests."""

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
from app.services.planning_service import PlanningCoordinator
from tests.fixtures.discovery_site_server import SiteTracker, run_discovery_test_site
from tests.test_planning_integration import (
    _build_scripted_mock_provider,
    _wait_for_discovery,
    _wait_for_plan,
)


@pytest.fixture(scope="module")
def exec_site() -> Iterator[tuple[str, SiteTracker]]:
    """Run controlled multi-page local HTTP site for Module 5 Playwright orchestration tests."""
    with run_discovery_test_site() as site:
        yield site


@pytest.fixture
def exec_integration_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exec_site: tuple[str, SiteTracker],
) -> Settings:
    """Create isolated SQLite + checkpoint + Playwright settings for Module 5 integration tests."""
    base_url, _ = exec_site
    db_path = tmp_path / "exec_integration.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{base_url}"]')
    monkeypatch.setenv("DISCOVERY_MAX_PAGES", "10")
    monkeypatch.setenv("DISCOVERY_MAX_DEPTH", "2")
    monkeypatch.setenv("PLANNING_MAX_LLM_CALLS", "5")
    monkeypatch.setenv("PLANNING_MAX_TEST_CASES", "25")
    monkeypatch.setenv("PLANNING_CACHE_ENABLED", "true")
    monkeypatch.setenv("PLANNING_REQUIRE_APPROVAL", "true")
    monkeypatch.setenv("AGENT_MAX_STEPS", "50")
    monkeypatch.setenv("AGENT_MAX_RETRIES", "2")
    monkeypatch.setenv("AGENT_MAX_EXECUTION_SECONDS", "120")
    monkeypatch.setenv("AGENT_MAX_CONCURRENT_EXECUTIONS", "1")
    monkeypatch.setenv("AGENT_CHECKPOINT_ENABLED", "true")

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


async def _wait_for_execution(
    client: AsyncClient,
    execution_id: str,
    *,
    owner_id: str,
    target_statuses: set[str] | None = None,
) -> dict:
    done_set = target_statuses or {
        "completed",
        "failed",
        "cancelled",
        "interrupted",
        "awaiting_approval",
    }
    for _ in range(150):
        res = await client.get(
            f"/api/v1/executions/{execution_id}",
            headers={"X-Execution-Owner": owner_id},
        )
        assert res.status_code == 200
        data = res.json()
        if data["status"] in done_set:
            return data
        await asyncio.sleep(0.15)
    raise AssertionError(f"Execution {execution_id} did not reach {done_set} in time.")


@pytest.mark.asyncio
async def test_end_to_end_discovery_planning_approval_and_playwright_execution(
    exec_integration_settings: Settings,
    exec_site: tuple[str, SiteTracker],
) -> None:
    """Exercise full pipeline via HTTP API with real Playwright browser execution and HITL approval."""
    base_url, _ = exec_site
    app: FastAPI = create_app(settings_override=exec_integration_settings)
    app.dependency_overrides[get_settings] = lambda: exec_integration_settings
    app.state.planning_coordinator = PlanningCoordinator(
        exec_integration_settings,
        llm_provider=_build_scripted_mock_provider(),
    )

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Discover local test application (Module 3)
            disc_res = await client.post(
                "/api/v1/discovery/runs",
                json={
                    "target_url": base_url,
                    "application_name": "E2E Module 5 App",
                    "max_pages": 10,
                    "max_depth": 2,
                },
            )
            assert disc_res.status_code == 202
            run_id = disc_res.json()["id"]
            disc_done = await _wait_for_discovery(client, run_id)
            assert disc_done["status"] in {"completed", "partially_completed"}

            # 2. Generate and approve test plan (Module 4)
            plan_res = await client.post(
                "/api/v1/planning/plans",
                json={
                    "discovery_run_id": run_id,
                    "requirements_text": "Verify the login page loads and accepts test credentials.",
                    "plan_name": "E2E Login Plan",
                    "owner_id": "qa_lead",
                },
            )
            assert plan_res.status_code == 202
            plan_id = plan_res.json()["id"]

            # Unapproved execution must fail cleanly before approval
            unapproved_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": "qa_lead"},
                json={"test_plan_id": plan_id, "owner_id": "qa_lead"},
            )
            assert unapproved_res.status_code in {400, 409, 422}

            plan_done = await _wait_for_plan(client, plan_id)
            assert plan_done["status"] == "pending_review"

            approve_res = await client.post(
                f"/api/v1/planning/plans/{plan_id}/approve",
                json={"reviewer": "qa_lead", "comment": "Approved for Playwright execution"},
            )
            assert approve_res.status_code == 200
            assert approve_res.json()["status"] == "approved"

            # 3. Start Module 5 LangGraph execution with real Playwright browser
            exec_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": "qa_lead"},
                json={
                    "test_plan_id": plan_id,
                    "owner_id": "qa_lead",
                    "require_step_approval_for_high_risk": True,
                    "test_account_credentials": {"qa_user_password": "TestSecretPassword123"},
                },
            )
            assert exec_res.status_code == 202
            execution_id = exec_res.json()["id"]

            first_stop = await _wait_for_execution(client, execution_id, owner_id="qa_lead")

            # If any test case was classified high/restricted risk, handle HITL approval pause via API
            guard = 0
            while first_stop["status"] == "awaiting_approval" and guard < 10:
                guard += 1
                approvals_res = await client.get(
                    f"/api/v1/executions/{execution_id}/approvals",
                    headers={"X-Execution-Owner": "qa_lead"},
                    params={"status": "pending"},
                )
                assert approvals_res.status_code == 200
                pending = approvals_res.json()
                assert len(pending) >= 1
                dec_res = await client.post(
                    f"/api/v1/executions/{execution_id}/approvals/{pending[0]['id']}/decide",
                    headers={"X-Execution-Owner": "qa_lead"},
                    json={"decision": "approved", "reviewer": "qa_lead"},
                )
                assert dec_res.status_code == 200
                res_res = await client.post(
                    f"/api/v1/executions/{execution_id}/resume",
                    headers={"X-Execution-Owner": "qa_lead"},
                    json={"reviewer": "qa_lead"},
                )
                assert res_res.status_code == 202
                first_stop = await _wait_for_execution(client, execution_id, owner_id="qa_lead")

            assert first_stop["status"] == "completed"
            assert first_stop["total_test_cases"] >= 1
            assert first_stop["completed_test_cases"] == first_stop["total_test_cases"]
            assert first_stop["llm_calls_used"] == 0
            assert first_stop["llm_tokens_used"] == 0
            assert first_stop["browser_session_id"] is None

            # 4. Verify progress, cases, steps, events, history, and ownership
            prog_res = await client.get(
                f"/api/v1/executions/{execution_id}/progress",
                headers={"X-Execution-Owner": "qa_lead"},
            )
            assert prog_res.status_code == 200
            assert prog_res.json()["checkpoint_available"] is True

            cases_res = await client.get(
                f"/api/v1/executions/{execution_id}/cases",
                headers={"X-Execution-Owner": "qa_lead"},
            )
            assert cases_res.status_code == 200
            assert len(cases_res.json()) == first_stop["total_test_cases"]
            # At least our deterministic/login cases should pass against Playwright
            assert first_stop["passed_count"] >= 1

            steps_res = await client.get(
                f"/api/v1/executions/{execution_id}/steps",
                headers={"X-Execution-Owner": "qa_lead"},
            )
            assert steps_res.status_code == 200
            assert len(steps_res.json()) >= 1
            assert "TestSecretPassword123" not in steps_res.text

            events_res = await client.get(
                f"/api/v1/executions/{execution_id}/events",
                headers={"X-Execution-Owner": "qa_lead"},
            )
            assert events_res.status_code == 200
            event_types = {e["event_type"] for e in events_res.json()}
            assert {"execution_started", "browser_session_created", "execution_completed"}.issubset(
                event_types
            )

            # History endpoint & cross-owner isolation
            list_res = await client.get(
                "/api/v1/executions",
                headers={"X-Execution-Owner": "qa_lead"},
                params={"test_plan_id": plan_id},
            )
            assert list_res.status_code == 200
            assert len(list_res.json()) == 1

            forbidden_res = await client.get(
                f"/api/v1/executions/{execution_id}",
                headers={"X-Execution-Owner": "other_user"},
            )
            assert forbidden_res.status_code == 403
