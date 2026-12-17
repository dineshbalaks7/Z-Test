"""End-to-end Playwright + LangGraph integration tests for Module 9 Evidence Collection (0 Groq tokens)."""

import asyncio
from collections.abc import Iterator
import io
import json
from pathlib import Path
import uuid
import zipfile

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
from app.models.evidence import EvidenceArtifact
from app.models.planning import TestPlan as TestPlanModel, TestPlanVersion as TestPlanVersionModel
from tests.fixtures.evidence_site_server import EvidenceSiteState, run_evidence_test_site


@pytest.fixture(scope="module")
def evidence_site() -> Iterator[tuple[str, EvidenceSiteState]]:
    with run_evidence_test_site() as site:
        yield site


@pytest.fixture
def mod9_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    evidence_site: tuple[str, EvidenceSiteState],
) -> Settings:
    base_url, _ = evidence_site
    db_path = tmp_path / "mod9_int.db"
    storage_dir = tmp_path / "storage"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{base_url}"]')
    monkeypatch.setenv("AGENT_MAX_STEPS", "60")
    monkeypatch.setenv("AGENT_MAX_RETRIES", "2")
    monkeypatch.setenv("AGENT_MAX_EXECUTION_SECONDS", "120")
    monkeypatch.setenv("AGENT_MAX_CONCURRENT_EXECUTIONS", "1")
    monkeypatch.setenv("EXECUTION_ISOLATION_MODE", "shared_session")
    monkeypatch.setenv("EVIDENCE_ENABLED", "true")
    monkeypatch.setenv("EVIDENCE_SCREENSHOT_MODE", "failures_and_healing")
    monkeypatch.setenv("EVIDENCE_SCREENSHOT_MASK_SENSITIVE", "true")
    monkeypatch.setenv("EVIDENCE_VIDEO_ENABLED", "false")
    monkeypatch.setenv("EVIDENCE_TRACE_ENABLED", "false")
    monkeypatch.setenv("EVIDENCE_EXPORT_INCLUDE_RESTRICTED", "false")
    monkeypatch.setenv("HEALING_ENABLED", "true")
    monkeypatch.setenv("HEALING_LLM_ENABLED", "false")
    monkeypatch.setenv("HEALING_REQUIRE_ASSERTION_VERIFICATION", "true")
    monkeypatch.setenv("HEALING_REQUIRE_APPROVAL_FOR_STATE_CHANGES", "false")
    monkeypatch.setenv("ASSERTION_DEFAULT_TIMEOUT_MS", "2000")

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
    raise AssertionError("Module 9 execution timed out.")


def _seed_plan(*, base_url: str, owner_id: str, cases: list[dict]) -> str:
    app_id = uuid.uuid4().hex
    disc_id = uuid.uuid4().hex
    plan_id = uuid.uuid4().hex
    ver_id = uuid.uuid4().hex
    with SessionLocal() as db:
        app_row = db.query(Application).filter(Application.base_url == base_url).first()
        if app_row is None:
            app_row = Application(id=app_id, name="EvidenceApp", base_url=base_url, origin=base_url)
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
                name="Module 9 E2E Plan",
                status="approved",
                requirements_text="Verify screenshots, traces, video, redaction, network, console, healing, and bundles.",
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
                    "test_cases": cases,
                },
                is_immutable=True,
                approved_by=owner_id,
            )
        )
        db.commit()
    return plan_id


