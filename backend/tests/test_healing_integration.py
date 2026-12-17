"""End-to-end Playwright + LangGraph integration tests for Module 8 AI-powered self-healing (0 Groq tokens)."""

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
from app.models.healing import HealingAttempt, HealingCandidateRecord, VerifiedHealingMapping
from app.models.planning import TestPlan as TestPlanModel, TestPlanVersion as TestPlanVersionModel
from app.schemas.healing import LLMCandidateSelectionOutput
from app.services.execution_service import ExecutionCoordinator
from tests.fixtures.healing_site_server import HealingSiteState, run_healing_test_site


@pytest.fixture(scope="module")
def healing_site() -> Iterator[tuple[str, HealingSiteState]]:
    with run_healing_test_site() as site:
        yield site


@pytest.fixture
def mod8_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    healing_site: tuple[str, HealingSiteState],
) -> Settings:
    base_url, _ = healing_site
    db_path = tmp_path / "mod8_int.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{base_url}"]')
    monkeypatch.setenv("AGENT_MAX_STEPS", "60")
    monkeypatch.setenv("AGENT_MAX_RETRIES", "2")
    monkeypatch.setenv("AGENT_MAX_LLM_CALLS", "5")
    monkeypatch.setenv("AGENT_MAX_EXECUTION_SECONDS", "120")
    monkeypatch.setenv("AGENT_MAX_CONCURRENT_EXECUTIONS", "1")
    monkeypatch.setenv("AGENT_CHECKPOINT_ENABLED", "true")
    monkeypatch.setenv("HEALING_ENABLED", "true")
    monkeypatch.setenv("HEALING_MEMORY_ENABLED", "true")
    monkeypatch.setenv("HEALING_LLM_ENABLED", "false")
    monkeypatch.setenv("HEALING_REQUIRE_ASSERTION_VERIFICATION", "true")
    monkeypatch.setenv("HEALING_REQUIRE_APPROVAL_FOR_STATE_CHANGES", "true")
    monkeypatch.setenv("ASSERTION_DEFAULT_TIMEOUT_MS", "2000")

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


async def _wait_exec(
    client: AsyncClient,
    exec_id: str,
    owner_id: str,
    stop_on: set[str] | None = None,
) -> dict:
    terminal = stop_on or {"completed", "failed", "cancelled", "interrupted"}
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
    raise AssertionError("Module 8 execution timed out waiting for expected status.")


def _seed_plan(
    *,
    base_url: str,
    owner_id: str,
    cases: list[dict],
    app_id: str | None = None,
) -> tuple[str, str]:
    actual_app_id = app_id or uuid.uuid4().hex
    disc_id = uuid.uuid4().hex
    plan_id = uuid.uuid4().hex
    ver_id = uuid.uuid4().hex

    with SessionLocal() as db:
        existing_app = db.get(Application, actual_app_id)
        if existing_app is None:
            existing_app = db.query(Application).filter(Application.base_url == base_url).first()
        if existing_app is None:
            existing_app = Application(
                id=actual_app_id,
                name="Module 8 Evolved App",
                base_url=base_url,
                origin=base_url,
            )
            db.add(existing_app)
            db.flush()
        actual_app_id = existing_app.id
        db.add(
            DiscoveryRun(
                id=disc_id,
                application_id=actual_app_id,
                target_url=base_url,
                status="completed",
                max_pages=5,
                max_depth=1,
                max_duration_seconds=60,
            )
        )
        db.flush()
        db.add(
            TestPlanModel(
                id=plan_id,
                application_id=actual_app_id,
                discovery_run_id=disc_id,
                owner_id=owner_id,
                name="Module 8 Self-Healing Plan",
                requirements_text="Verify checkout and evolved selectors with preserved assertions.",
                status="approved",
                current_version_number=1,
                approved_version_number=1,
            )
        )
        db.add(
            TestPlanVersionModel(
                id=ver_id,
                test_plan_id=plan_id,
                version_number=1,
                is_immutable=True,
                snapshot_json={"id": plan_id, "base_url": base_url, "test_cases": cases},
                approved_by="qa-lead",
            )
        )
        db.commit()
    return actual_app_id, plan_id


