"""Comprehensive unit tests for Module 5 LangGraph agent orchestration (0 Groq tokens)."""

import asyncio
from datetime import timedelta
import json
from pathlib import Path
from typing import Any
import uuid

from langgraph.types import Command
import pytest
from sqlalchemy.orm import Session

from app.agents.assertions import Module5AssertionEvaluator
from app.agents.checkpointer import SQLiteCheckpointSaver, resolve_checkpoint_db_path
from app.agents.graph import build_execution_graph, get_graph_mermaid
from app.agents.runtime import BaseExecutionBrowserAdapter
from app.agents.state import AgentOrchestrationState
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    ExecutionAccessDeniedError,
    ExecutionLimitError,
    ExecutionStateError,
    PlanApprovalError,
)
from app.core.storage import ensure_storage_directories
from app.database.base import Base
from app.database.session import SessionLocal, dispose_engine, get_engine
from app.models.application import Application
from app.models.discovery import DiscoveryRun
from app.models.execution import ExecutionApprovalRequest, TestExecution as TestExecutionModel
from app.models.planning import TestPlan as TestPlanModel, TestPlanVersion as TestPlanVersionModel
from app.schemas.browser import LocatorSpec
from app.schemas.execution import (
    ApprovalDecisionRequest,
    ResumeExecutionRequest,
    StartExecutionRequest,
)
from app.services.execution_service import ExecutionCoordinator, ExecutionService
from app.utils.datetime import utc_now


