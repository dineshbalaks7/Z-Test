"""End-to-end Playwright + LangGraph integration tests for Module 10 AI-Powered RCA (0 Groq tokens)."""

import asyncio
from collections.abc import Iterator
import json
from pathlib import Path
import uuid

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings, get_settings
from app.core.storage import ensure_storage_directories
from app.database.base import Base
from app.database.session import SessionLocal, dispose_engine, get_engine
from app.llm.mock_provider import MockLLMProvider
from app.llm.service import LLMService
from app.main import create_app
from app.models.application import Application
from app.models.discovery import DiscoveryRun
from app.models.execution import TestCaseExecution as TestCaseExecutionModel
from app.models.planning import TestPlan as TestPlanModel, TestPlanVersion as TestPlanVersionModel
from app.rca import RCAService
from tests.fixtures.evidence_site_server import EvidenceSiteState, run_evidence_test_site


@pytest.fixture(scope="module")
def rca_site() -> Iterator[tuple[str, EvidenceSiteState]]:
    with run_evidence_test_site() as site:
        yield site


@pytest.fixture
def mod10_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rca_site: tuple[str, EvidenceSiteState],
) -> Settings:
    base_url, _ = rca_site
    db_path = tmp_path / "mod10_int.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{base_url}"]')
    monkeypatch.setenv("BROWSER_ACTION_TIMEOUT_MS", "2500")
    monkeypatch.setenv("AGENT_MAX_STEPS", "60")
    monkeypatch.setenv("AGENT_MAX_RETRIES", "1")
    monkeypatch.setenv("AGENT_MAX_LLM_CALLS", "10")
    monkeypatch.setenv("AGENT_MAX_EXECUTION_SECONDS", "120")
    monkeypatch.setenv("AGENT_MAX_CONCURRENT_EXECUTIONS", "1")
    monkeypatch.setenv("EXECUTION_ISOLATION_MODE", "shared_session")
    monkeypatch.setenv("EVIDENCE_ENABLED", "true")
    monkeypatch.setenv("EVIDENCE_SCREENSHOT_MODE", "failures_and_healing")
    monkeypatch.setenv("EVIDENCE_SCREENSHOT_MASK_SENSITIVE", "true")
    monkeypatch.setenv("EVIDENCE_VIDEO_ENABLED", "false")
    monkeypatch.setenv("EVIDENCE_TRACE_ENABLED", "false")
    monkeypatch.setenv("HEALING_ENABLED", "false")
    monkeypatch.setenv("ASSERTION_DEFAULT_TIMEOUT_MS", "1500")
    monkeypatch.setenv("RCA_ENABLED", "true")
    monkeypatch.setenv("RCA_RULE_ENGINE_ENABLED", "true")
    monkeypatch.setenv("RCA_LLM_ENABLED", "true")
    monkeypatch.setenv("RCA_MAX_LLM_CALLS_PER_FAILURE", "1")
    monkeypatch.setenv("RCA_MAX_LLM_CALLS_PER_EXECUTION", "5")
    monkeypatch.setenv("RCA_CACHE_ENABLED", "true")
    monkeypatch.setenv("RCA_DUPLICATE_DETECTION_ENABLED", "true")
    monkeypatch.setenv("RCA_HUMAN_REVIEW_ENABLED", "true")

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


async def _wait_exec(client: AsyncClient, exec_id: str, owner_id: str) -> dict:
    terminal = {"completed", "failed", "cancelled", "interrupted"}
    for _ in range(180):
        res = await client.get(
            f"/api/v1/executions/{exec_id}",
            headers={"X-Execution-Owner": owner_id},
        )
        assert res.status_code == 200
        data = res.json()
        if data["status"] in terminal:
            return data
        await asyncio.sleep(0.1)
    raise AssertionError("Module 10 execution timed out.")


