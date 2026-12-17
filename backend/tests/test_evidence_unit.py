"""Comprehensive unit tests for Module 9 Intelligent Evidence Collection (0 Groq tokens)."""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from app.core.config import Settings, get_settings
from app.core.exceptions import ValidationError
from app.core.storage import ensure_storage_directories
from app.database.base import Base
from app.database.session import SessionLocal, dispose_engine, get_engine
from app.evidence.collectors import ConsoleCollector, NetworkCollector
from app.evidence.correlator import EventCorrelator
from app.evidence.filter import EvidenceFilter
from app.evidence.metrics import EvidenceMetricsCalculator
from app.evidence.redaction import RedactionService
from app.evidence.retention import RetentionManager
from app.evidence.service import EvidenceService
from app.evidence.storage_manager import ArtifactStorageManager, EvidenceQuotaExceededError
from app.evidence.timeline import TimelineBuilder
from app.models.application import Application
from app.models.discovery import DiscoveryRun
from app.models.evidence import (
    EvidenceArtifact,
    EvidenceCollectionError,
    EvidenceSession,
)
from app.models.execution import TestCaseExecution, TestExecution
from app.models.planning import TestPlan, TestPlanVersion
from app.schemas.browser import ConsoleEvent, NetworkEvent
from app.utils.datetime import utc_now


@pytest.fixture
def mod9_unit_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    db_path = tmp_path / "mod9_unit.db"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("EVIDENCE_MAX_ARTIFACT_MB", "1.0")
    monkeypatch.setenv("EVIDENCE_MAX_EXECUTION_MB", "2.0")
    monkeypatch.setenv("EVIDENCE_MAX_TOTAL_STORAGE_MB", "5.0")
    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


def _seed_execution(owner_id: str = "qa", status: str = "completed", failed_count: int = 0) -> tuple[str, str]:
    app_id = uuid.uuid4().hex
    disc_id = uuid.uuid4().hex
    plan_id = uuid.uuid4().hex
    ver_id = uuid.uuid4().hex
    exec_id = uuid.uuid4().hex
    with SessionLocal() as db:
        existing_app = db.query(Application).filter(Application.base_url == "http://127.0.0.1:8000").first()
        if existing_app is not None:
            app_id = existing_app.id
        else:
            db.add(Application(id=app_id, name="EvUnitApp", base_url="http://127.0.0.1:8000", origin="http://127.0.0.1:8000"))
            db.flush()
        db.add(
            DiscoveryRun(
                id=disc_id,
                application_id=app_id,
                target_url="http://127.0.0.1:8000",
                status="completed",
                max_pages=5,
                max_depth=1,
                max_duration_seconds=60,
            )
        )
        db.flush()
        db.add(
            TestPlan(
                id=plan_id,
                application_id=app_id,
                discovery_run_id=disc_id,
                owner_id=owner_id,
                name="Plan",
                status="approved",
                requirements_text="Verify.",
                current_version_number=1,
                approved_version_number=1,
            )
        )
        db.flush()
        db.add(
            TestPlanVersion(
                id=ver_id,
                test_plan_id=plan_id,
                version_number=1,
                snapshot_json={"test_cases": []},
                is_immutable=True,
                approved_by=owner_id,
            )
        )
        db.flush()
        db.add(
            TestExecution(
                id=exec_id,
                application_id=app_id,
                test_plan_id=plan_id,
                approved_version_id=ver_id,
                approved_version_number=1,
                owner_id=owner_id,
                thread_id=f"exec_{exec_id}",
                status=status,
                total_test_cases=1,
                failed_count=failed_count,
            )
        )
        db.commit()
    return app_id, exec_id


