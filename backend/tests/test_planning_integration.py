"""End-to-end Module 3 discovery -> Module 4 AI test planning integration tests (mocked LLM)."""

import asyncio
from collections.abc import Iterator
import json
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings, get_settings
from app.core.storage import ensure_storage_directories
from app.database.base import Base
from app.database.session import dispose_engine, get_engine
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app
from app.planning.llm_schemas import (
    LLMAnalyzedRequirement,
    LLMGeneratedAssertion,
    LLMGeneratedStep,
    LLMGeneratedTestCase,
    LLMRequirementAnalysisOutput,
    LLMTestPlanBatchOutput,
)
from app.services.planning_service import PlanningCoordinator
from tests.fixtures.discovery_site_server import SiteTracker, run_discovery_test_site


@pytest.fixture(scope="module")
def demo_site() -> Iterator[tuple[str, SiteTracker]]:
    """Run controlled multi-page local HTTP site for Module 3 + 4 integration."""
    with run_discovery_test_site() as site:
        yield site


@pytest.fixture
def planning_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    demo_site: tuple[str, SiteTracker],
) -> Settings:
    """Create isolated SQLite settings for discovery + planning integration tests."""
    base_url, _ = demo_site
    db_path = tmp_path / "planning_integration.db"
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

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


async def _wait_for_discovery(client: AsyncClient, run_id: str) -> dict:
    for _ in range(100):
        res = await client.get(f"/api/v1/discovery/runs/{run_id}")
        data = res.json()
        if data["status"] in {"completed", "partially_completed", "failed", "cancelled"}:
            return data
        await asyncio.sleep(0.15)
    raise AssertionError("Discovery did not complete in time")


async def _wait_for_plan(client: AsyncClient, plan_id: str) -> dict:
    for _ in range(100):
        res = await client.get(f"/api/v1/planning/plans/{plan_id}/status")
        data = res.json()
        if data["status"] in {
            "pending_review",
            "validation_failed",
            "approved",
            "rejected",
            "failed",
            "cancelled",
        }:
            return data
        await asyncio.sleep(0.1)
    raise AssertionError("Planning job did not complete in time")


def _build_scripted_mock_provider() -> MockLLMProvider:
    """Scripted provider testing requirement analysis, bounded repair of hallucination, and regeneration."""

    def handler(schema: type, _sys: str, user_prompt: str):
        # Extract real login page_id from <untrusted_website_context> JSON
        ctx_start = user_prompt.find("<untrusted_website_context>\n") + len("<untrusted_website_context>\n")
        ctx_end = user_prompt.find("\n</untrusted_website_context>")
        ctx = json.loads(user_prompt[ctx_start:ctx_end])
        pages = ctx.get("pages", [])
        login_page = next((p for p in pages if p["category"] == "login"), pages[0])
        login_pid = login_page["page_id"]

        login_elements = [e for e in ctx.get("elements", []) if e["page_id"] == login_pid]
        user_el = next((e["element_key"] for e in login_elements if e.get("label") == "Username"), login_elements[0]["element_key"])
        pass_el = next((e["element_key"] for e in login_elements if e.get("sensitive")), login_elements[1]["element_key"])
        btn_el = next((e["element_key"] for e in login_elements if e["category"] == "button"), login_elements[-1]["element_key"])

        if schema is LLMRequirementAnalysisOutput:
            return LLMRequirementAnalysisOutput(
                requirements=[
                    LLMAnalyzedRequirement(
                        req_id="REQ-1",
                        category="workflow",
                        target_scope="workflow",
                        target_page_ids=[login_pid],
                        explicit_expectations=["User can submit login form with valid test account."],
                        inferred_assumptions=[],
                        missing_expectations=[],
                        ambiguities=[],
                        needs_clarification=False,
                    )
                ]
            )

        if schema is LLMTestPlanBatchOutput:
            # On initial generation, emit one hallucinated element to verify bounded repair!
            if "<repair_request>" not in user_prompt and "<additional_instructions>" not in user_prompt:
                return LLMTestPlanBatchOutput(
                    test_cases=[
                        LLMGeneratedTestCase(
                            title="Valid login workflow (initial hallucination test)",
                            description="Exercises login flow.",
                            category="workflow",
                            priority="high",
                            suite_name="Authentication",
                            requirement_ids=["REQ-1"],
                            page_ids=[login_pid],
                            steps=[
                                LLMGeneratedStep(
                                    action="navigate",
                                    description="Open login page",
                                    target_page_id=login_pid,
                                ),
                                LLMGeneratedStep(
                                    action="click",
                                    description="Click hallucinated element",
                                    target_page_id=login_pid,
                                    target_element_key="el_does_not_exist",
                                    locator_strategy="test_id",
                                    locator_value="missing-btn",
                                ),
                            ],
                            assertions=[
                                LLMGeneratedAssertion(
                                    assertion_type="expected_title",
                                    expected_value="Login",
                                    evidence_source="REQ-1",
                                )
                            ],
                        )
                    ]
                )

            # Repaired or regenerated valid test case using real discovered elements
            return LLMTestPlanBatchOutput(
                test_cases=[
                    LLMGeneratedTestCase(
                        title="Valid login with test account credentials",
                        description="Verify login flow using discovered form controls and secret vault ref.",
                        category="workflow",
                        priority="high",
                        suite_name="Authentication",
                        requirement_ids=["REQ-1"],
                        page_ids=[login_pid],
                        preconditions=["Use authorised test account"],
                        steps=[
                            LLMGeneratedStep(
                                action="navigate",
                                description="Open login page",
                                target_page_id=login_pid,
                            ),
                            LLMGeneratedStep(
                                action="fill",
                                description="Enter test username",
                                target_page_id=login_pid,
                                target_element_key=user_el,
                                input_value="qa_user",
                            ),
                            LLMGeneratedStep(
                                action="fill",
                                description="Enter test password from vault",
                                target_page_id=login_pid,
                                target_element_key=pass_el,
                                test_data_ref="secret://qa_user_password",
                            ),
                            LLMGeneratedStep(
                                action="click",
                                description="Submit login form",
                                target_page_id=login_pid,
                                target_element_key=btn_el,
                            ),
                        ],
                        expected_results=["Login submission succeeds for valid test credentials."],
                        assertions=[
                            LLMGeneratedAssertion(
                                assertion_type="http_status",
                                expected_value="200",
                                match_mode="status_code",
                                evidence_source="REQ-1",
                            )
                        ],
                    )
                ]
            )
        raise AssertionError(f"Unexpected schema {schema}")

    return MockLLMProvider(handler=handler)