def _seed_plan(*, base_url: str, owner_id: str, cases: list[dict]) -> str:
    app_id = uuid.uuid4().hex
    disc_id = uuid.uuid4().hex
    plan_id = uuid.uuid4().hex
    ver_id = uuid.uuid4().hex
    with SessionLocal() as db:
        app_row = db.query(Application).filter(Application.base_url == base_url).first()
        if app_row is None:
            app_row = Application(id=app_id, name="RCAIntApp", base_url=base_url, origin=base_url)
            db.add(app_row)
            db.flush()
        db.add(
            DiscoveryRun(
                id=disc_id,
                application_id=app_row.id,
                target_url=base_url,
                status="completed",
                max_pages=10,
                max_depth=2,
                max_duration_seconds=60,
            )
        )
        db.flush()
        db.add(
            TestPlanModel(
                id=plan_id,
                application_id=app_row.id,
                discovery_run_id=disc_id,
                owner_id=owner_id,
                name="Module 10 RCA E2E Plan",
                status="approved",
                requirements_text="Verify contradictory 500 error handling, expected 400 validation, and automation separation.",
                current_version_number=1,
                approved_version_number=1,
            )
        )
        db.flush()
        db.add(
            TestPlanVersionModel(
                id=ver_id,
                test_plan_id=plan_id,
                version_number=1,
                snapshot_json={
                    "test_plan_id": plan_id,
                    "application_id": app_row.id,
                    "discovery_run_id": disc_id,
                    "base_url": base_url,
                    "version_number": 1,
                    "business_importance": "high",
                    "test_cases": cases,
                },
                is_immutable=True,
                approved_by=owner_id,
            )
        )
        db.commit()
    return plan_id


def _scripted_rca_handler(_schema: type, _sys_prompt: str, user_prompt: str) -> dict:
    """Dynamically construct grounded structured output referencing real IDs from context prompt."""
    ctx_data = json.loads(user_prompt)
    # Prompt strings must not contain raw secret values!
    assert "UltraSecretPassword!777" not in user_prompt
    assert "top_secret_jwt_abc" not in user_prompt
    assert "gsk_supersecret1234567890" not in user_prompt

    valid_ids: list[str] = list(ctx_data.get("valid_evidence_ids") or [])
    net_500 = next(
        (n for n in ctx_data.get("relevant_network_events") or [] if n.get("status_code") == 500),
        None,
    )
    facts = []
    supp_ids: list[str] = []
    if net_500:
        supp_ids.append(net_500["evidence_id"])
        facts.append(
            {
                "statement": f"POST {net_500['endpoint_path']} returned HTTP 500 despite UI banner confirmation.",
                "observed_layer": "backend_api",
                "evidence_ids": [net_500["evidence_id"]],
                "cited_http_status": 500,
                "cited_endpoint_path": net_500["endpoint_path"],
                "cited_event_type": None,
            }
        )
    elif valid_ids:
        supp_ids.append(valid_ids[0])

    return {
        "abstain": False,
        "failure_categories": ["backend_api_failure", "frontend_failure"],
        "suspected_layers": ["backend_api", "frontend_application_logic"],
        "observed_facts": facts,
        "hypotheses": [
            {
                "description": "Backend returned HTTP 500 while frontend fetch promise ignored !response.ok and displayed Settings Saved OK.",
                "suspected_failure_layer": "frontend_application_logic",
                "supporting_evidence_ids": supp_ids,
                "contradicting_evidence_ids": [],
                "missing_evidence": ["Server API stack trace logs"],
                "recommended_verification_steps": [
                    "Inspect submitContradictory() response handling and server logs for /api/save-contradictory."
                ],
            }
        ],
        "missing_evidence": ["Backend server log correlation"],
        "investigation_recommendations": [
            {
                "title": "Check server handler and client error guard",
                "action_description": "Inspect /api/save-contradictory 500 cause and ensure client checks response.ok.",
                "target_layer": "backend_api",
                "supporting_evidence_ids": supp_ids,
            }
        ],
        "uncertainty_notes": [],
    }