@pytest.mark.asyncio
async def test_full_evidence_pipeline_trace_video_redaction_healing_and_bundle_export(
    evidence_site: tuple[str, EvidenceSiteState],
    mod9_settings: Settings,
) -> None:
    """
    Exercise real Playwright execution capturing:
    - Trace ZIP & fail-retained video when enabled via request policy
    - Masked password screenshot & secret-free DOM failure snapshot
    - Expected HTTP 400 (negative check) vs unexpected HTTP 500 + contradictory UI assertion
    - Deduplicated console errors, JS pageerror, and background polling correlation
    - Self-healing before/after screenshots & timeline events
    - Bundle ZIP export omitting restricted files by default + RCA context JSON + cross-owner 403
    """
    base_url, site_state = evidence_site
    owner_id = "qa_m9_owner"

    cases = [
        # Case 1: Redirect + expected negative 400 -> PASSES cleanly
        {
            "id": "tc_neg_and_redir",
            "title": "Follows redirect and handles expected negative 400 response",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/api/redir"},
                {"step_order": 2, "action": "navigate", "url": f"{base_url}/secure-form"},
                {"step_order": 3, "action": "click", "locator": {"strategy": "test_id", "value": "bad-req-btn"}},
            ],
            "assertions": [
                {"id": "a_neg_text", "assertion_type": "text_exact", "locator": {"strategy": "test_id", "value": "neg-banner"}, "expected_value": "Validation HTTP 400"},
                {"id": "a_http_400", "assertion_type": "http_status", "expected_method": "POST", "expected_endpoint": "/api/validate-bad", "expected_status": 400, "validation_layer": "network"},
            ],
        },
        # Case 2: Enters sensitive password + triggers contradictory UI ("Settings Saved OK") vs HTTP 500 -> FAILS
        {
            "id": "tc_contradictory_fail",
            "title": "Captures masked failure screenshot, DOM snapshot, and contradictory HTTP 500 evidence",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/secure-form"},
                {"step_order": 2, "action": "fill", "locator": {"strategy": "label", "value": "Account User"}, "input_value": "alice_qa"},
                {"step_order": 3, "action": "fill", "locator": {"strategy": "label", "value": "Account Password"}, "test_data_ref": "secret://cred_pw"},
                {"step_order": 4, "action": "click", "locator": {"strategy": "test_id", "value": "save-contradictory-btn"}},
            ],
            "assertions": [
                {"id": "a_ui_ok", "assertion_type": "text_exact", "locator": {"strategy": "test_id", "value": "save-banner"}, "expected_value": "Settings Saved OK", "critical": False},
                {"id": "a_http_200", "assertion_type": "http_status", "expected_method": "POST", "expected_endpoint": "/api/save-contradictory", "expected_status": 200, "validation_layer": "network", "critical": True},
            ],
        },
        # Case 3: Console & pageerror telemetry + Self-healing button
        {
            "id": "tc_console_and_heal",
            "title": "Captures deduplicated console warnings, JS pageerror, and healing screenshots",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": f"{base_url}/telemetry-lab"},
                {"step_order": 2, "action": "click", "locator": {"strategy": "test_id", "value": "emit-telemetry-btn"}},
                {"step_order": 3, "action": "navigate", "url": f"{base_url}/evolved"},
                {
                    "step_order": 4,
                    "action": "click",
                    "locator": {"strategy": "css", "value": "#old-confirm-v1"},
                    "element_fingerprint": {
                        "html_tag": "button",
                        "semantic_role": "button",
                        "accessible_name": "Confirm Profile Update",
                        "visible_text": "Confirm Profile Update",
                        "form_context": "evolve-form",
                        "page_url": f"{base_url}/evolved",
                    },
                },
            ],
            "assertions": [
                {"id": "a_evolved", "assertion_type": "text_exact", "locator": {"strategy": "test_id", "value": "evolve-status"}, "expected_value": "Profile Updated", "critical": True},
            ],
        },
    ]

    plan_fail_id = _seed_plan(base_url=base_url, owner_id=owner_id, cases=cases)
    plan_pass_id = _seed_plan(base_url=base_url, owner_id=owner_id, cases=[cases[0]])

    app: FastAPI = create_app(mod9_settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # --- 1. Execution with failures + video + trace + healing ---
            start_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan_fail_id,
                    "owner_id": owner_id,
                    "test_account_credentials": {"cred_pw": "UltraSecretPassword!777"},
                    "evidence_policy": {"video_enabled": True, "trace_enabled": True},
                },
            )
            assert start_res.status_code == 202
            exec_id = start_res.json()["id"]
            done = await _wait_exec(client, exec_id, owner_id)
            assert done["status"] == "completed"
            assert done["passed_count"] == 2  # Case 1 and Case 3 pass!
            assert done["failed_count"] == 1  # Case 2 fails due to unexpected HTTP 500!

            # Evidence session summary
            sess_res = await client.get(f"/api/v1/evidence/executions/{exec_id}/session", headers={"X-Execution-Owner": owner_id})
            assert sess_res.status_code == 200
            sess_data = sess_res.json()
            assert sess_data["video_enabled"] is True
            assert sess_data["trace_enabled"] is True
            assert sess_data["status"] == "completed"

            # Artifacts: screenshots (assertion failure + healing before/after), dom_snapshot, video, trace
            arts_res = await client.get(f"/api/v1/evidence/executions/{exec_id}/artifacts", headers={"X-Execution-Owner": owner_id})
            assert arts_res.status_code == 200
            arts = arts_res.json()
            art_types = {a["artifact_type"] for a in arts}
            assert {"screenshot", "dom_snapshot", "video", "trace"}.issubset(art_types)

            # Restricted download blocked by default, permitted with allow_restricted=true for owner, 403 for intruder
            trace_art = next(a for a in arts if a["artifact_type"] == "trace")
            vid_art = next(a for a in arts if a["artifact_type"] == "video")
            assert (await client.get(f"/api/v1/evidence/artifacts/{trace_art['id']}/download", headers={"X-Execution-Owner": owner_id})).status_code == 403
            trace_dl = await client.get(f"/api/v1/evidence/artifacts/{trace_art['id']}/download?allow_restricted=true", headers={"X-Execution-Owner": owner_id})
            assert trace_dl.status_code == 200
            assert len(trace_dl.content) > 100
            assert (await client.get(f"/api/v1/evidence/artifacts/{vid_art['id']}/download?allow_restricted=true", headers={"X-Execution-Owner": "intruder"})).status_code == 403

            # DOM snapshot exists and is strictly redacted
            dom_art = next(a for a in arts if a["artifact_type"] == "dom_snapshot")
            dom_dl = await client.get(f"/api/v1/evidence/artifacts/{dom_art['id']}/download", headers={"X-Execution-Owner": owner_id})
            assert dom_dl.status_code == 200
            dom_text = dom_dl.text
            assert "UltraSecretPassword!777" not in dom_text
            assert "<!doctype html>" not in dom_text.lower()

            # Network events: expected 400 vs unexpected 500 vs heartbeat polling
            net_res = await client.get(f"/api/v1/evidence/executions/{exec_id}/network", headers={"X-Execution-Owner": owner_id})
            assert net_res.status_code == 200
            net_evs = net_res.json()
            assert any(e["endpoint_path"] == "/api/validate-bad" and e["status_category"] == "expected_http_error" for e in net_evs)
            assert any(e["endpoint_path"] == "/api/save-contradictory" and e["status_category"] == "unexpected_http_error" for e in net_evs)
            assert any(e["endpoint_path"] == "/api/heartbeat" and e["is_background_polling"] is True for e in net_evs)
            assert "top_secret_jwt_abc" not in json.dumps(net_evs)
            assert "gsk_supersecret" not in json.dumps(net_evs)

            # Console events: deduplication + redaction + pageerror
            con_res = await client.get(f"/api/v1/evidence/executions/{exec_id}/console", headers={"X-Execution-Owner": owner_id})
            assert con_res.status_code == 200
            con_evs = con_res.json()
            con_dump = json.dumps(con_evs)
            assert "sk-secretkey999999999999" not in con_dump
            assert "UltraSecretPassword!777" not in con_dump
            dup_warns = [c for c in con_evs if "Repeating deprecation notice" in c["message"]]
            assert len(dup_warns) == 1
            assert dup_warns[0]["occurrence_count"] == 2
            assert any(c["event_type"] == "pageerror" for c in con_evs)

            # Timeline ordering strictly monotonic
            tl_res = await client.get(f"/api/v1/evidence/executions/{exec_id}/timeline", headers={"X-Execution-Owner": owner_id})
            assert tl_res.status_code == 200
            tl_evs = tl_res.json()
            seqs = [t["sequence_id"] for t in tl_evs]
            assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
            ev_types = {t["event_type"] for t in tl_evs}
            assert {"execution_started", "browser_session_created", "test_started", "step_started", "browser_action", "assertion_failed", "recovery_attempted", "recovery_completed", "screenshot_captured", "test_completed", "browser_resources_released"}.issubset(ev_types)

            # Module 10 RCA context + ZIP Bundle Export (restricted omitted by default!)
            rca_res = await client.get(f"/api/v1/evidence/executions/{exec_id}/rca-context?test_case_id=tc_contradictory_fail", headers={"X-Execution-Owner": owner_id})
            assert rca_res.status_code == 200
            rca = rca_res.json()
            assert len(rca["failed_assertions"]) >= 1
            assert len(rca["contradictory_evidence"]) >= 1
            assert len(rca["unexpected_http_errors"]) >= 1
            assert "UltraSecretPassword!777" not in json.dumps(rca)

            bun_res = await client.post(
                f"/api/v1/evidence/executions/{exec_id}/bundles",
                headers={"X-Execution-Owner": owner_id},
                json={"include_restricted": False, "export_zip": True},
            )
            assert bun_res.status_code == 201
            bun = bun_res.json()
            zip_id = bun["zip_artifact_id"]
            assert zip_id is not None
            zip_dl = await client.get(f"/api/v1/evidence/artifacts/{zip_id}/download", headers={"X-Execution-Owner": owner_id})
            assert zip_dl.status_code == 200
            with zipfile.ZipFile(io.BytesIO(zip_dl.content), "r") as zf:
                names = set(zf.namelist())
                assert {"manifest.json", "rca_context.json", "timeline.json", "network_events.json", "console_events.json"}.issubset(names)
                assert not any(n.startswith("artifacts/video/") or n.startswith("artifacts/trace/") for n in names)

            # Metrics check
            met_res = await client.get(f"/api/v1/evidence/metrics?execution_id={exec_id}", headers={"X-Execution-Owner": owner_id})
            assert met_res.status_code == 200
            met = met_res.json()
            assert met["failure_screenshot_coverage_rate"] == 1.0
            assert met["unexpected_http_error_count"] >= 1
            assert met["collection_error_count"] == 0

            # --- 2. Passing execution with video_enabled=True purges passed video automatically ---
            pass_res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={
                    "test_plan_id": plan_pass_id,
                    "owner_id": owner_id,
                    "evidence_policy": {"video_enabled": True, "video_retain_on_pass": False},
                },
            )
            assert pass_res.status_code == 202
            pass_id = pass_res.json()["id"]
            pass_done = await _wait_exec(client, pass_id, owner_id)
            assert pass_done["failed_count"] == 0 and pass_done["passed_count"] == 1

            pass_arts = (await client.get(f"/api/v1/evidence/executions/{pass_id}/artifacts", headers={"X-Execution-Owner": owner_id})).json()
            assert not any(a["artifact_type"] == "video" for a in pass_arts)
            ret_recs = (await client.get(f"/api/v1/evidence/retention/records?execution_id={pass_id}", headers={"X-Execution-Owner": owner_id})).json()
            assert any(r["policy_action"] == "cleanup_passed_video" for r in ret_recs)

    # Double-check zero leaked raw password anywhere in DB metadata
    with SessionLocal() as db:
        for row in db.query(EvidenceArtifact).all():
            assert "UltraSecretPassword!777" not in json.dumps(row.metadata_json)