def test_redaction_service_masks_keys_headers_urls_and_acknowledges_limits() -> None:
    svc = RedactionService()
    payload = {
        "password": "MySecretPassword!",
        "Authorization": "Bearer jwt_secret_token_999",
        "cookie": "session_id=abc123",
        "url": "https://user:pass@example.com/login?token=secret123&page=1",
        "notes": "Connect via postgresql://admin:pw123@localhost:5432/db and key gsk_mySecretGroqKey999999",
    }
    redacted, summary = svc.redact_payload(payload)
    assert summary.applied is True
    assert summary.fields_redacted_count == 3
    assert summary.pattern_matches_masked >= 2
    assert redacted["password"] == "[REDACTED]"
    assert redacted["Authorization"] == "[REDACTED]"
    assert redacted["cookie"] == "[REDACTED]"
    assert "secret123" not in redacted["url"]
    assert "pass@" not in redacted["url"]
    assert "pw123" not in redacted["notes"]
    assert "gsk_mySecretGroqKey999999" not in redacted["notes"]
    assert "video and trace ZIPs remain restricted" in summary.note


def test_storage_manager_traversal_checksum_and_quotas(mod9_unit_settings: Settings) -> None:
    mgr = ArtifactStorageManager(mod9_unit_settings)
    with pytest.raises(ValidationError):
        mgr.resolve_safe_path("../escape.txt")
    with pytest.raises(ValidationError):
        mgr.resolve_safe_path("C:/Windows/System32/drivers/etc/hosts")

    _, rel, size, sha = mgr.write_bytes_atomic(
        application_id="app1",
        execution_id="exec1",
        subdir="dom_snapshots",
        filename="snap.json",
        data=b'{"ok":true}',
        current_execution_bytes=0,
    )
    assert rel == "evidence/app1/exec1/dom_snapshots/snap.json"
    assert size == 11
    assert len(sha) == 64
    assert mgr.resolve_safe_path(rel).is_file()

    # Artifact quota check (> 1MB)
    with pytest.raises(EvidenceQuotaExceededError):
        mgr.write_bytes_atomic(
            application_id="app1",
            execution_id="exec1",
            subdir="dom_snapshots",
            filename="huge.bin",
            data=b"x" * (1_200_000),
            current_execution_bytes=size,
        )

    # Execution quota check (> 2MB cumulative)
    with pytest.raises(EvidenceQuotaExceededError):
        mgr.write_bytes_atomic(
            application_id="app1",
            execution_id="exec1",
            subdir="dom_snapshots",
            filename="next.bin",
            data=b"y" * 900_000,
            current_execution_bytes=1_500_000,
        )