@pytest.mark.asyncio
async def test_e2e_deterministic_similarity_memory_reuse_invalidation_and_draft_revision(
    healing_site: tuple[str, HealingSiteState],
    mod8_settings: Settings,
) -> None:
    """Verify changed ID/class/moved input, changed text, assertion failure preservation, memory reuse, invalidation, and draft revision."""
    base_url, site_state = healing_site
    site_state.break_memory_selector = False
    owner_id = "qa_m8_owner"

    cases = [
        # Case 1: Changed HTML ID + moved input inside form -> Level 1/2 healing + verified memory promotion
        {
            "id": "tc_changed_id_and_moved",
            "title": "Heals changed HTML ID and moved email input",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/changed-id-and-class"},
                {
                    "step_order": 2,
                    "action": "fill",
                    "locator": {"strategy": "css", "value": "#cust-email-v1"},
                    "input_value": "buyer@example.com",
                    "element_fingerprint": {
                        "html_tag": "input",
                        "semantic_role": "textbox",
                        "associated_label": "Customer Email",
                        "placeholder": "buyer@example.com",
                        "input_type": "email",
                        "form_context": "order-form",
                        "page_url": f"{base_url}/v2/changed-id-and-class",
                    },
                },
                {
                    "step_order": 3,
                    "action": "click",
                    "locator": {"strategy": "css", "value": "#submit-order-v1"},
                    "element_fingerprint": {
                        "html_tag": "button",
                        "semantic_role": "button",
                        "accessible_name": "Place Order",
                        "visible_text": "Place Order",
                        "form_context": "order-form",
                        "page_url": f"{base_url}/v2/changed-id-and-class",
                    },
                },
            ],
            "assertions": [
                {
                    "id": "a_placed",
                    "assertion_type": "text_exact",
                    "locator": {"strategy": "test_id", "value": "order-status"},
                    "expected_value": "Order Placed",
                    "critical": True,
                },
                {
                    "id": "a_http_201",
                    "assertion_type": "http_status",
                    "expected_method": "POST",
                    "expected_endpoint": "/api/save-order",
                    "expected_status": 201,
                    "validation_layer": "network",
                    "critical": True,
                },
            ],
        },
        # Case 2: Changed button text ("Save Account Preferences" -> "Save User Preferences") + opposite Delete ignored
        {
            "id": "tc_changed_text",
            "title": "Heals evolved button text via similarity while ignoring Delete Account",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/changed-text-and-name"},
                {
                    "step_order": 2,
                    "action": "click",
                    "locator": {"strategy": "css", "value": "#save-prefs-btn-v1"},
                    "element_fingerprint": {
                        "html_tag": "button",
                        "semantic_role": "button",
                        "accessible_name": "Save User Preferences",
                        "visible_text": "Save Account Preferences",
                        "form_context": "prefs-form",
                        "nearby_headings": ["Account Preferences"],
                        "page_url": f"{base_url}/v2/changed-text-and-name",
                    },
                },
            ],
            "assertions": [
                {
                    "id": "a_prefs",
                    "assertion_type": "text_exact",
                    "locator": {"strategy": "test_id", "value": "prefs-status"},
                    "expected_value": "Preferences Saved",
                    "critical": True,
                }
            ],
        },
        # Case 3: Healed click succeeds, BUT required business assertion fails -> MUST NOT report passed or promote to memory!
        {
            "id": "tc_heal_assertion_fail",
            "title": "Preserves required assertion failure after locator healing",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/assertion-fail"},
                {
                    "step_order": 2,
                    "action": "click",
                    "locator": {"strategy": "css", "value": "#submit-item-v1"},
                    "element_fingerprint": {
                        "html_tag": "button",
                        "semantic_role": "button",
                        "accessible_name": "Submit Item",
                        "visible_text": "Submit Item",
                        "form_context": "broken-form",
                        "page_url": f"{base_url}/v2/assertion-fail",
                    },
                },
            ],
            "assertions": [
                {
                    "id": "a_must_fail",
                    "assertion_type": "text_exact",
                    "locator": {"strategy": "test_id", "value": "broken-status"},
                    "expected_value": "Item Saved Successfully",
                    "critical": True,
                }
            ],
        },
    ]

    app_id, plan_id = _seed_plan(base_url=base_url, owner_id=owner_id, cases=cases)
    app: FastAPI = create_app(mod8_settings)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. First execution triggers fresh deterministic + similarity healing
            ex1_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan_id,
                    "owner_id": owner_id,
                    "require_step_approval_for_high_risk": False,
                },
            )
            assert ex1_res.status_code == 202
            ex1_id = ex1_res.json()["id"]
            ex1_done = await _wait_exec(client, ex1_id, owner_id)
            assert ex1_done["status"] == "completed", ex1_done
            if ex1_done["passed_count"] != 2:
                cases_dbg = (await client.get(f"/api/v1/executions/{ex1_id}/cases", headers={"X-Execution-Owner": owner_id})).json()
                att_dbg = (await client.get(f"/api/v1/healing/attempts?execution_id={ex1_id}", headers={"X-Execution-Owner": owner_id})).json()
                raise AssertionError(f"ex1_done={ex1_done}\ncases={cases_dbg}\nattempts={att_dbg}")
            assert ex1_done["passed_count"] == 2
            assert ex1_done["failed_count"] == 1
            assert ex1_done["healing_attempts_count"] >= 4
            assert ex1_done["verified_healings_count"] == 3  # Only Case 1 (2 steps) + Case 2 (1 step) promoted; Case 3 unverified!

            cases_res = await client.get(
                f"/api/v1/executions/{ex1_id}/cases",
                headers={"X-Execution-Owner": owner_id},
            )
            by_tc = {c["test_case_id"]: c for c in cases_res.json()}
            assert by_tc["tc_changed_id_and_moved"]["healing_status"] == "passed_with_verified_healing"
            assert by_tc["tc_changed_id_and_moved"]["healed_count"] == 2
            assert by_tc["tc_changed_text"]["healing_status"] == "passed_with_verified_healing"
            assert by_tc["tc_heal_assertion_fail"]["outcome"] == "failed"
            assert by_tc["tc_heal_assertion_fail"]["healing_status"] == "failed_assertion"

            # Check API endpoints: attempts, candidates, mappings, metrics, cross-owner guard
            attempts_res = await client.get(
                f"/api/v1/healing/attempts?execution_id={ex1_id}",
                headers={"X-Execution-Owner": owner_id},
            )
            assert attempts_res.status_code == 200
            att_list = attempts_res.json()
            verified_attempts = [a for a in att_list if a["status"] == "verified_healed"]
            failed_attempts = [a for a in att_list if a["test_case_id"] == "tc_heal_assertion_fail"]
            assert len(verified_attempts) == 3
            assert failed_attempts[0]["status"] == "failed"
            assert failed_attempts[0]["verification_status"] == "unverified"

            mappings_res = await client.get(
                f"/api/v1/healing/mappings?application_id={app_id}",
                headers={"X-Execution-Owner": owner_id},
            )
            assert mappings_res.status_code == 200
            active_maps = mappings_res.json()
            assert len(active_maps) == 3
            assert all(m["status"] == "active" for m in active_maps)

            # Cross-owner isolation -> 403
            intruder = await client.get(
                f"/api/v1/healing/attempts/{verified_attempts[0]['id']}",
                headers={"X-Execution-Owner": "intruder"},
            )
            assert intruder.status_code == 403

            # Metrics calculation
            metrics_res = await client.get(
                f"/api/v1/healing/metrics?execution_id={ex1_id}",
                headers={"X-Execution-Owner": owner_id},
            )
            assert metrics_res.status_code == 200
            m_data = metrics_res.json()
            assert m_data["verified_successful_recoveries"] == 3
            assert m_data["incorrect_replacements"] >= 1
            assert m_data["tests_passed_with_healing"] == 2
            assert 0.0 < m_data["recovery_success_rate"] < 1.0

            # Draft TestPlan revision creation preserves immutable original plan v1
            rev_res = await client.post(
                "/api/v1/healing/plan-revisions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "healing_attempt_id": verified_attempts[0]["id"],
                    "owner_id": owner_id,
                    "reviewer": "qa-lead",
                },
            )
            assert rev_res.status_code == 201
            rev_body = rev_res.json()
            assert rev_body["source_plan_id"] == plan_id
            assert rev_body["draft_plan_id"] != plan_id
            assert rev_body["draft_plan_status"] == "pending_review"

            # 2. Second execution reuses VerifiedHealingMapping via level1_memory!
            app_mem_only, plan_mem_id = _seed_plan(
                base_url=base_url,
                owner_id=owner_id,
                app_id=app_id,
                cases=[cases[0]],
            )
            ex2_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={"test_plan_id": plan_mem_id, "owner_id": owner_id},
            )
            assert ex2_res.status_code == 202
            ex2_id = ex2_res.json()["id"]
            ex2_done = await _wait_exec(client, ex2_id, owner_id)
            assert ex2_done["passed_count"] == 1

            att2_res = await client.get(
                f"/api/v1/healing/attempts?execution_id={ex2_id}",
                headers={"X-Execution-Owner": owner_id},
            )
            assert any(a["healing_level"] == "level1_memory" for a in att2_res.json())

            # Manually test /invalidate on one mapping cleanly
            inv_res = await client.post(
                f"/api/v1/healing/mappings/{active_maps[0]['id']}/invalidate",
                headers={"X-Execution-Owner": owner_id},
                json={"reason": "UI redesigned in v3"},
            )
            assert inv_res.status_code == 200
            assert inv_res.json()["status"] == "invalidated"


