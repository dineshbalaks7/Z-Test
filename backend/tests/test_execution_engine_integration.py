"""End-to-end Module 6 Playwright execution, assertion, evidence, cleanup, isolation, and metrics integration tests."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
import uuid

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings, get_settings
from app.core.storage import ensure_storage_directories
from app.database.base import Base
from app.database.session import SessionLocal, dispose_engine, get_engine
from app.main import create_app
from app.models.application import Application
from app.models.discovery import DiscoveryRun
from app.models.planning import TestPlan as TestPlanModel, TestPlanVersion as TestPlanVersionModel
from tests.fixtures.execution_site_server import run_execution_test_site


@pytest.fixture(scope="module")
def mod6_site_url() -> Iterator[str]:
    """Run controlled multi-route Module 6 test website on localhost."""
    with run_execution_test_site() as url:
        yield url


@pytest.fixture
def mod6_integration_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mod6_site_url: str,
) -> Settings:
    """Create isolated SQLite + storage + Playwright settings for Module 6 E2E tests."""
    db_path = tmp_path / "exec_mod6_int.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{mod6_site_url}"]')
    monkeypatch.setenv("AGENT_MAX_STEPS", "50")
    monkeypatch.setenv("AGENT_MAX_RETRIES", "1")
    monkeypatch.setenv("AGENT_MAX_EXECUTION_SECONDS", "120")
    monkeypatch.setenv("AGENT_MAX_CONCURRENT_EXECUTIONS", "1")
    monkeypatch.setenv("AGENT_CHECKPOINT_ENABLED", "true")
    monkeypatch.setenv("EXECUTION_ISOLATION_MODE", "per_test")
    monkeypatch.setenv("EXECUTION_CAPTURE_FAILURE_SCREENSHOT", "true")
    monkeypatch.setenv("EXECUTION_CAPTURE_SUCCESS_SCREENSHOT", "false")
    monkeypatch.setenv("EXECUTION_CLEANUP_ENABLED", "true")
    monkeypatch.setenv("ASSERTION_DEFAULT_TIMEOUT_MS", "2000")

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


async def _wait_exec(client: AsyncClient, exec_id: str, owner_id: str) -> dict:
    for _ in range(150):
        res = await client.get(
            f"/api/v1/executions/{exec_id}",
            headers={"X-Execution-Owner": owner_id},
        )
        assert res.status_code == 200
        data = res.json()
        if data["status"] in {"completed", "failed", "cancelled", "interrupted"}:
            return data
        await asyncio.sleep(0.1)
    raise AssertionError("Module 6 execution did not complete in time.")


def _seed_mod6_approved_plan(base_url: str, owner_id: str) -> str:
    app_id = uuid.uuid4().hex
    disc_id = uuid.uuid4().hex
    plan_id = uuid.uuid4().hex
    ver_id = uuid.uuid4().hex

    cases = [
        # Case 1: Positive form submission -> HTTP 201 + reload persistence + approved cleanup
        {
            "id": "tc_create_persist",
            "title": "Create item, verify HTTP 201, reload table persistence, and run approved cleanup",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/form"},
                {"step_order": 2, "action": "fill", "locator": {"strategy": "test_id", "value": "email-input"}, "input_value": "qa@example.com"},
                {"step_order": 3, "action": "fill", "locator": {"strategy": "test_id", "value": "qty-input"}, "input_value": "3"},
                {"step_order": 4, "action": "fill", "locator": {"strategy": "test_id", "value": "item-name-input"}, "input_value": "Gamma Bolt"},
                {"step_order": 5, "action": "select_option", "locator": {"strategy": "test_id", "value": "env-select"}, "input_value": "qa"},
                {"step_order": 6, "action": "check", "locator": {"strategy": "test_id", "value": "agree-checkbox"}},
                {"step_order": 7, "action": "click", "locator": {"strategy": "test_id", "value": "submit-btn"}},
                {"step_order": 8, "action": "wait_for_element", "locator": {"strategy": "text", "value": "Created: Gamma Bolt"}},
            ],
            "assertions": [
                {"id": "a_dropdown", "assertion_type": "dropdown_selection", "locator": {"strategy": "test_id", "value": "env-select"}, "expected_value": "qa"},
                {"id": "a_chk", "assertion_type": "checkbox_state", "locator": {"strategy": "test_id", "value": "agree-checkbox"}, "expected_value": True},
                {"id": "a_http_201", "assertion_type": "http_status", "expected_method": "POST", "expected_endpoint": "/api/items", "expected_status": 201, "validation_layer": "network"},
                {"id": "a_url", "assertion_type": "navigation_completed", "expected_value": "/form"},
            ],
            "cleanup_steps": [
                {"step_order": 1, "action": "click", "description": "Delete test-created Gamma Bolt", "locator": {"strategy": "test_id", "value": "cleanup-last-btn"}, "approved": True},
            ],
        },
        # Case 2: Negative form test -> expected HTTP 400 + native required validity + custom server message
        {
            "id": "tc_neg_400",
            "title": "Empty form submit returns expected HTTP 400 and validation states",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/form"},
                {"step_order": 2, "action": "click", "locator": {"strategy": "test_id", "value": "submit-btn"}},
                {"step_order": 3, "action": "wait_for_element", "locator": {"strategy": "text", "value": "Validation failed"}},
            ],
            "assertions": [
                {"id": "a_req", "assertion_type": "required_field_invalid", "locator": {"strategy": "test_id", "value": "email-input"}},
                {"id": "a_msg", "assertion_type": "validation_message", "locator": {"strategy": "test_id", "value": "email-input"}, "expected_value": "Email and Item Name are required."},
                {"id": "a_400", "assertion_type": "http_status", "expected_method": "POST", "expected_endpoint": "/api/items/invalid", "expected_status": 400, "ignore_url_patterns": ["/api/heartbeat"]},
                {"id": "a_no_cleanup_post", "assertion_type": "http_request_absent", "expected_method": "POST", "expected_endpoint": "/api/cleanup-last"},
            ],
        },
        # Case 3: Per-test isolation & dynamic loading check + table record persistence after reload
        {
            "id": "tc_iso_and_table",
            "title": "Verify fresh per-test browser isolation and table record visibility",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/items"},
            ],
            "assertions": [
                # First visit per isolated context always sees Isolation=clean
                {"id": "a_iso", "assertion_type": "visible_text", "locator": {"strategy": "test_id", "value": "storage-marker"}, "expected_value": "Isolation=clean"},
                {"id": "a_heading", "assertion_type": "table_heading", "expected_value": "Name"},
                {"id": "a_col", "assertion_type": "table_column_value", "column_name": "Status", "row_text": "Alpha Widget", "expected_value": "Active"},
                {"id": "a_reload", "assertion_type": "record_visible_after_reload", "expected_value": "Alpha Widget"},
            ],
        },
        # Case 4: Intentionally failing test capturing failure screenshot + console error detection
        {
            "id": "tc_console_bug_fail",
            "title": "Console error detection fails and captures failure screenshot evidence",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/js-error"},
            ],
            "assertions": [
                {"id": "a_no_js_err", "assertion_type": "no_console_errors", "critical": True},
            ],
        },
        # Case 5: Ambiguous locator assertion must classify as automation_error, NOT failed
        {
            "id": "tc_ambig_auto_err",
            "title": "Ambiguous locator assertion classifies as automation_error",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/form"},
            ],
            "assertions": [
                {"id": "a_ambig", "assertion_type": "element_visible", "locator": {"strategy": "text", "value": "Duplicate Action"}},
            ],
        },
        # Case 6: Precondition missing secret vault ref -> blocked
        {
            "id": "tc_blocked_precond",
            "title": "Missing required credential blocks test case before step execution",
            "risk_level": "low",
            "preconditions": [
                {
                    "id": "pre_auth",
                    "precondition_type": "authenticated_test_account",
                    "description": "Requires missing vault secret",
                    "test_data_ref": "secret://missing_api_token",
                }
            ],
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/items"},
            ],
            "assertions": [
                {"id": "a_never", "assertion_type": "expected_title", "expected_value": "Items"},
            ],
        },
    ]

    with SessionLocal() as db:
        app_row = Application(id=app_id, name="Mod6 E2E App", base_url=base_url, origin=base_url)
        db.add(app_row)
        db.flush()
        disc_row = DiscoveryRun(
            id=disc_id,
            application_id=app_id,
            status="completed",
            target_url=base_url,
            max_pages=10,
            max_depth=2,
            max_duration_seconds=300,
        )
        db.add(disc_row)
        db.flush()
        plan_row = TestPlanModel(
            id=plan_id,
            application_id=app_id,
            discovery_run_id=disc_id,
            owner_id=owner_id,
            name="Module 6 Comprehensive Suite",
            status="approved",
            requirements_text="Verify form, negative HTTP 400, tables, isolation, console errors, and cleanup.",
            approved_version_number=1,
        )
        db.add(plan_row)
        db.flush()
        ver_row = TestPlanVersionModel(
            id=ver_id,
            test_plan_id=plan_id,
            version_number=1,
            is_immutable=True,
            snapshot_json={
                "test_plan_id": plan_id,
                "application_id": app_id,
                "discovery_run_id": disc_id,
                "base_url": base_url,
                "version_number": 1,
                "test_cases": cases,
            },
            approved_by=owner_id,
        )
        db.add(ver_row)
        db.commit()
    return plan_id


@pytest.mark.asyncio
async def test_module6_playwright_execution_assertions_evidence_cleanup_and_metrics(
    mod6_integration_settings: Settings,
    mod6_site_url: str,
) -> None:
    """Exercise full Module 6 engine via FastAPI HTTP API against real Playwright browser."""
    plan_id = _seed_mod6_approved_plan(mod6_site_url, owner_id="mod6_qa")
    app: FastAPI = create_app(settings_override=mod6_integration_settings)
    app.dependency_overrides[get_settings] = lambda: mod6_integration_settings

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            start_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": "mod6_qa"},
                json={"test_plan_id": plan_id, "owner_id": "mod6_qa"},
            )
            assert start_res.status_code == 202
            exec_id = start_res.json()["id"]

            done = await _wait_exec(client, exec_id, owner_id="mod6_qa")
            assert done["status"] == "completed"
            assert done["total_test_cases"] == 6
            assert done["passed_count"] == 3  # tc_create_persist, tc_neg_400, tc_iso_and_table
            assert done["failed_count"] == 1  # tc_console_bug_fail
            assert done["automation_error_count"] == 1  # tc_ambig_auto_err
            assert done["blocked_count"] == 1  # tc_blocked_precond
            assert done["llm_calls_used"] == 0
            assert done["llm_tokens_used"] == 0

            # Verify detailed case outcomes, cleanup, and failure screenshot evidence
            cases_res = await client.get(
                f"/api/v1/executions/{exec_id}/cases",
                headers={"X-Execution-Owner": "mod6_qa"},
            )
            assert cases_res.status_code == 200
            by_tc = {c["test_case_id"]: c for c in cases_res.json()}

            assert by_tc["tc_create_persist"]["outcome"] == "passed"
            assert len(by_tc["tc_create_persist"]["cleanup_results"]) == 1
            assert by_tc["tc_create_persist"]["cleanup_results"][0]["status"] == "passed"

            assert by_tc["tc_console_bug_fail"]["outcome"] == "failed"
            fail_shots = by_tc["tc_console_bug_fail"]["evidence_refs"].get("screenshots", [])
            assert len(fail_shots) >= 1
            shot_file = mod6_integration_settings.storage_subdirs["screenshots"] / fail_shots[0]["filename"]
            assert shot_file.is_file()

            assert by_tc["tc_ambig_auto_err"]["outcome"] == "automation_error"
            assert by_tc["tc_blocked_precond"]["outcome"] == "blocked"
            assert len(by_tc["tc_blocked_precond"]["precondition_results"]) >= 1

            # Verify /assertions endpoint (normalised rows without duplicates)
            asserts_res = await client.get(
                f"/api/v1/executions/{exec_id}/assertions",
                headers={"X-Execution-Owner": "mod6_qa"},
            )
            assert asserts_res.status_code == 200
            assert_rows = asserts_res.json()
            assert len(assert_rows) >= 10
            assert any(r["assertion_type"] == "http_status" and r["status"] == "passed" for r in assert_rows)

            # Verify /metrics endpoint & formulas
            metrics_res = await client.get(
                f"/api/v1/executions/{exec_id}/metrics",
                headers={"X-Execution-Owner": "mod6_qa"},
            )
            assert metrics_res.status_code == 200
            m = metrics_res.json()
            assert m["total_planned_tests"] == 6
            assert m["passed_tests"] == 3
            assert m["failed_tests"] == 1
            assert m["pass_rate_among_evaluated_tests"] == 0.75
            assert m["total_execution_duration_ms"] > 0

            # Verify /failures endpoint
            failures_res = await client.get(
                f"/api/v1/executions/{exec_id}/failures",
                headers={"X-Execution-Owner": "mod6_qa"},
            )
            assert failures_res.status_code == 200
            cats = {f["category"] for f in failures_res.json()}
            assert {"assertion_failure", "ambiguous_locator", "precondition_failure"}.issubset(cats)

            # Verify ownership enforcement on new Module 6 endpoints
            for suffix in ("assertions", "metrics", "failures"):
                denied = await client.get(
                    f"/api/v1/executions/{exec_id}/{suffix}",
                    headers={"X-Execution-Owner": "intruder"},
                )
                assert denied.status_code == 403