def test_console_network_correlator_filter_and_timeline(mod9_unit_settings: Settings) -> None:
    red = RedactionService()
    con_coll = ConsoleCollector(mod9_unit_settings, red)
    net_coll = NetworkCollector(mod9_unit_settings, red)
    corr = EventCorrelator()
    flt = EvidenceFilter()
    tl = TimelineBuilder(mod9_unit_settings, red)

    now = utc_now()
    c_raw = [
        ConsoleEvent(
            event_type="console_warning",
            message="Warning token Bearer abc_secret_999",
            source="https://app.local/main.js?token=sec",
            occurrence_count=3,
            first_seen_at=now,
            last_seen_at=now,
            sequence_id=2,
            timestamp=now,
        ),
        ConsoleEvent(
            event_type="console_info",
            message="Info ready",
            occurrence_count=1,
            first_seen_at=now,
            last_seen_at=now,
            sequence_id=3,
            timestamp=now,
        ),
    ]
    c_items = con_coll.collect_since(c_raw, since_seq=0)
    assert len(c_items) == 2
    assert "abc_secret_999" not in c_items[0]["message"]
    assert "sec" not in (c_items[0]["source"] or "")
    assert c_items[0]["occurrence_count"] == 3

    n_raw = [
        NetworkEvent(
            event_type="http_error",
            request_id="req_exp_400",
            method="POST",
            url="https://app.local/api/validate",
            endpoint_path="/api/validate",
            status_code=400,
            resource_type="fetch",
            sequence_id=5,
            timestamp=now,
        ),
        NetworkEvent(
            event_type="http_error",
            request_id="req_unexp_500",
            method="POST",
            url="https://app.local/api/save",
            endpoint_path="/api/save",
            status_code=500,
            resource_type="fetch",
            sequence_id=6,
            timestamp=now,
        ),
        NetworkEvent(
            event_type="http_response",
            request_id="req_poll",
            method="GET",
            url="https://app.local/api/heartbeat",
            endpoint_path="/api/heartbeat",
            status_code=200,
            resource_type="fetch",
            sequence_id=9,
            timestamp=now,
        ),
        NetworkEvent(
            event_type="request_cancelled",
            request_id="req_cancel",
            method="GET",
            url="https://app.local/api/slow",
            endpoint_path="/api/slow",
            resource_type="xhr",
            failure_reason="net::ERR_ABORTED",
            sequence_id=10,
            timestamp=now,
        ),
        NetworkEvent(
            event_type="request_incomplete",
            request_id="req_inc",
            method="POST",
            url="https://app.local/api/delayed",
            endpoint_path="/api/delayed",
            resource_type="fetch",
            incomplete=True,
            sequence_id=15,
            timestamp=now,
        ),
    ]
    n_items = net_coll.collect_since(
        n_raw, since_seq=0, expected_error_endpoints={("/api/validate", 400)}
    )
    cats = {e["request_id"]: e["status_category"] for e in n_items}
    assert cats["req_exp_400"] == "expected_http_error"
    assert cats["req_unexp_500"] == "unexpected_http_error"
    assert cats["req_poll"] == "success"
    assert cats["req_cancel"] == "cancelled"
    assert cats["req_inc"] == "incomplete"

    windows = [{"step_order": 1, "action": "click", "net_seq_start": 4, "net_seq_end": 7, "console_seq_start": 1, "console_seq_end": 3}]
    corr_net, links = corr.correlate_network_events_to_steps(
        network_events=n_items, step_windows=windows, test_case_id="tc1"
    )
    link_map = {lk["target_id"]: lk for lk in links}
    assert link_map["req_exp_400"]["correlation_type"] == "step_boundary"
    assert link_map["req_poll"]["correlation_type"] == "unassigned"  # Polling stays unassigned!
    assert link_map["req_inc"]["correlation_type"] == "inferred_temporal"

    filtered, decision = flt.filter_network_events(
        corr_net, exclude_background_polling=True, contradictory_endpoints={"/api/save"}
    )
    req_ids_kept = {e["request_id"] for e in filtered}
    assert "req_poll" not in req_ids_kept
    assert "req_unexp_500" in req_ids_kept
    assert "req_inc" in req_ids_kept
    assert decision.preserved_contradictory_count == 1

    t1 = tl.build_entry(event_type="step_started", summary="S1", timestamp_utc=now, test_case_id="tc1", step_order=1)
    t2 = tl.build_entry(event_type="browser_action", summary="S2", timestamp_utc=now, test_case_id="tc1", step_order=1)
    assert t2["sequence_id"] > t1["sequence_id"]