@pytest.mark.asyncio
async def test_e2e_negative_controls_delayed_mocked_llm_and_hitl_approval_interrupt(
    healing_site: tuple[str, HealingSiteState],
    mod8_settings: Settings,
) -> None:
    """Verify negative controls (ambiguous twins, opposite intent, removed feature), delayed render, mocked LLM, HITL pause/resume, and secret isolation."""
    base_url, site_state = healing_site
    site_state.transfer_count = 0
    owner_id = "qa_m8_sec"

    # Configure mocked LLM selector with HEALING_LLM_ENABLED=True
    mod8_settings.HEALING_LLM_ENABLED = True
    mod8_settings.HEALING_REQUIRE_APPROVAL_FOR_STATE_CHANGES = True
    llm_choice = LLMCandidateSelectionOutput(
        decision="select_candidate",
        selected_candidate_id="cand_1",
        rationale="Complete Order Checkout matches checkout submit intent.",
    )
    provider = MockLLMProvider(responses=[json.dumps(llm_choice.model_dump())])
    llm_svc = LLMService(mod8_settings, provider=provider)

    app: FastAPI = create_app(mod8_settings)
    # Inject mocked healing LLM coordinator seamlessly
    app.state.execution_coordinator = ExecutionCoordinator(
        mod8_settings,
        browser_engine=app.state.browser_engine,
        healing_llm_service=llm_svc,
    )

    cases = [
        # 1. Delayed element rendering -> recovers & passes
        {
            "id": "tc_delayed",
            "title": "Heals delayed element render",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/delayed-and-stale"},
                {"step_order": 2, "action": "click", "locator": {"strategy": "test_id", "value": "delayed-submit-btn"}},
            ],
            "assertions": [
                {"id": "a_del", "assertion_type": "text_exact", "locator": {"strategy": "test_id", "value": "async-status"}, "expected_value": "Confirmed Async"}
            ],
        },
        # 2. Ambiguous twin buttons -> MUST NOT heal (inconclusive)
        {
            "id": "tc_ambig_neg",
            "title": "Refuses ambiguous twin candidates",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/ambiguous-twins"},
                {
                    "step_order": 2,
                    "action": "click",
                    "locator": {"strategy": "text", "value": "Continue Workflow"},
                    "element_fingerprint": {"html_tag": "button", "semantic_role": "button", "accessible_name": "Continue Workflow"},
                },
            ],
            "assertions": [],
        },
        # 3. Opposite intent negative control -> MUST reject healing
        {
            "id": "tc_opposite_neg",
            "title": "Rejects opposite Enable vs Disable replacement",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/opposite-intent"},
                {
                    "step_order": 2,
                    "action": "click",
                    "locator": {"strategy": "css", "value": "#enable-notif-btn"},
                    "element_fingerprint": {"html_tag": "button", "semantic_role": "button", "accessible_name": "Enable Notifications Rule"},
                },
            ],
            "assertions": [],
        },
        # 4. Removed functionality negative control -> MUST fail safely without clicking Documentation link
        {
            "id": "tc_removed_neg",
            "title": "Does not heal removed feature with unrelated link",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/removed-functionality"},
                {
                    "step_order": 2,
                    "action": "click",
                    "locator": {"strategy": "css", "value": "#legacy-export-csv"},
                    "element_fingerprint": {"html_tag": "button", "semantic_role": "button", "accessible_name": "Export CSV Report"},
                },
            ],
            "assertions": [],
        },
        # 5. Sensitive page check (must fail cleanly without password substitution)
        {
            "id": "tc_sensitive_guard",
            "title": "Prevents sensitive password field substitution",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/sensitive-isolation"},
                {
                    "step_order": 2,
                    "action": "fill",
                    "locator": {"strategy": "css", "value": "#notes-box"},
                    "input_value": "benign notes",
                    "element_fingerprint": {"html_tag": "input", "semantic_role": "textbox", "input_type": "text", "associated_label": "Account Notes", "is_sensitive": False},
                },
            ],
            "assertions": [],
        },
    ]

    _, plan_neg_id = _seed_plan(base_url=base_url, owner_id=owner_id, cases=cases)

    # Separate plan for Level 3 Mocked LLM & HITL Approval Pause/Resume
    _, plan_hitl_id = _seed_plan(
        base_url=base_url,
        owner_id=owner_id,
        cases=[
            {
                "id": "tc_hitl_transfer",
                "title": "High-risk transfer healing pauses for HITL approval without duplicate transfer",
                "risk_level": "high",
                "steps": [
                    {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/high-risk-transfer"},
                    {
                        "step_order": 2,
                        "action": "click",
                        "locator": {"strategy": "css", "value": "#transfer-exec-v1"},
                        "element_fingerprint": {
                            "html_tag": "button",
                            "semantic_role": "button",
                            "accessible_name": "Approve Funds Transfer",
                            "visible_text": "Approve Funds Transfer",
                            "form_context": "transfer-form",
                            "page_url": f"{base_url}/v2/high-risk-transfer",
                        },
                    },
                ],
                "assertions": [
                    {"id": "a_tx", "assertion_type": "text_exact", "locator": {"strategy": "test_id", "value": "tx-status"}, "expected_value": "Transfer Sent"}
                ],
            }
        ],
    )

    # Plan for Mocked LLM disambiguation (moderate similarity, low-risk button -> Level 3 selects cand_1)
    _, plan_llm_id = _seed_plan(
        base_url=base_url,
        owner_id=owner_id,
        cases=[
            {
                "id": "tc_llm_heal",
                "title": "Uses mocked LLM disambiguation cleanly",
                "risk_level": "low",
                "steps": [
                    {"step_order": 1, "action": "navigate", "url": f"{base_url}/v2/llm-disambiguate"},
                    {
                        "step_order": 2,
                        "action": "click",
                        "locator": {"strategy": "css", "value": "#old-sub-checkout"},
                        "element_fingerprint": {
                            "html_tag": "button",
                            "semantic_role": "button",
                            "accessible_name": "Complete Subscription Order Checkout",
                            "visible_text": "Complete Subscription Order Checkout",
                            "form_context": "sub-form",
                            "page_url": f"{base_url}/v2/llm-disambiguate",
                        },
                    },
                ],
                "assertions": [
                    {"id": "a_sub", "assertion_type": "text_exact", "locator": {"strategy": "test_id", "value": "sub-status"}, "expected_value": "Order Confirmed"}
                ],
            }
        ],
    )

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Negative controls + Delayed render
            neg_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={"test_plan_id": plan_neg_id, "owner_id": owner_id, "healing_llm_enabled": False},
            )
            assert neg_res.status_code == 202
            neg_id = neg_res.json()["id"]
            neg_done = await _wait_exec(client, neg_id, owner_id)
            assert neg_done["passed_count"] == 1  # ONLY tc_delayed passes; all 4 negative controls refused!

            neg_cases = {
                c["test_case_id"]: c
                for c in (
                    await client.get(
                        f"/api/v1/executions/{neg_id}/cases",
                        headers={"X-Execution-Owner": owner_id},
                    )
                ).json()
            }
            assert neg_cases["tc_delayed"]["outcome"] == "passed"
            assert neg_cases["tc_ambig_neg"]["outcome"] in {"inconclusive", "automation_error"}
            assert neg_cases["tc_opposite_neg"]["outcome"] in {"inconclusive", "automation_error"}
            assert neg_cases["tc_removed_neg"]["outcome"] in {"inconclusive", "automation_error"}
            assert neg_cases["tc_sensitive_guard"]["outcome"] in {"inconclusive", "automation_error"}

            # 2. Mocked LLM execution (0 live Groq tokens)
            llm_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan_llm_id,
                    "owner_id": owner_id,
                    "healing_llm_enabled": True,
                },
            )
            assert llm_res.status_code == 202
            llm_id = llm_res.json()["id"]
            llm_done = await _wait_exec(client, llm_id, owner_id)
            assert llm_done["passed_count"] == 1

            llm_atts = (
                await client.get(
                    f"/api/v1/healing/attempts?execution_id={llm_id}",
                    headers={"X-Execution-Owner": owner_id},
                )
            ).json()
            assert any(a["llm_used"] is True and a["status"] == "verified_healed" for a in llm_atts)

            # 3. HITL Approval Interrupt on high-risk healed transfer + Resume without duplicate side effects
            hitl_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan_hitl_id,
                    "owner_id": owner_id,
                    "require_step_approval_for_high_risk": False,  # Let step reach healing HITL gate
                    "healing_llm_enabled": False,
                },
            )
            assert hitl_res.status_code == 202
            hitl_id = hitl_res.json()["id"]
            paused = await _wait_exec(
                client, hitl_id, owner_id, stop_on={"awaiting_approval", "completed", "failed"}
            )
            assert paused["status"] == "awaiting_approval"

            prop_res = await client.get(
                f"/api/v1/healing/proposals?execution_id={hitl_id}&awaiting_only=true",
                headers={"X-Execution-Owner": owner_id},
            )
            assert prop_res.status_code == 200
            props = prop_res.json()
            assert len(props) == 1
            attempt_id = props[0]["id"]

            dec_res = await client.post(
                f"/api/v1/healing/attempts/{attempt_id}/decision",
                headers={"X-Execution-Owner": owner_id},
                json={"decision": "approved", "reviewer": "sec-lead", "comment": "Looks accurate"},
            )
            assert dec_res.status_code == 200
            assert dec_res.json()["approval_status"] == "approved"

            res_res = await client.post(
                f"/api/v1/executions/{hitl_id}/resume",
                headers={"X-Execution-Owner": owner_id},
                json={"reviewer": "sec-lead"},
            )
            assert res_res.status_code == 202
            hitl_done = await _wait_exec(client, hitl_id, owner_id)
            assert hitl_done["status"] == "completed"
            assert hitl_done["passed_count"] == 1
            assert site_state.transfer_count == 1  # Executed strictly ONCE (no duplicate replay side effect!)

    # Audit DB to prove zero secret value leakage across healing tables
    with SessionLocal() as db:
        for row in db.query(HealingAttempt).all():
            assert "TopSecret99!" not in json.dumps(row.original_fingerprint_json)
            assert "TopSecret99!" not in json.dumps(row.evidence_json)
        for cand in db.query(HealingCandidateRecord).all():
            assert "TopSecret99!" not in json.dumps(cand.fingerprint_json)