@pytest.mark.asyncio
async def test_evidence_quota_breach_does_not_corrupt_test_verdict(
    evidence_site: tuple[str, EvidenceSiteState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify quota exceedance sets quota_breached=True and logs EvidenceCollectionError cleanly without breaking test execution."""
    base_url, _ = evidence_site
    db_path = tmp_path / "mod9_quota.db"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", f'["{base_url}"]')
    monkeypatch.setenv("EVIDENCE_MAX_ARTIFACT_MB", "0.0005")  # ~500 bytes triggers quota failure
    monkeypatch.setenv("EVIDENCE_MAX_EXECUTION_MB", "0.001")
    monkeypatch.setenv("EVIDENCE_MAX_TOTAL_STORAGE_MB", "1.0")
    monkeypatch.setenv("EVIDENCE_SCREENSHOT_MODE", "all_steps")
    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())

    owner_id = "qa_quota"
    plan_id = _seed_plan(
        base_url=base_url,
        owner_id=owner_id,
        cases=[
            {
                "id": "tc_quota_pass",
                "title": "Passing test despite evidence quota limit",
                "risk_level": "low",
                "steps": [{"step_order": 1, "action": "navigate", "url": f"{base_url}/"}],
                "assertions": [{"id": "a_title", "assertion_type": "expected_title", "expected_value": "Z-Test Evidence Portal"}],
            }
        ],
    )
    app: FastAPI = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            res = await client.post(
                "/api/v1/executions",
                headers={"X-Execution-Owner": owner_id},
                json={"test_plan_id": plan_id, "owner_id": owner_id},
            )
            assert res.status_code == 202
            exec_id = res.json()["id"]
            done = await _wait_exec(client, exec_id, owner_id)
            assert done["status"] == "completed"
            assert done["passed_count"] == 1  # Functional test verdict intact!

            sess = (await client.get(f"/api/v1/evidence/executions/{exec_id}/session", headers={"X-Execution-Owner": owner_id})).json()
            assert sess["quota_breached"] is True
            assert sess["status"] == "partial"

            errs = (await client.get(f"/api/v1/evidence/executions/{exec_id}/errors", headers={"X-Execution-Owner": owner_id})).json()
            assert any(e["error_code"] == "EVIDENCE_QUOTA_EXCEEDED" for e in errs)