@pytest.mark.asyncio
async def test_langgraph_rca_pipeline_contradictory_500_automation_exclusion_cache_and_duplicates(
    rca_site: tuple[str, EvidenceSiteState],
    mod10_settings: Settings,
) -> None:
    base_url, _ = rca_site
    owner_id = "qa_m10_owner"

    neg_400_case = {
        "id": "tc_neg_400",
        "title": "Negative validation returns expected HTTP 400",
        "risk_level": "low",
        "requirement_ids": ["REQ-NEG-400"],
        "steps": [
            {"step_order": 1, "action": "navigate", "url": f"{base_url}/secure-form"},
            {"step_order": 2, "action": "click", "locator": {"strategy": "test_id", "value": "bad-req-btn"}},
        ],
        "assertions": [
            {"id": "a_neg_txt", "assertion_type": "text_exact", "locator": {"strategy": "test_id", "value": "neg-banner"}, "expected_value": "Validation HTTP 400"},
            {"id": "a_neg_400", "assertion_type": "http_status", "expected_method": "POST", "expected_endpoint": "/api/validate-bad", "expected_status": 400, "validation_layer": "network"},
        ],
    }

    contradictory_case = {
        "id": "tc_contradictory_500",
        "title": "Save settings shows UI banner despite HTTP 500",
        "risk_level": "low",
        "requirement_ids": ["REQ-SAVE-SETTINGS"],
        "steps": [
            {"step_order": 1, "action": "navigate", "url": f"{base_url}/secure-form"},
            {"step_order": 2, "action": "fill", "locator": {"strategy": "label", "value": "Account User"}, "input_value": "qa_tester"},
            {"step_order": 3, "action": "fill", "locator": {"strategy": "label", "value": "Account Password"}, "test_data_ref": "secret://acct_pw"},
            {"step_order": 4, "action": "click", "locator": {"strategy": "test_id", "value": "save-contradictory-btn"}},
        ],
        "assertions": [
            {"id": "a_ui_ok", "assertion_type": "text_exact", "locator": {"strategy": "test_id", "value": "save-banner"}, "expected_value": "Settings Saved OK", "critical": False},
            {"id": "a_http_200", "assertion_type": "http_status", "expected_method": "POST", "expected_endpoint": "/api/save-contradictory", "expected_status": 200, "validation_layer": "network", "critical": True},
        ],
    }

    automation_missing_case = {
        "id": "tc_auto_missing_locator",
        "title": "Missing locator must classify as automation failure only",
        "risk_level": "low",
        "steps": [
            {"step_order": 1, "action": "navigate", "url": f"{base_url}/"},
            {"step_order": 2, "action": "click", "locator": {"strategy": "test_id", "value": "does-not-exist-999"}},
        ],
        "assertions": [],
    }

    plan1_id = _seed_plan(
        base_url=base_url,
        owner_id=owner_id,
        cases=[neg_400_case, contradictory_case, automation_missing_case],
    )
    plan2_id = _seed_plan(
        base_url=base_url,
        owner_id=owner_id,
        cases=[contradictory_case],
    )

    mock_provider = MockLLMProvider(handler=_scripted_rca_handler)
    app: FastAPI = create_app(mod10_settings)
    async with app.router.lifespan_context(app):
        mock_llm_service = LLMService(mod10_settings, provider=mock_provider)
        coord = app.state.execution_coordinator
        coord.rca_llm_service = mock_llm_service
        coord.rca_service = RCAService(mod10_settings, llm_service=mock_llm_service)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # --- 1. Full LangGraph Execution 1 ---
            start_1 = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan1_id,
                    "owner_id": owner_id,
                    "test_account_credentials": {"acct_pw": "UltraSecretPassword!777"},
                    "rca_enabled": True,
                    "rca_llm_enabled": True,
                    "application_version": "1.0.0",
                },
            )
            assert start_1.status_code == 202
            exec1_id = start_1.json()["id"]
            done1 = await _wait_exec(client, exec1_id, owner_id)
            assert done1["status"] == "completed"
            assert done1["passed_count"] == 1
            assert done1["failed_count"] == 1
            assert done1["automation_error_count"] == 1

            # --- 2. Verify RCA analyses created automatically by LangGraph analyze_failure node ---
            list_res = await client.get(
                f"/api/v1/rca/executions/{exec1_id}/analyses",
                headers={"X-Execution-Owner": owner_id},
            )
            assert list_res.status_code == 200
            analyses = list_res.json()
            assert len(analyses) == 2

            by_tc = {a["test_case_id"]: a for a in analyses}
            assert "tc_neg_400" not in by_tc  # Passing negative test never analyzed as failure

            a_500 = by_tc["tc_contradictory_500"]
            assert a_500["llm_used"] is True
            assert a_500["evidence_strength"] == "contradictory"
            assert a_500["eligible_for_defect_draft"] is True
            assert a_500["verified_causes_json"] == []
            assert a_500["defect_draft"] is not None
            assert a_500["defect_draft"]["reproduction_status"] == "pending_reproduction"
            assert "UltraSecretPassword!777" not in json.dumps(a_500)
            assert a_500["severity_recommendation"]["is_provisional"] is True

            a_auto = by_tc["tc_auto_missing_locator"]
            assert "automation_failure" in a_auto["failure_categories_json"]
            assert a_auto["eligible_for_defect_draft"] is False
            assert a_auto["defect_draft"] is None

            # Defect drafts endpoint returns ONLY Case 2 (automation excluded)
            drafts_res = await client.get(
                f"/api/v1/rca/defect-drafts?execution_id={exec1_id}",
                headers={"X-Execution-Owner": owner_id},
            )
            assert drafts_res.status_code == 200
            drafts1 = drafts_res.json()
            assert len(drafts1) == 1
            draft1_id = drafts1[0]["id"]

            # Hypotheses endpoint
            hyps_res = await client.get(
                f"/api/v1/rca/analyses/{a_500['id']}/hypotheses",
                headers={"X-Execution-Owner": owner_id},
            )
            assert hyps_res.status_code == 200
            assert len(hyps_res.json()) >= 1

            # --- 3. Cross-owner isolation (403) ---
            intruder_res = await client.get(
                f"/api/v1/rca/analyses/{a_500['id']}",
                headers={"X-Execution-Owner": "intruder_owner"},
            )
            assert intruder_res.status_code == 403

            # --- 4. Human severity override, verification review & immutable reanalysis ---
            sev_res = await client.post(
                f"/api/v1/rca/analyses/{a_500['id']}/severity",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "severity": "critical",
                    "priority": "p1_immediate",
                    "reviewer": "qa_architect",
                    "reason": "Silent 500 loss undermines settings persistence integrity",
                },
            )
            assert sev_res.status_code == 200
            assert sev_res.json()["override_severity"] == "critical"
            assert sev_res.json()["is_provisional"] is False

            rev_res = await client.post(
                f"/api/v1/rca/analyses/{a_500['id']}/review",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "decision": "verified",
                    "reviewer": "qa_architect",
                    "comment": "Confirmed server HTTP 500 + missing response.ok guard",
                    "verified_cause_description": "/api/save-contradictory threw 500 while UI assumed success",
                },
            )
            assert rev_res.status_code == 200
            assert rev_res.json()["review_status"] == "verified"
            assert len(rev_res.json()["verified_causes_json"]) == 1

            hist_res = await client.get(
                f"/api/v1/rca/analyses/{a_500['id']}/reviews",
                headers={"X-Execution-Owner": owner_id},
            )
            assert hist_res.status_code == 200
            assert len(hist_res.json()) == 2

            re_res = await client.post(
                f"/api/v1/rca/analyses/{a_500['id']}/reanalyze",
                headers={"X-Execution-Owner": owner_id},
                json={"allow_llm": False, "bypass_cache": True, "reason": "Verify deterministic reanalysis v2"},
            )
            assert re_res.status_code == 200
            assert re_res.json()["version_number"] == 2
            assert re_res.json()["original_test_outcome"] == "failed"

            # Verify original TestCaseExecution outcome was NEVER modified
            with SessionLocal() as db:
                tce = (
                    db.query(TestCaseExecutionModel)
                    .filter(
                        TestCaseExecutionModel.execution_id == exec1_id,
                        TestCaseExecutionModel.test_case_id == "tc_contradictory_500",
                    )
                    .one()
                )
                assert tce.outcome == "failed"

            # --- 5. Second execution hitting same failure -> RCA cache hit + PotentialDuplicateDefect ---
            calls_before_exec2 = len(mock_provider.calls)
            start_2 = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan2_id,
                    "owner_id": owner_id,
                    "test_account_credentials": {"acct_pw": "UltraSecretPassword!777"},
                    "rca_enabled": True,
                    "rca_llm_enabled": True,
                    "application_version": "1.0.0",
                },
            )
            assert start_2.status_code == 202
            exec2_id = start_2.json()["id"]
            done2 = await _wait_exec(client, exec2_id, owner_id)
            assert done2["status"] == "completed"
            assert done2["failed_count"] == 1
            assert len(mock_provider.calls) == calls_before_exec2  # Cache prevented duplicate LLM call!

            res2 = await client.get(
                f"/api/v1/rca/executions/{exec2_id}/analyses",
                headers={"X-Execution-Owner": owner_id},
            )
            assert res2.status_code == 200
            a2 = res2.json()[0]
            assert a2["cache_hit"] is True
            assert a2["defect_draft"] is not None
            draft2_id = a2["defect_draft"]["id"]

            dup_res = await client.get(
                f"/api/v1/rca/defect-drafts/{draft2_id}/duplicates",
                headers={"X-Execution-Owner": owner_id},
            )
            assert dup_res.status_code == 200
            dups = dup_res.json()
            assert len(dups) >= 1
            assert any(
                d["candidate_defect_draft_id"] == draft1_id or d["source_defect_draft_id"] == draft1_id
                for d in dups
            )

            # Metrics endpoint sanity
            met_res = await client.get(
                f"/api/v1/rca/metrics?execution_id={exec1_id}",
                headers={"X-Execution-Owner": owner_id},
            )
            assert met_res.status_code == 200
            met = met_res.json()
            assert met["total_eligible_failures"] >= 2
            assert met["verified_root_cause_count"] >= 1

            # Explicit analyze trigger must stay idempotent without extra LLM calls
            calls_before_retrigger = len(mock_provider.calls)
            retrig_res = await client.post(
                f"/api/v1/rca/executions/{exec1_id}/analyze",
                headers={"X-Execution-Owner": owner_id},
                json={"force_reanalyze": False},
            )
            assert retrig_res.status_code == 200
            assert len(mock_provider.calls) == calls_before_retrigger


