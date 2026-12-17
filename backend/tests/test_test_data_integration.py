"""End-to-end Module 3 discovery -> Module 7 dataset generation/approval -> Module 5/6 Playwright tests."""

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
from app.models.execution import ExecutionEvent, TestCaseExecution, TestExecution, TestStepExecution
from app.models.planning import TestPlan as TestPlanModel, TestPlanVersion as TestPlanVersionModel
from app.models.test_data import TestDatasetEntry, TestDatasetVersion
from app.schemas.test_data import BusinessRuleSpec
from app.test_data.business_rules import LLMCandidateRulesOutput
from tests.fixtures.execution_site_server import run_execution_test_site
from tests.test_planning_integration import _wait_for_discovery


@pytest.fixture(scope="module")
def mod7_site_url() -> Iterator[str]:
    """Run controlled localhost test site for Module 7 integration tests."""
    with run_execution_test_site() as url:
        yield url


@pytest.fixture
def mod7_integration_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mod7_site_url: str,
) -> Settings:
    """Isolated SQLite, storage, and Playwright config for Module 7 E2E tests."""
    db_path = tmp_path / "mod7_int.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{mod7_site_url}"]')
    monkeypatch.setenv("DISCOVERY_MAX_PAGES", "5")
    monkeypatch.setenv("DISCOVERY_MAX_DEPTH", "1")
    monkeypatch.setenv("AGENT_MAX_STEPS", "60")
    monkeypatch.setenv("AGENT_MAX_RETRIES", "1")
    monkeypatch.setenv("AGENT_MAX_EXECUTION_SECONDS", "120")
    monkeypatch.setenv("AGENT_MAX_CONCURRENT_EXECUTIONS", "1")
    monkeypatch.setenv("AGENT_CHECKPOINT_ENABLED", "true")
    monkeypatch.setenv("TEST_DATA_DEFAULT_LOCALE", "en_IN")
    monkeypatch.setenv("TEST_DATA_DEFAULT_SEED", "42")
    monkeypatch.setenv("TEST_DATA_MAX_DATASETS_PER_TEST", "10")
    monkeypatch.setenv("TEST_DATA_LLM_ENABLED", "false")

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
    raise AssertionError("Parameterized execution did not finish within timeout.")


def _seed_parameterized_plan(*, app_id: str, discovery_run_id: str, base_url: str, owner_id: str) -> tuple[str, str]:
    plan_id = uuid.uuid4().hex
    ver_id = uuid.uuid4().hex
    tc_id = "tc_param_order"

    snapshot = {
        "id": plan_id,
        "base_url": base_url,
        "test_cases": [
            {
                "id": tc_id,
                "title": "Submit parameterized order form",
                "risk_level": "low",
                "steps": [
                    {"step_order": 1, "action": "navigate", "url": f"{base_url}/form"},
                    {
                        "step_order": 2,
                        "action": "fill",
                        "locator": {"strategy": "test_id", "value": "email-input"},
                        "test_data_ref": "dataset://email",
                    },
                    {
                        "step_order": 3,
                        "action": "fill",
                        "locator": {"strategy": "test_id", "value": "qty-input"},
                        "test_data_ref": "dataset://quantity",
                    },
                    {
                        "step_order": 4,
                        "action": "fill",
                        "locator": {"strategy": "test_id", "value": "password-input"},
                        "test_data_ref": "dataset://password",
                    },
                    {
                        "step_order": 5,
                        "action": "fill",
                        "locator": {"strategy": "test_id", "value": "item-name-input"},
                        "test_data_ref": "unique://order_item",
                    },
                    {
                        "step_order": 6,
                        "action": "click",
                        "locator": {"strategy": "test_id", "value": "submit-btn"},
                    },
                ],
                "assertions": [
                    {
                        "id": "a_created_text",
                        "assertion_type": "text_contains",
                        "locator": {"strategy": "test_id", "value": "submit-status"},
                        "expected_value": "Created:",
                        "critical": True,
                    },
                    {
                        "id": "a_http_201",
                        "assertion_type": "http_status",
                        "expected_method": "POST",
                        "expected_endpoint": "/api/items",
                        "expected_status": 201,
                        "validation_layer": "network",
                        "critical": True,
                    },
                ],
                "preconditions": [],
                "cleanup_steps": [],
            }
        ],
    }

    with SessionLocal() as db:
        db.add(
            TestPlanModel(
                id=plan_id,
                application_id=app_id,
                discovery_run_id=discovery_run_id,
                owner_id=owner_id,
                name="Parameterized Order Plan",
                requirements_text="Submit valid order rows across multiple dataset entries.",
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
                snapshot_json=snapshot,
                approved_by="qa-lead",
            )
        )
        db.commit()
    return plan_id, tc_id