def test_retention_protects_active_executions_and_purges_passed_videos(mod9_unit_settings: Settings) -> None:
    app_id, active_exec_id = _seed_execution(owner_id="qa_ret", status="running")
    _, passed_exec_id = _seed_execution(owner_id="qa_ret", status="completed", failed_count=0)
    _, expired_exec_id = _seed_execution(owner_id="qa_ret", status="completed", failed_count=1)

    mgr = ArtifactStorageManager(mod9_unit_settings)
    ret = RetentionManager(mod9_unit_settings, mgr)

    _, act_rel, act_sz, act_sha = mgr.write_bytes_atomic(
        application_id=app_id, execution_id=active_exec_id, subdir="screenshots", filename="act.png", data=b"png1"
    )
    _, vid_rel, vid_sz, vid_sha = mgr.write_bytes_atomic(
        application_id=app_id, execution_id=passed_exec_id, subdir="video", filename="pass.webm", data=b"webm123"
    )
    _, exp_rel, exp_sz, exp_sha = mgr.write_bytes_atomic(
        application_id=app_id, execution_id=expired_exec_id, subdir="screenshots", filename="old.png", data=b"oldpng"
    )

    with SessionLocal() as db:
        for eid, art_type, rel, sz, sha, exp in (
            (active_exec_id, "screenshot", act_rel, act_sz, act_sha, utc_now() - timedelta(days=10)),
            (passed_exec_id, "video", vid_rel, vid_sz, vid_sha, utc_now() + timedelta(days=10)),
            (expired_exec_id, "screenshot", exp_rel, exp_sz, exp_sha, utc_now() - timedelta(days=1)),
        ):
            s = EvidenceSession(execution_id=eid, application_id=app_id, owner_id="qa_ret", status="completed")
            db.add(s)
            db.flush()
            db.add(
                EvidenceArtifact(
                    evidence_session_id=s.id,
                    execution_id=eid,
                    application_id=app_id,
                    owner_id="qa_ret",
                    artifact_type=art_type,
                    trigger_reason="test",
                    relative_path=rel,
                    filename=Path(rel).name,
                    mime_type="application/octet-stream",
                    size_bytes=sz,
                    sha256_checksum=sha,
                    expires_at=exp,
                )
            )
        db.commit()

        recs = ret.apply_retention(
            db, owner_id="qa_ret", active_execution_ids={active_exec_id}, purge_passed_videos=True, purge_expired=True
        )
        db.commit()
        by_exec = {r.execution_id: r for r in recs}
        assert by_exec[active_exec_id].status == "skipped_active_execution"
        assert mgr.resolve_safe_path(act_rel).is_file()  # Active execution artifact untouched!
        assert by_exec[passed_exec_id].policy_action == "cleanup_passed_video"
        assert not mgr.resolve_safe_path(vid_rel).exists()
        assert by_exec[expired_exec_id].policy_action == "cleanup_expired"
        assert not mgr.resolve_safe_path(exp_rel).exists()


@pytest.mark.asyncio
async def test_non_fatal_collector_error_isolation_and_zero_denominator_metrics(mod9_unit_settings: Settings) -> None:
    # 1. Zero-denominator safety on empty database
    with SessionLocal() as db:
        empty_metrics = EvidenceMetricsCalculator.compute(db, owner_id="nobody")
        assert empty_metrics.failure_screenshot_coverage_rate == 0.0
        assert empty_metrics.collection_error_rate == 0.0

    # 2. Broken screenshot adapter must NOT crash or alter test verdict; records EvidenceCollectionError cleanly
    app_id, exec_id = _seed_execution(owner_id="qa_err", status="completed", failed_count=1)
    svc = EvidenceService(mod9_unit_settings)
    svc.start_execution_session(execution_id=exec_id, application_id=app_id, owner_id="qa_err")

    class BrokenShotAdapter:
        async def capture_evidence_screenshot(self, *args, **kwargs):
            _ = (args, kwargs)
            raise RuntimeError("Simulated disk/renderer error")

    shot = await svc.capture_screenshot_artifact(
        browser_adapter=BrokenShotAdapter(),
        browser_session_id="sess_1",
        execution_id=exec_id,
        owner_id="qa_err",
        trigger_reason="action_failure",
        test_case_id="tc_1",
        step_order=1,
    )
    assert shot is None  # Did not raise!
    svc.finalize_execution_session(execution_id=exec_id, final_status="completed", has_failures=True)

    with SessionLocal() as db:
        errs = db.query(EvidenceCollectionError).filter(EvidenceCollectionError.execution_id == exec_id).all()
        assert len(errs) == 1
        assert errs[0].error_code == "SCREENSHOT_CAPTURE_FAILED"
        sess = db.query(EvidenceSession).filter(EvidenceSession.execution_id == exec_id).first()
        assert sess is not None and sess.status == "partial"