@pytest.mark.asyncio
async def test_langgraph_rca_js_error_hitl_resume_and_cancellation_isolation(
    rca_site: tuple[str, EvidenceSiteState],
    mod10_settings: Settings,
) -> None:
    """Verify JS unhandled pageerror RCA + HITL approval resume idempotency + cancellation verdict safety."""
    base_url, _ = rca_site
    owner_id = "qa_m10_hitl_owner"

    js_case = {
        "id": "tc_js_hitl",
        "title": "Telemetry lab triggers unhandled JS error after approved high-risk click",
        "risk_level": "high",
        "steps": [
            {"step_order": 1, "action": "navigate", "url": f"{base_url}/telemetry-lab"},
            {
                "step_order": 2,
                "action": "click",
                "locator": {"strategy": "test_id", "value": "emit-telemetry-btn"},
            },
        ],
        "assertions": [
            {
                "id": "a_no_js",
                "assertion_type": "text_exact",
                "locator": {"strategy": "test_id", "value": "lab-done"},
                "expected_value": "UnexpectedWrongText",
                "critical": True,
            }
        ],
    }

    plan_id = _seed_plan(base_url=base_url, owner_id=owner_id, cases=[js_case])
    mock_provider = MockLLMProvider(handler=_scripted_rca_handler)
    app: FastAPI = create_app(mod10_settings)
    async with app.router.lifespan_context(app):
        mock_llm_service = LLMService(mod10_settings, provider=mock_provider)
        coord = app.state.execution_coordinator
        coord.rca_llm_service = mock_llm_service
        coord.rca_service = RCAService(mod10_settings, llm_service=mock_llm_service)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            start_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan_id,
                    "owner_id": owner_id,
                    "require_step_approval_for_high_risk": True,
                    "rca_enabled": True,
                    "rca_llm_enabled": False,
                },
            )
            assert start_res.status_code == 202
            exec_id = start_res.json()["id"]

            # Wait until HITL awaiting_approval pause
            for _ in range(100):
                st = await client.get(
                    f"/api/v1/executions/{exec_id}",
                    headers={"X-Execution-Owner": owner_id},
                )
                if st.json()["status"] == "awaiting_approval":
                    break
                await asyncio.sleep(0.1)
            assert st.json()["status"] == "awaiting_approval"

            # Approve pending HITL step
            appr_list = await client.get(
                f"/api/v1/executions/{exec_id}/approvals",
                headers={"X-Execution-Owner": owner_id},
            )
            assert appr_list.status_code == 200
            pending_id = appr_list.json()[0]["id"]
            dec_res = await client.post(
                f"/api/v1/executions/{exec_id}/approvals/{pending_id}/decide",
                headers={"X-Execution-Owner": owner_id},
                json={"decision": "approved", "reviewer": owner_id, "comment": "Approved telemetry trigger"},
            )
            assert dec_res.status_code == 200

            res_exec = await client.post(
                f"/api/v1/executions/{exec_id}/resume",
                headers={"X-Execution-Owner": owner_id},
                json={"reviewer": owner_id, "comment": "Resume after approval"},
            )
            assert res_exec.status_code in {200, 202}

            done = await _wait_exec(client, exec_id, owner_id)
            assert done["status"] == "completed"
            assert done["failed_count"] == 1

            # Verify deterministic RCA classified JS error without burning any Groq/mock tokens!
            assert len(mock_provider.calls) == 0
            a_res = await client.get(
                f"/api/v1/rca/executions/{exec_id}/analyses",
                headers={"X-Execution-Owner": owner_id},
            )
            assert a_res.status_code == 200
            a_list = a_res.json()
            assert len(a_list) == 1
            assert "frontend_failure" in a_list[0]["failure_categories_json"]
            assert a_list[0]["original_test_outcome"] == "failed"
            assert a_list[0]["defect_draft"] is not None