@pytest.mark.asyncio
async def test_module3_to_module7_generation_approval_and_module5_6_parameterized_execution(
    mod7_site_url: str,
    mod7_integration_settings: Settings,
) -> None:
    """Verify full pipeline with discovery extraction, dataset versioning, approval, secrets protection, and Playwright execution."""
    app: FastAPI = create_app(mod7_integration_settings)
    secret_literal = "TopSecretPass!1"
    owner_id = "qa_owner_m7"

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Run Module 3 discovery on /form
            disc_res = await client.post(
                "/api/v1/discovery/runs",
                json={
                    "target_url": f"{mod7_site_url}/form",
                    "application_name": "Module 7 Target App",
                    "max_pages": 2,
                    "max_depth": 1,
                },
            )
            assert disc_res.status_code == 202
            disc_id = disc_res.json()["id"]
            disc_done = await _wait_for_discovery(client, disc_id)
            assert disc_done["status"] in {"completed", "partially_completed"}
            app_id = disc_done["application_id"]

            # 2. Seed an approved Module 4 plan parameterized with dataset:// & unique:// refs
            plan_id, tc_id = _seed_parameterized_plan(
                app_id=app_id,
                discovery_run_id=disc_id,
                base_url=mod7_site_url,
                owner_id=owner_id,
            )

            # 3. Generate valid-strategy dataset directly from discovered Module 3 constraints (zero LLM tokens!)
            gen_res = await client.post(
                "/api/v1/test-data/datasets",
                headers={"X-Test-Data-Owner": owner_id},
                json={
                    "application_id": app_id,
                    "discovery_run_id": disc_id,
                    "test_plan_id": plan_id,
                    "test_case_id": tc_id,
                    "owner_id": owner_id,
                    "name": "Order Valid Dataset",
                    "strategy": "valid",
                    "max_rows": 3,
                },
            )
            assert gen_res.status_code == 201
            ds = gen_res.json()
            ds_id = ds["id"]
            assert ds["llm_calls_used"] == 0
            assert ds["llm_tokens_used"] == 0
            assert ds["validation_status"] == "valid"
            assert ds["approval_status"] == "pending"
            assert len(ds["rows"]) == 3
            # Extracted HTML constraints include email, quantity, item_name, password
            extracted_keys = {f["field_key"] for f in ds["fields"]}
            assert {"email", "quantity", "item_name", "password"}.issubset(extracted_keys)
            # Credential never stored or returned raw
            for r in ds["rows"]:
                assert r["values"]["password"] == "secret://password"

            # 4. Preview, validate, coverage, cross-owner guard
            prev_res = await client.get(
                f"/api/v1/test-data/datasets/{ds_id}/preview",
                headers={"X-Test-Data-Owner": owner_id},
            )
            assert prev_res.status_code == 200
            assert len(prev_res.json()) == 3

            val_res = await client.post(
                f"/api/v1/test-data/datasets/{ds_id}/validate",
                headers={"X-Test-Data-Owner": owner_id},
            )
            assert val_res.status_code == 200
            assert val_res.json()["is_valid"] is True

            cov_res = await client.get(
                f"/api/v1/test-data/datasets/{ds_id}/coverage",
                headers={"X-Test-Data-Owner": owner_id},
            )
            assert cov_res.status_code == 200
            assert cov_res.json()["valid_row_count"] == 3

            intruder_res = await client.get(
                f"/api/v1/test-data/datasets/{ds_id}",
                headers={"X-Test-Data-Owner": "intruder"},
            )
            assert intruder_res.status_code == 403

            # 5. Draft edit + reject unapproved dataset execution + approve (immutable version)
            edit_res = await client.patch(
                f"/api/v1/test-data/datasets/{ds_id}",
                headers={"X-Test-Data-Owner": owner_id},
                json={"name": "Order Valid Dataset v1"},
            )
            assert edit_res.status_code == 200
            assert edit_res.json()["name"] == "Order Valid Dataset v1"

            unapproved_exec = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan_id,
                    "owner_id": owner_id,
                    "dataset_id": ds_id,
                },
            )
            assert unapproved_exec.status_code in {400, 409, 422}

            app_res = await client.post(
                f"/api/v1/test-data/datasets/{ds_id}/approve",
                headers={"X-Test-Data-Owner": owner_id},
                json={"reviewer": "qa-lead", "comment": "Approved for CI"},
            )
            assert app_res.status_code == 200
            approved_ds = app_res.json()
            assert approved_ds["approval_status"] == "approved"
            assert approved_ds["approved_version_number"] == edit_res.json()["current_version_number"]

            # Post-approval edit blocked cleanly
            post_edit = await client.patch(
                f"/api/v1/test-data/datasets/{ds_id}",
                headers={"X-Test-Data-Owner": owner_id},
                json={"name": "Should Fail"},
            )
            assert post_edit.status_code in {400, 409, 422}

            ver_res = await client.get(
                f"/api/v1/test-data/datasets/{ds_id}/versions",
                headers={"X-Test-Data-Owner": owner_id},
            )
            assert ver_res.status_code == 200
            assert len(ver_res.json()) == 1
            assert ver_res.json()[0]["is_immutable"] is True

            # 6. Launch parameterized Module 5+6 Playwright execution for dataset rows [0, 1]
            exec_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan_id,
                    "owner_id": owner_id,
                    "dataset_id": ds_id,
                    "dataset_row_indices": [0, 1],
                    "require_step_approval_for_high_risk": False,
                    "test_account_credentials": {"password": secret_literal},
                },
            )
            assert exec_res.status_code == 202
            exec_data = exec_res.json()
            exec_id = exec_data["id"]
            assert exec_data["dataset_id"] == ds_id
            assert exec_data["total_test_cases"] == 2

            final_exec = await _wait_exec(client, exec_id, owner_id)
            assert final_exec["status"] == "completed"
            assert final_exec["passed_count"] == 2
            assert final_exec["failed_count"] == 0

            cases_res = await client.get(
                f"/api/v1/executions/{exec_id}/cases",
                headers={"X-Execution-Owner": owner_id},
            )
            assert cases_res.status_code == 200
            case_rows = cases_res.json()
            assert len(case_rows) == 2
            assert [c["dataset_row_index"] for c in case_rows] == [0, 1]
            assert all(c["outcome"] == "passed" for c in case_rows)
            assert all(len(c["generated_unique_ids"]) == 1 for c in case_rows)
            assert case_rows[0]["generated_unique_ids"][0] != case_rows[1]["generated_unique_ids"][0]

            # 7. Dataset execution history endpoint reflects both runs
            hist_res = await client.get(
                f"/api/v1/test-data/datasets/{ds_id}/executions",
                headers={"X-Test-Data-Owner": owner_id},
            )
            assert hist_res.status_code == 200
            hist_items = hist_res.json()
            assert len(hist_items) == 2
            assert {h["dataset_row_index"] for h in hist_items} == {0, 1}
            assert all(h["outcome"] == "passed" for h in hist_items)

    # 8. Audit SQLite tables to prove zero raw secret leakage across DB & events
    with SessionLocal() as db:
        for entry in db.query(TestDatasetEntry).all():
            assert secret_literal not in json.dumps(entry.values_json)
        for ver in db.query(TestDatasetVersion).all():
            assert secret_literal not in json.dumps(ver.snapshot_json)
        for st in db.query(TestStepExecution).all():
            assert secret_literal not in json.dumps(st.sanitised_parameters_json)
        for ev in db.query(ExecutionEvent).all():
            assert secret_literal not in json.dumps(ev.payload_json)
        for tc in db.query(TestCaseExecution).all():
            assert secret_literal not in json.dumps(tc.evidence_refs_json)