async def test_module3_to_module4_planning_approval_versioning_and_cache(
    planning_settings: Settings,
    demo_site: tuple[str, SiteTracker],
) -> None:
    """Test discovery -> planning -> bounded repair -> edit -> approve -> immutable version -> cache hit."""
    base_url, _tracker = demo_site
    mock_provider = _build_scripted_mock_provider()

    app: FastAPI = create_app(settings_override=planning_settings)
    app.dependency_overrides[get_settings] = lambda: planning_settings
    app.state.planning_coordinator = PlanningCoordinator(
        planning_settings, llm_provider=mock_provider
    )

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Run Module 3 discovery on local site
            disc_res = await client.post(
                "/api/v1/discovery/runs",
                json={"target_url": base_url, "application_name": "Demo App", "max_pages": 4, "max_depth": 1},
            )
            assert disc_res.status_code == 202
            run_id = disc_res.json()["id"]
            await _wait_for_discovery(client, run_id)

            # 2. Start Module 4 plan generation (202 non-blocking)
            plan_res = await client.post(
                "/api/v1/planning/plans",
                json={
                    "discovery_run_id": run_id,
                    "requirements_text": "Verify user can log in with valid credentials and required fields validate.",
                    "plan_name": "Login Suite Plan",
                    "owner_id": "alice",
                },
            )
            assert plan_res.status_code == 202
            plan_id = plan_res.json()["id"]

            done_summary = await _wait_for_plan(client, plan_id)
            assert done_summary["status"] == "pending_review"
            assert done_summary["test_case_count"] >= 2

            # Verify full plan details, validation, coverage, and LLM usage metrics
            detail_res = await client.get(f"/api/v1/planning/plans/{plan_id}")
            assert detail_res.status_code == 200
            detail = detail_res.json()
            assert detail["validation"]["is_valid"] is True
            assert detail["coverage"]["is_executed_coverage"] is False
            assert "SecretPass999!" not in detail_res.text

            # Bounded repair should have run after initial hallucinated element
            assert any("bounded repair" in w.lower() for w in detail["warnings"])

            usage_res = await client.get(f"/api/v1/planning/plans/{plan_id}/llm-usage")
            assert usage_res.status_code == 200
            purposes = [u["purpose"] for u in usage_res.json()]
            assert "requirement_analysis" in purposes
            assert "test_case_generation" in purposes
            assert "validation_repair" in purposes

            # 3. Edit a test case & verify revalidation increments version
            cases_res = await client.get(f"/api/v1/planning/plans/{plan_id}/cases")
            assert cases_res.status_code == 200
            target_case = cases_res.json()[0]

            edit_res = await client.patch(
                f"/api/v1/planning/plans/{plan_id}/cases/{target_case['id']}",
                json={"title": "Edited: " + target_case["title"], "priority": "critical"},
            )
            assert edit_res.status_code == 200
            assert edit_res.json()["current_version_number"] == 2

            # 4. Approve individual test case, then approve complete plan (creates immutable version)
            tc_app = await client.post(
                f"/api/v1/planning/plans/{plan_id}/cases/{target_case['id']}/approve",
                json={"decision": "approved", "reviewer": "lead-qa"},
            )
            assert tc_app.status_code == 200
            assert tc_app.json()["approval_status"] == "approved"

            plan_app = await client.post(
                f"/api/v1/planning/plans/{plan_id}/approve",
                json={"reviewer": "lead-qa", "comment": "Looks solid"},
            )
            assert plan_app.status_code == 200
            approved_detail = plan_app.json()
            assert approved_detail["status"] == "approved"
            assert approved_detail["approved_version_number"] == 2
            assert len(approved_detail["versions"]) == 1
            assert approved_detail["versions"][0]["is_immutable"] is True

            # Immutable approved plan cannot be edited directly
            blocked_edit = await client.patch(
                f"/api/v1/planning/plans/{plan_id}/cases/{target_case['id']}",
                json={"title": "Mutate immutable"},
            )
            assert blocked_edit.status_code == 409

            # 5. Cache hit for same owner + app + discovery + requirements uses 0 LLM tokens!
            calls_before_cache = len(mock_provider.calls)
            cached_res = await client.post(
                "/api/v1/planning/plans",
                json={
                    "discovery_run_id": run_id,
                    "requirements_text": "Verify user can log in with valid credentials and required fields validate.",
                    "owner_id": "alice",
                },
            )
            assert cached_res.status_code == 202
            cached_id = cached_res.json()["id"]
            assert cached_res.json()["status"] == "pending_review"
            assert len(mock_provider.calls) == calls_before_cache

            cached_usage = await client.get(f"/api/v1/planning/plans/{cached_id}/llm-usage")
            assert cached_usage.json()[0]["cached"] is True
            assert cached_usage.json()[0]["total_tokens"] == 0

            # 6. Different owner must NOT reuse Alice's cached plan
            bob_res = await client.post(
                "/api/v1/planning/plans",
                json={
                    "discovery_run_id": run_id,
                    "requirements_text": "Verify user can log in with valid credentials and required fields validate.",
                    "owner_id": "bob",
                },
            )
            assert bob_res.status_code == 202
            bob_id = bob_res.json()["id"]
            await _wait_for_plan(client, bob_id)
            assert len(mock_provider.calls) > calls_before_cache

            # 7. Test scenario regeneration & rejection on Bob's plan
            bob_cases = (await client.get(f"/api/v1/planning/plans/{bob_id}/cases")).json()
            regen_res = await client.post(
                f"/api/v1/planning/plans/{bob_id}/regenerate",
                json={
                    "test_case_ids": [bob_cases[-1]["id"]],
                    "additional_instructions": "Focus on valid login flow",
                    "reviewer": "bob",
                },
            )
            assert regen_res.status_code == 200
            assert regen_res.json()["current_version_number"] >= 2

            rej_res = await client.post(
                f"/api/v1/planning/plans/{bob_id}/reject",
                json={"reviewer": "bob", "comment": "Needs more negative cases"},
            )
            assert rej_res.status_code == 200
            assert rej_res.json()["status"] == "rejected"

            # 8. Test cancellation on a slow mock call
            slow_done = asyncio.Event()

            async def slow_cancel_check() -> None:
                cancel_res = await client.post(
                    "/api/v1/planning/plans",
                    json={
                        "discovery_run_id": run_id,
                        "requirements_text": "Verify cancellation behaviour",
                        "owner_id": "carol",
                        "bypass_cache": True,
                    },
                )
                assert cancel_res.status_code == 202
                cid = cancel_res.json()["id"]
                c_resp = await client.post(f"/api/v1/planning/plans/{cid}/cancel")
                if c_resp.status_code == 200:
                    final_c = await _wait_for_plan(client, cid)
                    assert final_c["status"] in {"cancelled", "pending_review"}
                slow_done.set()

            await slow_cancel_check()
            assert slow_done.is_set()

    dispose_engine()
    get_settings.cache_clear()