class MockExecutionBrowserAdapter(BaseExecutionBrowserAdapter):
    """Deterministic in-memory browser adapter recording calls and scripting failures."""

    def __init__(self, scripted_behaviors: list[dict[str, Any]] | None = None) -> None:
        self.created_sessions: list[str] = []
        self.closed_sessions: list[str] = []
        self.active_sessions: set[str] = set()
        self.calls: list[dict[str, Any]] = []
        self.scripted_behaviors: list[dict[str, Any]] = list(scripted_behaviors or [])
        self.current_url: str = "http://127.0.0.1:8000/"
        self.current_title: str = "Home"
        self.visible_text: str = "Welcome QA User"
        self.fail_on_session_missing: bool = False

    async def create_session(self, *, owner_id: str) -> str:
        sid = f"mock_sess_{len(self.created_sessions) + 1}_{owner_id}"
        self.created_sessions.append(sid)
        self.active_sessions.add(sid)
        return sid

    async def close_session(self, session_id: str, *, owner_id: str) -> None:
        self.active_sessions.discard(session_id)
        if session_id not in self.closed_sessions:
            self.closed_sessions.append(session_id)

    async def observe(self, session_id: str, *, owner_id: str) -> dict[str, Any]:
        if self.fail_on_session_missing and session_id not in self.active_sessions:
            raise RuntimeError(f"Browser session '{session_id}' was not found or expired.")
        self.calls.append({"kind": "observe", "session_id": session_id})
        return {
            "observation_id": f"obs_{len(self.calls)}",
            "url": self.current_url,
            "title": self.current_title,
            "navigation_generation": 1,
            "element_count": 3,
        }

    async def execute_action(
        self,
        *,
        session_id: str,
        owner_id: str,
        action: str,
        locator: LocatorSpec | None = None,
        url: str | None = None,
        value: str | None = None,
        key: str | None = None,
        attribute: str | None = None,
        scroll_x: int = 0,
        scroll_y: int = 500,
        wait_state: str = "visible",
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        if self.fail_on_session_missing and session_id not in self.active_sessions:
            return {
                "action": action,
                "status": "error",
                "session_id": session_id,
                "duration_ms": 1.0,
                "data": {},
                "error_code": "BROWSER_UNAVAILABLE",
                "error_message": f"Session '{session_id}' closed after restart.",
            }

        self.calls.append(
            {
                "kind": "action",
                "session_id": session_id,
                "action": action,
                "url": url,
                "value": value,
                "locator": locator.model_dump() if locator else None,
            }
        )

        # Pop scripted override if matching action or catch-all
        for i, rule in enumerate(self.scripted_behaviors):
            target_action = rule.get("action")
            if target_action is None or target_action == action:
                self.scripted_behaviors.pop(i)
                delay = float(rule.get("delay_s", 0.0))
                if delay > 0:
                    await asyncio.sleep(delay)
                if rule.get("raise_exc"):
                    raise RuntimeError(str(rule["raise_exc"]))
                return dict(rule["result"])

        if action == "navigate" and url:
            self.current_url = url
            self.current_title = "Login Page" if "/login" in url else "Items Page"
            return {
                "action": "navigate",
                "status": "success",
                "session_id": session_id,
                "duration_ms": 5.0,
                "data": {"url": self.current_url, "title": self.current_title},
                "error_code": None,
                "error_message": None,
            }
        if action == "get_url":
            return {
                "action": "get_url",
                "status": "success",
                "session_id": session_id,
                "duration_ms": 1.0,
                "data": {"url": self.current_url},
                "error_code": None,
                "error_message": None,
            }
        if action == "get_title":
            return {
                "action": "get_title",
                "status": "success",
                "session_id": session_id,
                "duration_ms": 1.0,
                "data": {"title": self.current_title},
                "error_code": None,
                "error_message": None,
            }
        if action == "is_visible":
            return {
                "action": "is_visible",
                "status": "success",
                "session_id": session_id,
                "duration_ms": 1.0,
                "data": {"visible": True},
                "error_code": None,
                "error_message": None,
            }
        if action == "read_text":
            return {
                "action": "read_text",
                "status": "success",
                "session_id": session_id,
                "duration_ms": 1.0,
                "data": {"text": self.visible_text},
                "error_code": None,
                "error_message": None,
            }
        return {
            "action": action,
            "status": "success",
            "session_id": session_id,
            "duration_ms": 3.0,
            "data": {"url": self.current_url, "value_length": len(value) if value else 0},
            "error_code": None,
            "error_message": None,
        }


@pytest.fixture
def unit_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Isolated SQLite + storage settings for Module 5 orchestration unit tests."""
    db_path = tmp_path / "exec_unit.db"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("BROWSER_ALLOW_LOCALHOST", "true")
    monkeypatch.setenv("BROWSER_ALLOWED_ORIGINS", '["http://127.0.0.1:8000"]')
    monkeypatch.setenv("AGENT_MAX_STEPS", "50")
    monkeypatch.setenv("AGENT_MAX_RETRIES", "2")
    monkeypatch.setenv("AGENT_MAX_EXECUTION_SECONDS", "60")
    monkeypatch.setenv("AGENT_MAX_CONCURRENT_EXECUTIONS", "1")
    monkeypatch.setenv("AGENT_CHECKPOINT_ENABLED", "true")
    monkeypatch.setenv("AGENT_APPROVAL_TIMEOUT_SECONDS", "300")
    monkeypatch.setenv("AGENT_MAX_GRAPH_ITERATIONS", "500")

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


def _seed_approved_plan(
    db: Session,
    *,
    owner_id: str = "qa_owner",
    plan_status: str = "approved",
    test_cases: list[dict[str, Any]] | None = None,
) -> tuple[str, str, str]:
    app_id = uuid.uuid4().hex
    disc_id = uuid.uuid4().hex
    plan_id = uuid.uuid4().hex
    ver_id = uuid.uuid4().hex

    base_url = "http://127.0.0.1:8000"
    app_row = db.query(Application).filter(Application.base_url == base_url).first()
    if app_row is None:
        app_row = Application(
            id=app_id,
            name="Unit Test App",
            base_url=base_url,
            origin=base_url,
        )
        db.add(app_row)
        db.flush()
    else:
        app_id = app_row.id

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
    default_cases = test_cases if test_cases is not None else [
        {
            "id": "tc_login_1",
            "title": "Navigate to login and enter secret password",
            "category": "functional",
            "priority": "high",
            "risk_level": "low",
            "risk_reasons": [],
            "requires_approval": False,
            "steps": [
                {
                    "step_order": 1,
                    "action": "navigate",
                    "description": "Open login",
                    "url": "http://127.0.0.1:8000/login",
                },
                {
                    "step_order": 2,
                    "action": "fill",
                    "description": "Enter username",
                    "locator": {"strategy": "label", "value": "Username"},
                    "input_value": "qa_user",
                },
                {
                    "step_order": 3,
                    "action": "fill",
                    "description": "Enter password from vault",
                    "locator": {"strategy": "label", "value": "Password"},
                    "test_data_ref": "secret://qa_password",
                },
            ],
            "assertions": [
                {
                    "id": "assert_1",
                    "assertion_type": "expected_url",
                    "expected_value": "/login",
                    "match_mode": "contains",
                    "supported_by_current_engine": True,
                }
            ],
        }
    ]
    snapshot = {
        "test_plan_id": plan_id,
        "application_id": app_id,
        "discovery_run_id": disc_id,
        "base_url": "http://127.0.0.1:8000",
        "version_number": 1,
        "test_cases": default_cases,
    }
    plan_row = TestPlanModel(
        id=plan_id,
        application_id=app_id,
        discovery_run_id=disc_id,
        owner_id=owner_id,
        name="Unit Test Plan",
        status=plan_status,
        requirements_text="Verify login works.",
        approved_version_number=1 if plan_status == "approved" else None,
    )
    db.add(plan_row)
    db.flush()

    ver_row = TestPlanVersionModel(
        id=ver_id,
        test_plan_id=plan_id,
        version_number=1,
        is_immutable=True,
        snapshot_json=snapshot,
        approved_by=owner_id,
    )
    db.add(ver_row)
    db.commit()
    return app_id, plan_id, ver_id


def test_graph_compilation_and_mermaid() -> None:
    """Verify all 16 orchestration nodes compile cleanly and render Mermaid."""
    compiled = build_execution_graph()
    node_names = set(compiled.get_graph().nodes.keys())
    expected = {
        "validate_plan",
        "initialize_execution",
        "create_browser_session",
        "select_test_case",
        "observe_page",
        "select_action",
        "validate_action",
        "execute_action",
        "evaluate_action",
        "classify_failure",
        "recovery",
        "advance_step",
        "assertion",
        "store_result",
        "finalize_execution",
        "cleanup",
    }
    assert expected.issubset(node_names)
    mermaid = get_graph_mermaid(compiled)
    assert "validate_plan" in mermaid
    assert "cleanup" in mermaid


@pytest.mark.asyncio
async def test_successful_multi_case_execution_checkpoint_and_secret_protection(
    unit_settings: Settings,
) -> None:
    """Run multi-case approved plan, verify checkpointing, secret isolation, and browser cleanup."""
    mock_adapter = MockExecutionBrowserAdapter()
    coordinator = ExecutionCoordinator(unit_settings, browser_adapter=mock_adapter)
    cases = [
        {
            "id": "tc_1",
            "title": "Login Form Fill",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": "http://127.0.0.1:8000/login"},
                {
                    "step_order": 2,
                    "action": "fill",
                    "locator": {"strategy": "label", "value": "Password"},
                    "test_data_ref": "secret://qa_password",
                },
            ],
            "assertions": [
                {
                    "id": "a1",
                    "assertion_type": "expected_url",
                    "expected_value": "/login",
                    "match_mode": "contains",
                    "supported_by_current_engine": True,
                }
            ],
        },
        {
            "id": "tc_2",
            "title": "Navigate to Items and check title",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": "http://127.0.0.1:8000/items"}
            ],
            "assertions": [
                {
                    "id": "a2",
                    "assertion_type": "expected_title",
                    "expected_value": "Items Page",
                    "match_mode": "equals",
                    "supported_by_current_engine": True,
                }
            ],
        },
    ]

    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice", test_cases=cases)
        svc = ExecutionService(db=db, coordinator=coordinator, settings=unit_settings)
        summary = await svc.start_execution(
            StartExecutionRequest(
                test_plan_id=plan_id,
                owner_id="alice",
                test_account_credentials={"qa_password": "UltraSecretValue!999"},
            )
        )
        await coordinator.await_execution(summary.id)

        final_summary = svc.get_execution(summary.id, owner_id="alice")
        assert final_summary.status == "completed"
        assert final_summary.total_test_cases == 2
        assert final_summary.completed_test_cases == 2
        assert final_summary.passed_count == 2
        assert final_summary.failed_count == 0
        assert final_summary.llm_calls_used == 0
        assert final_summary.llm_tokens_used == 0
        assert final_summary.browser_session_id is None

        # Browser sessions rotated per test case and cleaned up; secret actually reached adapter
        assert len(mock_adapter.active_sessions) == 0
        assert len(mock_adapter.closed_sessions) == 2
        assert any(c.get("value") == "UltraSecretValue!999" for c in mock_adapter.calls)

        # Verify sensitive credential never leaked into checkpoint DB, step records, or events
        ckpt_state = await coordinator.get_checkpoint_state(final_summary.thread_id, "alice")
        assert ckpt_state is not None
        assert "UltraSecretValue!999" not in json.dumps(ckpt_state, default=str)

        steps = svc.list_step_results(summary.id, owner_id="alice")
        events = svc.list_events(summary.id, owner_id="alice")
        assert len(steps) == 3
        assert len(events) >= 5
        assert "UltraSecretValue!999" not in json.dumps([s.model_dump() for s in steps], default=str)
        assert "UltraSecretValue!999" not in json.dumps([e.model_dump() for e in events], default=str)

        # Ownership enforcement
        with pytest.raises(ExecutionAccessDeniedError):
            svc.get_execution(summary.id, owner_id="mallory")
        with pytest.raises(ExecutionAccessDeniedError):
            await coordinator.get_checkpoint_state(final_summary.thread_id, "mallory")

    await coordinator.shutdown()


@pytest.mark.asyncio
async def test_unapproved_and_invalid_plan_rejection(unit_settings: Settings) -> None:
    """Reject draft/unapproved plans at service layer and unauthorised targets inside graph."""
    mock_adapter = MockExecutionBrowserAdapter()
    coordinator = ExecutionCoordinator(unit_settings, browser_adapter=mock_adapter)

    with SessionLocal() as db:
        _, draft_plan_id, _ = _seed_approved_plan(db, owner_id="alice", plan_status="pending_review")
        svc = ExecutionService(db=db, coordinator=coordinator, settings=unit_settings)
        with pytest.raises(PlanApprovalError):
            await svc.start_execution(StartExecutionRequest(test_plan_id=draft_plan_id, owner_id="alice"))

        # Approved plan containing an unauthorised external URL is blocked cleanly during validation
        _, bad_url_plan_id, _ = _seed_approved_plan(
            db,
            owner_id="alice",
            test_cases=[
                {
                    "id": "tc_ssrf",
                    "title": "Blocked metadata navigation",
                    "risk_level": "low",
                    "steps": [
                        {
                            "step_order": 1,
                            "action": "navigate",
                            "url": "http://169.254.169.254/latest/meta-data/",
                        }
                    ],
                    "assertions": [],
                }
            ],
        )
        summary = await svc.start_execution(StartExecutionRequest(test_plan_id=bad_url_plan_id, owner_id="alice"))
        await coordinator.await_execution(summary.id)
        done = svc.get_execution(summary.id, owner_id="alice")
        assert done.status == "failed"
        assert done.error_message is not None
        # Confirm no navigation reached browser adapter
        assert not any(c.get("action") == "navigate" for c in mock_adapter.calls)

    await coordinator.shutdown()


@pytest.mark.asyncio
async def test_recoverable_vs_nonrecoverable_failure_and_retry_limits(
    unit_settings: Settings,
) -> None:
    """Verify retry recovery on transient stale/not-found errors and bounded retry termination."""
    scripted = [
        # Case 1 step 1 fails once with STALE_ELEMENT_REFERENCE then succeeds on retry
        {
            "action": "click",
            "result": {
                "action": "click",
                "status": "error",
                "error_code": "STALE_ELEMENT_REFERENCE",
                "error_message": "Element detached from DOM.",
            },
        },
        # Case 2 step 1 fails repeatedly (exceeds AGENT_MAX_RETRIES=2)
        {
            "action": "fill",
            "result": {
                "action": "fill",
                "status": "error",
                "error_code": "ELEMENT_NOT_FOUND",
                "error_message": "Missing field 1",
            },
        },
        {
            "action": "fill",
            "result": {
                "action": "fill",
                "status": "error",
                "error_code": "ELEMENT_NOT_FOUND",
                "error_message": "Missing field 2",
            },
        },
        {
            "action": "fill",
            "result": {
                "action": "fill",
                "status": "error",
                "error_code": "ELEMENT_NOT_FOUND",
                "error_message": "Missing field 3",
            },
        },
    ]
    mock_adapter = MockExecutionBrowserAdapter(scripted_behaviors=scripted)
    coordinator = ExecutionCoordinator(unit_settings, browser_adapter=mock_adapter)
    cases = [
        {
            "id": "tc_recover_ok",
            "title": "Transient stale element recovers",
            "risk_level": "low",
            "steps": [
                {
                    "step_order": 1,
                    "action": "click",
                    "locator": {"strategy": "test_id", "value": "btn-1"},
                }
            ],
            "assertions": [
                {
                    "id": "a1",
                    "assertion_type": "expected_url",
                    "expected_value": "127.0.0.1",
                    "supported_by_current_engine": True,
                }
            ],
        },
        {
            "id": "tc_retry_exhaust",
            "title": "Persistent missing element exhausts retries",
            "risk_level": "low",
            "steps": [
                {
                    "step_order": 1,
                    "action": "fill",
                    "locator": {"strategy": "label", "value": "Missing"},
                    "input_value": "abc",
                }
            ],
            "assertions": [],
        },
    ]
    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice", test_cases=cases)
        svc = ExecutionService(db=db, coordinator=coordinator, settings=unit_settings)
        summary = await svc.start_execution(StartExecutionRequest(test_plan_id=plan_id, owner_id="alice"))
        await coordinator.await_execution(summary.id)

        res = svc.get_execution(summary.id, owner_id="alice")
        assert res.status == "completed"
        assert res.passed_count == 1
        assert res.automation_error_count == 1
        assert res.retry_count == 3  # 1 retry for case 1 + 2 retries for case 2

        case_rows = svc.list_case_results(summary.id, owner_id="alice")
        assert case_rows[0].outcome == "passed"
        assert case_rows[1].outcome == "automation_error"

    await coordinator.shutdown()


@pytest.mark.asyncio
async def test_hitl_approval_pause_approve_resume_no_duplicate_side_effects(
    unit_settings: Settings,
) -> None:
    """Verify LangGraph interrupt() HITL approval flow without replaying prior steps."""
    mock_adapter = MockExecutionBrowserAdapter()
    coordinator = ExecutionCoordinator(unit_settings, browser_adapter=mock_adapter)
    cases = [
        {
            "id": "tc_high_risk",
            "title": "High-risk record creation click",
            "risk_level": "high",
            "risk_reasons": ["Modifies persistent record"],
            "steps": [
                {"step_order": 1, "action": "navigate", "url": "http://127.0.0.1:8000/items"},
                {
                    "step_order": 2,
                    "action": "click",
                    "description": "Click Save button",
                    "locator": {"strategy": "test_id", "value": "save-btn"},
                },
            ],
            "assertions": [
                {
                    "id": "a_url",
                    "assertion_type": "expected_url",
                    "expected_value": "/items",
                    "supported_by_current_engine": True,
                }
            ],
        }
    ]
    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice", test_cases=cases)
        svc = ExecutionService(db=db, coordinator=coordinator, settings=unit_settings)
        started = await svc.start_execution(StartExecutionRequest(test_plan_id=plan_id, owner_id="alice"))
        await coordinator.await_execution(started.id)

        paused = svc.get_execution(started.id, owner_id="alice")
        assert paused.status == "awaiting_approval"
        assert paused.browser_session_id is not None  # Kept open during pause

        approvals = svc.list_approvals(started.id, owner_id="alice")
        assert len(approvals) == 1
        req = approvals[0]
        assert req.status == "pending"
        assert req.action == "click"
        assert req.step_order == 2

        # Wrong owner cannot approve
        with pytest.raises(ExecutionAccessDeniedError):
            svc.decide_approval(
                started.id,
                req.id,
                ApprovalDecisionRequest(decision="approved", reviewer="mallory"),
                owner_id="mallory",
            )

        decided = svc.decide_approval(
            started.id,
            req.id,
            ApprovalDecisionRequest(decision="approved", reviewer="alice", comment="Approved for QA"),
            owner_id="alice",
        )
        assert decided.status == "approved"

        # Navigate must have run ONCE before pause
        nav_count_before = sum(1 for c in mock_adapter.calls if c.get("action") == "navigate")
        assert nav_count_before == 1

        await svc.resume_execution(started.id, ResumeExecutionRequest(reviewer="alice"), owner_id="alice")
        await coordinator.await_execution(started.id)

        done = svc.get_execution(started.id, owner_id="alice")
        assert done.status == "completed"
        assert done.passed_count == 1
        assert done.browser_session_id is None

        # Verify step 1 navigate was NOT replayed on resume!
        nav_count_after = sum(1 for c in mock_adapter.calls if c.get("action") == "navigate")
        click_count_after = sum(1 for c in mock_adapter.calls if c.get("action") == "click")
        assert nav_count_after == 1
        assert click_count_after == 1

    await coordinator.shutdown()


@pytest.mark.asyncio
async def test_hitl_approval_rejection_and_expiry(unit_settings: Settings) -> None:
    """Verify rejection blocks high-risk action and expired approvals are rejected cleanly."""
    mock_adapter = MockExecutionBrowserAdapter()
    coordinator = ExecutionCoordinator(unit_settings, browser_adapter=mock_adapter)
    cases = [
        {
            "id": "tc_reject",
            "title": "Rejected delete action",
            "risk_level": "restricted",
            "risk_reasons": ["Irreversible deletion"],
            "steps": [
                {
                    "step_order": 1,
                    "action": "click",
                    "locator": {"strategy": "test_id", "value": "delete-btn"},
                }
            ],
            "assertions": [],
        }
    ]
    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice", test_cases=cases)
        svc = ExecutionService(db=db, coordinator=coordinator, settings=unit_settings)
        started = await svc.start_execution(StartExecutionRequest(test_plan_id=plan_id, owner_id="alice"))
        await coordinator.await_execution(started.id)

        approvals = svc.list_approvals(started.id, owner_id="alice")
        req = approvals[0]
        svc.decide_approval(
            started.id,
            req.id,
            ApprovalDecisionRequest(decision="rejected", reviewer="alice", comment="Too risky"),
            owner_id="alice",
        )
        await svc.resume_execution(started.id, ResumeExecutionRequest(reviewer="alice"), owner_id="alice")
        await coordinator.await_execution(started.id)

        done = svc.get_execution(started.id, owner_id="alice")
        assert done.status == "completed"
        assert done.blocked_count == 1
        assert not any(c.get("action") == "click" for c in mock_adapter.calls)

        # Verify expired approval check
        expired_req = ExecutionApprovalRequest(
            execution_id=started.id,
            test_case_id="tc_exp",
            step_order=1,
            approved_version_id=done.approved_version_id,
            owner_id="alice",
            action="click",
            parameters_json={},
            risk_level="high",
            risk_reasons_json=[],
            status="pending",
            expires_at=utc_now() - timedelta(seconds=10),
        )
        db.add(expired_req)
        db.commit()
        with pytest.raises(ExecutionStateError):
            svc.decide_approval(
                started.id,
                expired_req.id,
                ApprovalDecisionRequest(decision="approved", reviewer="alice"),
                owner_id="alice",
            )

    await coordinator.shutdown()


@pytest.mark.asyncio
async def test_execution_limits_max_steps_timeout_cancellation_and_concurrency(
    unit_settings: Settings,
) -> None:
    """Enforce AGENT_MAX_STEPS, timeout, cancellation, and concurrent execution limit."""
    # 1. Max steps limit (set low to 2)
    unit_settings.AGENT_MAX_STEPS = 2
    mock_adapter = MockExecutionBrowserAdapter()
    coordinator = ExecutionCoordinator(unit_settings, browser_adapter=mock_adapter)
    cases = [
        {
            "id": "tc_steps",
            "title": "Exceeds max steps",
            "risk_level": "low",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": "http://127.0.0.1:8000/"},
                {"step_order": 2, "action": "scroll", "scroll_y": 200},
                {"step_order": 3, "action": "scroll", "scroll_y": 200},
            ],
            "assertions": [],
        }
    ]
    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice", test_cases=cases)
        svc = ExecutionService(db=db, coordinator=coordinator, settings=unit_settings)
        ex = await svc.start_execution(StartExecutionRequest(test_plan_id=plan_id, owner_id="alice"))
        await coordinator.await_execution(ex.id)
        done = svc.get_execution(ex.id, owner_id="alice")
        assert done.action_count == 2
        assert done.blocked_count == 1
    await coordinator.shutdown()

    # 2. Execution cancellation & concurrency limit
    unit_settings.AGENT_MAX_STEPS = 50
    slow_adapter = MockExecutionBrowserAdapter(
        scripted_behaviors=[{"action": "navigate", "delay_s": 0.4, "result": {"action": "navigate", "status": "success", "data": {}}}]
    )
    coordinator2 = ExecutionCoordinator(unit_settings, browser_adapter=slow_adapter)
    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice")
        svc2 = ExecutionService(db=db, coordinator=coordinator2, settings=unit_settings)
        ex1 = await svc2.start_execution(StartExecutionRequest(test_plan_id=plan_id, owner_id="alice"))
        # Second concurrent start rejected due to AGENT_MAX_CONCURRENT_EXECUTIONS=1
        with pytest.raises(ExecutionLimitError):
            await svc2.start_execution(StartExecutionRequest(test_plan_id=plan_id, owner_id="alice"))

        await asyncio.sleep(0.05)
        await svc2.cancel_execution(ex1.id, owner_id="alice")
        await coordinator2.await_execution(ex1.id)
        cancelled = svc2.get_execution(ex1.id, owner_id="alice")
        assert cancelled.status == "cancelled"
        assert len(slow_adapter.closed_sessions) >= 1
    await coordinator2.shutdown()

    # 3. Timeout enforcement
    unit_settings.AGENT_MAX_EXECUTION_SECONDS = 1
    timeout_adapter = MockExecutionBrowserAdapter(
        scripted_behaviors=[
            {"action": "navigate", "delay_s": 1.15, "result": {"action": "navigate", "status": "success", "data": {}}}
        ]
    )
    coordinator3 = ExecutionCoordinator(unit_settings, browser_adapter=timeout_adapter)
    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice")
        svc3 = ExecutionService(db=db, coordinator=coordinator3, settings=unit_settings)
        ex_t = await svc3.start_execution(
            StartExecutionRequest(
                test_plan_id=plan_id,
                owner_id="alice",
                test_account_credentials={"qa_password": "TestPw123!"},
            )
        )
        await coordinator3.await_execution(ex_t.id)
        timed_out = svc3.get_execution(ex_t.id, owner_id="alice")
        assert timed_out.status == "failed"
        assert "duration" in (timed_out.error_message or "").lower()
    await coordinator3.shutdown()


@pytest.mark.asyncio
async def test_unsupported_assertion_marks_inconclusive(unit_settings: Settings) -> None:
    """Deferred Module 6 assertions (http_status) must mark inconclusive, never fake pass."""
    mock_adapter = MockExecutionBrowserAdapter()
    coordinator = ExecutionCoordinator(
        unit_settings,
        browser_adapter=mock_adapter,
        assertion_evaluator=Module5AssertionEvaluator(),
    )
    cases = [
        {
            "id": "tc_unsup_assert",
            "title": "Check HTTP 200 status (Module 6 deferred)",
            "risk_level": "low",
            "steps": [{"step_order": 1, "action": "navigate", "url": "http://127.0.0.1:8000/"}],
            "assertions": [
                {
                    "id": "a_http",
                    "assertion_type": "http_status",
                    "expected_value": "200",
                    "supported_by_current_engine": False,
                }
            ],
        }
    ]
    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice", test_cases=cases)
        svc = ExecutionService(db=db, coordinator=coordinator, settings=unit_settings)
        ex = await svc.start_execution(StartExecutionRequest(test_plan_id=plan_id, owner_id="alice"))
        await coordinator.await_execution(ex.id)
        done = svc.get_execution(ex.id, owner_id="alice")
        assert done.status == "completed"
        assert done.passed_count == 0
        assert done.inconclusive_count == 1
        case_res = svc.list_case_results(ex.id, owner_id="alice")[0]
        assert case_res.assertion_results[0]["status"] == "unsupported"
    await coordinator.shutdown()


@pytest.mark.asyncio
async def test_restart_recovery_and_session_recreation_on_resume(unit_settings: Settings) -> None:
    """Verify recover_on_startup marks stale runs interrupted and resume recreates dead browser session."""
    adapter_before = MockExecutionBrowserAdapter()
    coord_before = ExecutionCoordinator(unit_settings, browser_adapter=adapter_before)

    cases = [
        {
            "id": "tc_restart",
            "title": "High-risk pause across simulated backend restart",
            "risk_level": "high",
            "steps": [
                {"step_order": 1, "action": "navigate", "url": "http://127.0.0.1:8000/items"},
                {
                    "step_order": 2,
                    "action": "click",
                    "locator": {"strategy": "test_id", "value": "save-btn"},
                },
            ],
            "assertions": [
                {
                    "id": "a_title",
                    "assertion_type": "expected_title",
                    "expected_value": "Items Page",
                    "supported_by_current_engine": True,
                }
            ],
        }
    ]

    with SessionLocal() as db:
        _, plan_id, _ = _seed_approved_plan(db, owner_id="alice", test_cases=cases)
        svc = ExecutionService(db=db, coordinator=coord_before, settings=unit_settings)
        ex = await svc.start_execution(StartExecutionRequest(test_plan_id=plan_id, owner_id="alice"))
        await coord_before.await_execution(ex.id)
        approvals = svc.list_approvals(ex.id, owner_id="alice")
        svc.decide_approval(
            ex.id,
            approvals[0].id,
            ApprovalDecisionRequest(decision="approved", reviewer="alice"),
            owner_id="alice",
        )
    await coord_before.shutdown()

    # Simulate backend restart: stale session lost (fail_on_session_missing=True), recover_on_startup runs
    adapter_after = MockExecutionBrowserAdapter()
    adapter_after.fail_on_session_missing = True
    # Also simulate an orphaned running execution marked interrupted at startup
    with SessionLocal() as db:
        orphan = TestExecutionModel(
            id=uuid.uuid4().hex,
            application_id=db.get(TestExecutionModel, ex.id).application_id,
            test_plan_id=plan_id,
            approved_version_id=db.get(TestExecutionModel, ex.id).approved_version_id,
            approved_version_number=1,
            owner_id="alice",
            thread_id=f"exec_{uuid.uuid4().hex}",
            status="running",
            browser_session_id="dead_sess_from_previous_process",
            total_test_cases=1,
        )
        db.add(orphan)
        db.commit()
        orphan_id = orphan.id

    coord_after = ExecutionCoordinator(unit_settings, browser_adapter=adapter_after)
    recovered = coord_after.recover_on_startup()
    assert recovered == 1

    with SessionLocal() as db:
        orphan_row = db.get(TestExecutionModel, orphan_id)
        assert orphan_row is not None
        assert orphan_row.status == "interrupted"
        assert orphan_row.browser_session_id is None

        # Resume awaiting_approval execution after simulated restart where previous session died;
        # recovery recreates browser session safely, refuses blind retry on state-changing click,
        # and NEVER replays completed step 1 navigate!
        svc_after = ExecutionService(db=db, coordinator=coord_after, settings=unit_settings)
        await svc_after.resume_execution(ex.id, ResumeExecutionRequest(reviewer="alice"), owner_id="alice")
        await coord_after.await_execution(ex.id)
        resumed_done = svc_after.get_execution(ex.id, owner_id="alice")
        assert resumed_done.status == "completed"
        assert resumed_done.automation_error_count == 1
        assert resumed_done.retry_count == 1
        assert resumed_done.browser_session_id is None
        # Confirm step 1 was skipped via idempotency and new session was created & closed cleanly
        assert len(adapter_after.created_sessions) >= 1
        assert len(adapter_after.closed_sessions) >= 1
        assert not any(c.get("action") == "navigate" for c in adapter_after.calls)
        events = svc_after.list_events(ex.id, owner_id="alice")
        assert any(
            e.event_type == "recovery_attempted"
            and e.payload.get("strategy") == "recreate_browser_session"
            for e in events
        )

    await coord_after.shutdown()