@pytest.mark.asyncio
async def test_module7_standalone_endpoints_reject_and_mocked_llm_rules(
    mod7_site_url: str,
    mod7_integration_settings: Settings,
) -> None:
    """Verify /boundary-values, /pairwise, /reject, and mocked LLM rule candidate creation."""
    mod7_integration_settings.TEST_DATA_LLM_ENABLED = True
    candidate = LLMCandidateRulesOutput(
        rules=[
            BusinessRuleSpec(
                rule_id="discount_cap",
                rule_type="numeric_lte",
                description="Discount must not exceed 50",
                source_field="discount",
                threshold=50,
                source="llm_candidate",
                approved=False,
            )
        ]
    )
    app: FastAPI = create_app(mod7_integration_settings)
    app.state.test_data_llm_service = LLMService(
        mod7_integration_settings,
        provider=MockLLMProvider(responses=[json.dumps(candidate.model_dump(mode="json"))]),
    )

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            bva_res = await client.post(
                "/api/v1/test-data/boundary-values",
                json={
                    "fields": [
                        {
                            "field_key": "discount",
                            "semantic_type": "decimal",
                            "min_value": "0.00",
                            "max_value": "50.00",
                            "step": "0.01",
                            "decimal_places": 2,
                        }
                    ]
                },
            )
            assert bva_res.status_code == 200
            vals = [c["value"] for c in bva_res.json()["cases"]]
            assert "0.00" in vals and "50.00" in vals and "50.01" in vals

            pw_res = await client.post(
                "/api/v1/test-data/pairwise",
                json={
                    "factors": {
                        "role": ["admin", "viewer"],
                        "plan": ["free", "pro"],
                        "region": ["in", "eu"],
                    },
                    "excluded_combinations": [{"role": "viewer", "plan": "pro"}],
                    "max_combinations": 10,
                },
            )
            assert pw_res.status_code == 200
            assert pw_res.json()["coverage"]["excluded_incompatible_pairs"] == 1
            assert pw_res.json()["coverage"]["complete_coverage_achieved"] is True

            # Generate mixed dataset with mocked Groq rule interpretation -> must create unapproved LLM rule
            ds_res = await client.post(
                "/api/v1/test-data/datasets",
                headers={"X-Test-Data-Owner": "owner_b"},
                json={
                    "owner_id": "owner_b",
                    "name": "Mixed Rule Dataset",
                    "strategy": "mixed",
                    "max_rows": 6,
                    "requirements_text": "Discount must not exceed 50.",
                    "use_llm_for_rules": True,
                    "explicit_fields": [
                        {
                            "field_key": "discount",
                            "semantic_type": "decimal",
                            "required": True,
                            "min_value": "0.00",
                            "max_value": "50.00",
                            "step": "0.01",
                            "decimal_places": 2,
                        }
                    ],
                },
            )
            assert ds_res.status_code == 201
            ds_body = ds_res.json()
            assert ds_body["llm_calls_used"] == 1
            assert any(r["rule_id"] == "discount_cap" and r["approved"] is False for r in ds_body["business_rules"])

            rej_res = await client.post(
                f"/api/v1/test-data/datasets/{ds_body['id']}/reject",
                headers={"X-Test-Data-Owner": "owner_b"},
                json={"reviewer": "qa-lead", "comment": "Needs rule review"},
            )
            assert rej_res.status_code == 200
            assert rej_res.json()["approval_status"] == "rejected"
