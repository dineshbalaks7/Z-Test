"""Runtime dependency-injection adapters for browser tools, events, credentials, and persistence."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from app.browser.engine import BrowserEngine
from app.core.config import Settings
from app.core.exceptions import ZTestException
from app.core.security import redact_sensitive_text, sanitise_url
from app.database.session import SessionLocal
from app.execution.metrics import ExecutionMetricsCalculator
from app.models.discovery import DiscoveryRun
from app.models.execution import (
    ExecutionApprovalRequest,
    ExecutionEvent,
    FailureClassification,
    RecoveryAttempt,
    TestAssertionExecution,
    TestCaseExecution,
    TestExecution,
    TestStepExecution,
)
from app.models.healing import (
    ExecutionLocatorOverride,
    HealingApprovalRecord,
    HealingAttempt,
)
from app.models.planning import TestPlan, TestPlanVersion
from app.models.test_data import DatasetExecutionLink, TestDataset, TestDatasetVersion
from app.repositories.execution_repository import ExecutionRepository
from app.schemas.browser import LocatorSpec
from app.schemas.execution import FailureClassificationSchema
from app.utils.datetime import utc_now

logger = logging.getLogger("ztest.agents.runtime")

EventSubscriber = Callable[[dict[str, Any]], Awaitable[None]]

if TYPE_CHECKING:
    from app.execution.engine import ExecutionEngine


class BaseExecutionBrowserAdapter(ABC):
    """Dependency-injection interface decoupling LangGraph nodes from Playwright internals."""

    @abstractmethod
    async def create_session(self, *, owner_id: str, **session_options: Any) -> str:
        """Create an isolated browser session and return its session_id."""

    @abstractmethod
    async def close_session(self, session_id: str, *, owner_id: str) -> dict[str, Any] | None:
        """Close and clean up an isolated browser session, returning finalized artifact info if any."""

    @abstractmethod
    async def observe(self, session_id: str, *, owner_id: str) -> dict[str, Any]:
        """Return a compact, sanitised page observation summary."""

    @abstractmethod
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
        """Execute a supported browser action and return structured result dict."""

    async def count_elements(
        self, session_id: str, *, owner_id: str, locator: LocatorSpec
    ) -> dict[str, Any]:
        """Count matching elements without failing on 0 or >1 matches."""
        _ = (session_id, owner_id, locator)
        return {"count": 0, "strategy": locator.strategy}

    async def inspect_element_state(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec,
        attribute_name: str | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Inspect element visibility/enabled/checked/value/selection/attribute safely."""
        if attribute_name:
            res = await self.execute_action(
                session_id=session_id,
                owner_id=owner_id,
                action="read_attribute",
                locator=locator,
                attribute=attribute_name,
                timeout_ms=timeout_ms,
            )
            if res.get("status") != "success":
                return {"error_code": res.get("error_code"), "error_message": res.get("error_message")}
            return {"attribute_value": (res.get("data") or {}).get("value")}

        res = await self.execute_action(
            session_id=session_id,
            owner_id=owner_id,
            action="is_visible",
            locator=locator,
            timeout_ms=timeout_ms,
        )
        if res.get("status") != "success":
            return {"error_code": res.get("error_code"), "error_message": res.get("error_message")}
        return {"visible": bool((res.get("data") or {}).get("visible", False)), "enabled": True}

    async def inspect_form_validity(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Inspect native HTML5 ValidityState and nearby custom validation messages."""
        _ = (session_id, owner_id, locator, timeout_ms)
        return {"error_code": "UNSUPPORTED_ASSERTION", "error_message": "Form validity probe unavailable on this adapter."}

    async def inspect_table(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec | None = None,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        """Inspect structured table headings, rows, pagination, and loading flags."""
        _ = (session_id, owner_id, locator, max_rows)
        return {"error_code": "UNSUPPORTED_ASSERTION", "error_message": "Table probe unavailable on this adapter."}

    async def get_telemetry_cursor(self, session_id: str, *, owner_id: str) -> dict[str, int]:
        """Return monotonic network/console sequence cursors for step correlation."""
        _ = (session_id, owner_id)
        return {"network_seq": 0, "console_seq": 0}

    async def get_network_events(
        self, session_id: str, *, owner_id: str, since_seq: int = 0
    ) -> list[dict[str, Any]]:
        """Return captured network events after since_seq."""
        _ = (session_id, owner_id, since_seq)
        return []

    async def get_console_events(
        self, session_id: str, *, owner_id: str, since_seq: int = 0
    ) -> list[dict[str, Any]]:
        """Return captured console/page error events after since_seq."""
        _ = (session_id, owner_id, since_seq)
        return []

    async def get_redacted_response_body(
        self, session_id: str, *, owner_id: str, sequence_id: int | None
    ) -> str | None:
        """Return strictly redacted bounded response body preview if authorised."""
        _ = (session_id, owner_id, sequence_id)
        return None

    async def capture_screenshot_evidence(
        self,
        session_id: str,
        *,
        owner_id: str,
        screenshot_type: str = "viewport",
    ) -> dict[str, Any] | None:
        """Capture evidence screenshot via Module 2 ScreenshotService."""
        res = await self.execute_action(
            session_id=session_id,
            owner_id=owner_id,
            action="capture_screenshot",
        )
        _ = screenshot_type
        if res.get("status") == "success":
            return dict(res.get("data") or {})
        return None

    async def capture_evidence_screenshot(
        self,
        session_id: str,
        *,
        owner_id: str,
        screenshot_type: str = "viewport",
        locator_dict: dict[str, Any] | None = None,
        mask_sensitive: bool = True,
        image_format: str = "png",
    ) -> dict[str, Any] | None:
        """Capture policy-aware evidence screenshot (defaults to capture_screenshot_evidence for mocks)."""
        _ = (locator_dict, mask_sensitive, image_format)
        return await self.capture_screenshot_evidence(
            session_id, owner_id=owner_id, screenshot_type=screenshot_type
        )


class Module2BrowserAdapter(BaseExecutionBrowserAdapter):
    """Production adapter delegating directly to Module 2 BrowserEngine."""

    def __init__(self, browser_engine: BrowserEngine) -> None:
        self.browser_engine = browser_engine

    async def create_session(self, *, owner_id: str, **session_options: Any) -> str:
        session = await self.browser_engine.session_manager.create_session(
            owner_id=owner_id,
            record_video=bool(session_options.get("record_video", False)),
            video_size=session_options.get("video_size"),
            enable_tracing=bool(session_options.get("enable_tracing", False)),
            trace_screenshots=bool(session_options.get("trace_screenshots", True)),
            trace_snapshots=bool(session_options.get("trace_snapshots", True)),
            trace_sources=bool(session_options.get("trace_sources", False)),
            trace_output_path=session_options.get("trace_output_path"),
            capture_network_bodies=session_options.get("capture_network_bodies"),
            capture_console_info=session_options.get("capture_console_info"),
        )
        return session.session_id

    async def close_session(self, session_id: str, *, owner_id: str) -> dict[str, Any] | None:
        raw_session = self.browser_engine.session_manager._sessions.get(session_id)
        await self.browser_engine.session_manager.close_session(session_id, owner_id=owner_id)
        if raw_session is None:
            return None
        return {
            "trace_path": raw_session.trace_output_path,
            "video_path": raw_session.finalized_video_path,
            "errors": list(raw_session.evidence_errors),
            "remaining_network_events": [
                e.model_dump(mode="json") for e in raw_session.network_monitor.list_all_events()
            ],
            "remaining_console_events": [
                e.model_dump(mode="json")
                for e in raw_session.console_monitor.list_events(include_info=True)
            ],
        }

    async def observe(self, session_id: str, *, owner_id: str) -> dict[str, Any]:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        async with session.execution_lock:
            obs = await self.browser_engine.observer.observe(session)
        return {
            "observation_id": obs.observation_id,
            "url": obs.url,
            "title": obs.title,
            "navigation_generation": obs.navigation_generation,
            "element_count": len(obs.elements),
            "headings": [h.model_dump(mode="json") for h in obs.headings],
            "elements": [el.model_dump(mode="json") for el in obs.elements],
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
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        actions = self.browser_engine.actions

        if action == "navigate":
            res = await actions.navigate(session, url or "", timeout_ms=timeout_ms)
        elif action == "click":
            assert locator is not None
            res = await actions.click(session, locator, timeout_ms=timeout_ms)
        elif action == "fill":
            assert locator is not None
            res = await actions.fill(session, locator, value or "", timeout_ms=timeout_ms)
        elif action == "clear":
            assert locator is not None
            res = await actions.clear(session, locator, timeout_ms=timeout_ms)
        elif action == "select_option":
            assert locator is not None
            res = await actions.select_option(session, locator, value or "", timeout_ms=timeout_ms)
        elif action == "check":
            assert locator is not None
            res = await actions.check(session, locator, timeout_ms=timeout_ms)
        elif action == "uncheck":
            assert locator is not None
            res = await actions.uncheck(session, locator, timeout_ms=timeout_ms)
        elif action == "press_key":
            res = await actions.press_key(
                session, key or "", locator=locator, timeout_ms=timeout_ms
            )
        elif action == "read_text":
            assert locator is not None
            res = await actions.read_text(session, locator, timeout_ms=timeout_ms)
        elif action == "read_attribute":
            assert locator is not None
            res = await actions.read_attribute(
                session, locator, attribute or "", timeout_ms=timeout_ms
            )
        elif action == "is_visible":
            assert locator is not None
            res = await actions.is_visible(session, locator, timeout_ms=timeout_ms)
        elif action == "is_enabled":
            assert locator is not None
            res = await actions.is_enabled(session, locator, timeout_ms=timeout_ms)
        elif action == "wait_for_element":
            assert locator is not None
            res = await actions.wait_for_element(
                session, locator, state=wait_state, timeout_ms=timeout_ms  # type: ignore[arg-type]
            )
        elif action == "scroll":
            res = await actions.scroll(
                session,
                scroll_x=scroll_x,
                scroll_y=scroll_y,
                locator=locator,
                timeout_ms=timeout_ms,
            )
        elif action == "reload":
            res = await actions.reload(session, timeout_ms=timeout_ms)
        elif action == "go_back":
            res = await actions.go_back(session, timeout_ms=timeout_ms)
        elif action == "get_title":
            res = await actions.get_title(session)
        elif action == "get_url":
            res = await actions.get_url(session)
        elif action == "capture_screenshot":
            res = await actions.capture_screenshot(session, timeout_ms=timeout_ms)
        else:
            return {
                "action": action,
                "status": "error",
                "session_id": session_id,
                "duration_ms": 0.0,
                "data": {},
                "error_code": "UNSUPPORTED_ACTION",
                "error_message": f"Action '{action}' is not supported by Module 2 browser engine.",
            }

        return res.model_dump(mode="json")

    async def count_elements(
        self, session_id: str, *, owner_id: str, locator: LocatorSpec
    ) -> dict[str, Any]:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        try:
            return await self.browser_engine.inspector.count_elements(session, locator)
        except ZTestException as exc:
            return {"error_code": exc.error_code, "error_message": redact_sensitive_text(exc.message)}

    async def inspect_element_state(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec,
        attribute_name: str | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        try:
            return await self.browser_engine.inspector.inspect_element_state(
                session, locator, attribute_name=attribute_name, timeout_ms=timeout_ms
            )
        except ZTestException as exc:
            return {
                "error_code": exc.error_code,
                "error_message": redact_sensitive_text(exc.message),
                "details": exc.details,
            }

    async def inspect_form_validity(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        try:
            return await self.browser_engine.inspector.inspect_form_validity(
                session, locator, timeout_ms=timeout_ms
            )
        except ZTestException as exc:
            return {
                "error_code": exc.error_code,
                "error_message": redact_sensitive_text(exc.message),
                "details": exc.details,
            }

    async def inspect_table(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec | None = None,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        try:
            return await self.browser_engine.inspector.inspect_table(
                session, locator, max_rows=max_rows
            )
        except ZTestException as exc:
            return {
                "error_code": exc.error_code,
                "error_message": redact_sensitive_text(exc.message),
                "details": exc.details,
            }

    async def get_telemetry_cursor(self, session_id: str, *, owner_id: str) -> dict[str, int]:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        return {
            "network_seq": session.network_monitor.current_sequence(),
            "console_seq": session.console_monitor.current_sequence(),
        }

    async def get_network_events(
        self, session_id: str, *, owner_id: str, since_seq: int = 0
    ) -> list[dict[str, Any]]:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        return [
            e.model_dump(mode="json")
            for e in session.network_monitor.list_all_events(since_seq=since_seq)
        ]

    async def get_console_events(
        self, session_id: str, *, owner_id: str, since_seq: int = 0, include_info: bool = True
    ) -> list[dict[str, Any]]:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        return [
            e.model_dump(mode="json")
            for e in session.console_monitor.list_events(
                since_seq=since_seq, include_info=include_info
            )
        ]

    async def get_redacted_response_body(
        self, session_id: str, *, owner_id: str, sequence_id: int | None
    ) -> str | None:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        return session.network_monitor.get_redacted_body_preview(sequence_id)

    async def capture_screenshot_evidence(
        self,
        session_id: str,
        *,
        owner_id: str,
        screenshot_type: str = "viewport",
    ) -> dict[str, Any] | None:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        metadata = await self.browser_engine.screenshot_service.capture(
            session, screenshot_type=screenshot_type  # type: ignore[arg-type]
        )
        return metadata.model_dump(mode="json")

    async def capture_evidence_screenshot(
        self,
        session_id: str,
        *,
        owner_id: str,
        screenshot_type: str = "viewport",
        locator_dict: dict[str, Any] | None = None,
        mask_sensitive: bool = True,
        image_format: str = "png",
    ) -> dict[str, Any] | None:
        session = self.browser_engine.session_manager.get_session(session_id, owner_id=owner_id)
        loc_spec = LocatorSpec(**locator_dict) if locator_dict else None
        metadata = await self.browser_engine.screenshot_service.capture(
            session,
            screenshot_type=screenshot_type,  # type: ignore[arg-type]
            locator_spec=loc_spec,
            image_format=image_format,  # type: ignore[arg-type]
            mask_sensitive=mask_sensitive,
        )
        path, _ = self.browser_engine.screenshot_service.resolve_session_screenshot(
            session, metadata.screenshot_id
        )
        out = metadata.model_dump(mode="json")
        out["full_path"] = str(path)
        return out


class ExecutionEventEmitter:
    """Persists sanitised execution events and notifies optional live subscribers (WebSocket hook)."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventSubscriber]] = {}

    def subscribe(self, execution_id: str, callback: EventSubscriber) -> None:
        self._subscribers.setdefault(execution_id, []).append(callback)

    def unsubscribe(self, execution_id: str, callback: EventSubscriber) -> None:
        if execution_id in self._subscribers:
            self._subscribers[execution_id] = [
                cb for cb in self._subscribers[execution_id] if cb is not callback
            ]

    async def emit(
        self,
        *,
        execution_id: str,
        event_type: str,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        clean_message = redact_sensitive_text(message)[:500]
        clean_payload = _sanitise_payload(payload or {})
        with SessionLocal() as db:
            evt = ExecutionEvent(
                execution_id=execution_id,
                event_type=event_type,
                message=clean_message,
                payload_json=clean_payload,
            )
            db.add(evt)
            db.commit()
            event_record = {
                "id": evt.id,
                "execution_id": execution_id,
                "event_type": event_type,
                "message": clean_message,
                "payload": clean_payload,
                "created_at": evt.created_at.isoformat(),
            }

        for cb in list(self._subscribers.get(execution_id, [])):
            try:
                await cb(event_record)
            except Exception:
                pass


def _sanitise_payload(data: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for k, v in data.items():
        if any(s in k.lower() for s in ("password", "secret", "token", "credential")):
            clean[k] = "[REDACTED]"
        elif isinstance(v, str):
            clean[k] = sanitise_url(v) if v.startswith(("http://", "https://")) else redact_sensitive_text(v)
        elif isinstance(v, dict):
            clean[k] = _sanitise_payload(v)
        else:
            clean[k] = v
    return clean


class ExecutionPersistenceService:
    """Short-lived SQLAlchemy persistence helper for LangGraph orchestration nodes."""

    def load_approved_plan_context(
        self,
        *,
        test_plan_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Load and verify immutable approved TestPlanVersion snapshot and discovery metadata."""
        with SessionLocal() as db:
            plan = db.get(TestPlan, test_plan_id)
            if plan is None:
                return {"valid": False, "reason": f"Test plan '{test_plan_id}' not found."}
            if plan.owner_id != owner_id:
                return {"valid": False, "reason": "Caller does not own the referenced test plan."}
            if plan.status != "approved" or plan.approved_version_number is None:
                return {
                    "valid": False,
                    "reason": f"Test plan '{test_plan_id}' is not approved (status='{plan.status}').",
                }

            version_row = (
                db.query(TestPlanVersion)
                .filter(
                    TestPlanVersion.test_plan_id == plan.id,
                    TestPlanVersion.version_number == plan.approved_version_number,
                    TestPlanVersion.is_immutable.is_(True),
                )
                .first()
            )
            if version_row is None:
                return {"valid": False, "reason": "Immutable approved TestPlanVersion snapshot not found."}

            disc_run = db.get(DiscoveryRun, plan.discovery_run_id)
            if disc_run is None:
                return {"valid": False, "reason": "Referenced discovery run no longer exists."}

            return {
                "valid": True,
                "application_id": plan.application_id,
                "approved_version_id": version_row.id,
                "approved_version_number": version_row.version_number,
                "snapshot": version_row.snapshot_json,
                "base_url": disc_run.target_url,
            }

    def load_approved_dataset_context(
        self,
        *,
        dataset_id: str,
        owner_id: str,
        row_indices: list[int] | None = None,
    ) -> dict[str, Any]:
        """Load and verify an approved immutable TestDatasetVersion for parameterized execution."""
        with SessionLocal() as db:
            ds = db.get(TestDataset, dataset_id)
            if ds is None:
                return {"valid": False, "reason": f"Test dataset '{dataset_id}' was not found."}
            if ds.owner_id != owner_id:
                return {"valid": False, "reason": "Caller does not own the referenced test dataset."}
            if ds.approval_status != "approved" or ds.approved_version_number is None:
                return {
                    "valid": False,
                    "reason": f"Test dataset '{dataset_id}' must be approved before execution (status='{ds.approval_status}').",
                }
            ver = (
                db.query(TestDatasetVersion)
                .filter(
                    TestDatasetVersion.dataset_id == ds.id,
                    TestDatasetVersion.version_number == ds.approved_version_number,
                    TestDatasetVersion.is_immutable.is_(True),
                )
                .first()
            )
            if ver is None:
                return {"valid": False, "reason": "Immutable approved TestDatasetVersion snapshot not found."}
            rows = list((ver.snapshot_json or {}).get("rows") or [])
            if row_indices is not None:
                wanted = set(row_indices)
                rows = [r for r in rows if int(r.get("row_index", -1)) in wanted]
            return {
                "valid": True,
                "dataset_id": ds.id,
                "dataset_version_id": ver.id,
                "test_case_id": ds.test_case_id,
                "rows": rows,
            }

    def update_execution_status(
        self,
        execution_id: str,
        *,
        status: str,
        browser_session_id: str | None = None,
        total_test_cases: int | None = None,
        action_count: int | None = None,
        retry_count: int | None = None,
        llm_calls_used: int | None = None,
        llm_tokens_used: int | None = None,
        error_message: str | None = None,
        started: bool = False,
        completed: bool = False,
        stats: dict[str, Any] | None = None,
    ) -> None:
        with SessionLocal() as db:
            ex = db.get(TestExecution, execution_id)
            if ex is None:
                return
            ex.status = status
            if browser_session_id is not None or status in {"completed", "failed", "cancelled", "interrupted"}:
                ex.browser_session_id = browser_session_id
            if total_test_cases is not None:
                ex.total_test_cases = total_test_cases
            if action_count is not None:
                ex.action_count = action_count
            if retry_count is not None:
                ex.retry_count = retry_count
            if llm_calls_used is not None:
                ex.llm_calls_used = llm_calls_used
            if llm_tokens_used is not None:
                ex.llm_tokens_used = llm_tokens_used
            if error_message is not None:
                ex.error_message = redact_sensitive_text(error_message)
            if started and ex.started_at is None:
                ex.started_at = utc_now()
            if completed:
                ex.completed_at = utc_now()
            if stats is not None:
                ex.stats_json = {**(ex.stats_json or {}), **stats}
            db.commit()

    def ensure_case_execution(
        self,
        *,
        execution_id: str,
        test_case_id: str,
        title: str,
        order_index: int,
        dataset_row_index: int | None = None,
        dataset_version_id: str | None = None,
    ) -> str:
        with SessionLocal() as db:
            repo = ExecutionRepository(db)
            existing = repo.get_case_execution(execution_id, test_case_id)
            if existing is not None:
                return existing.id
            row = TestCaseExecution(
                execution_id=execution_id,
                test_case_id=test_case_id,
                title=title,
                order_index=order_index,
                dataset_row_index=dataset_row_index,
                dataset_version_id=dataset_version_id,
                outcome="running",
                started_at=utc_now(),
            )
            db.add(row)
            db.commit()
            return row.id

    def finalize_case_execution(
        self,
        *,
        execution_id: str,
        test_case_id: str,
        outcome: str,
        assertion_results: list[dict[str, Any]],
        error_message: str | None = None,
        duration_ms: float | None = None,
        precondition_results: list[dict[str, Any]] | None = None,
        evidence_refs: dict[str, Any] | None = None,
        cleanup_results: list[dict[str, Any]] | None = None,
        case_metrics: dict[str, Any] | None = None,
        generated_unique_ids: list[str] | None = None,
        dataset_id: str | None = None,
        dataset_version_id: str | None = None,
        dataset_row_index: int | None = None,
        healed_count: int = 0,
        healing_status: str = "none",
    ) -> None:
        with SessionLocal() as db:
            repo = ExecutionRepository(db)
            row = repo.get_case_execution(execution_id, test_case_id)
            if row is not None:
                row.outcome = outcome
                row.assertion_results_json = assertion_results
                if precondition_results is not None:
                    row.precondition_results_json = precondition_results
                if evidence_refs is not None:
                    row.evidence_refs_json = evidence_refs
                if cleanup_results is not None:
                    row.cleanup_results_json = cleanup_results
                if case_metrics is not None:
                    row.metrics_json = case_metrics
                if duration_ms is not None:
                    row.duration_ms = duration_ms
                if generated_unique_ids is not None:
                    row.generated_unique_ids_json = list(generated_unique_ids)
                row.healed_count = healed_count
                row.healing_status = healing_status
                row.error_message = redact_sensitive_text(error_message) if error_message else None
                row.completed_at = utc_now()

            if dataset_id is not None and dataset_row_index is not None:
                db.add(
                    DatasetExecutionLink(
                        dataset_id=dataset_id,
                        dataset_version_id=dataset_version_id,
                        execution_id=execution_id,
                        test_case_id=test_case_id,
                        dataset_row_index=dataset_row_index,
                        outcome=outcome,
                        generated_unique_ids_json=list(generated_unique_ids or []),
                    )
                )

            ex = db.get(TestExecution, execution_id)
            if ex is not None:
                cases = repo.list_case_executions(execution_id)
                ex.completed_test_cases = sum(
                    1 for c in cases if c.outcome not in {"pending", "running"}
                )
                ex.passed_count = sum(1 for c in cases if c.outcome == "passed")
                ex.failed_count = sum(1 for c in cases if c.outcome == "failed")
                ex.blocked_count = sum(1 for c in cases if c.outcome == "blocked")
                ex.automation_error_count = sum(
                    1 for c in cases if c.outcome == "automation_error"
                )
                ex.inconclusive_count = sum(1 for c in cases if c.outcome == "inconclusive")
                ex.skipped_count = sum(1 for c in cases if c.outcome == "skipped")
                ex.cancelled_count = sum(1 for c in cases if c.outcome == "cancelled")
            db.commit()

    def record_assertion_executions(
        self,
        *,
        execution_id: str,
        test_case_id: str,
        assertions: list[dict[str, Any]],
    ) -> int:
        """Persist normalised per-assertion records idempotently without duplicating on replay."""
        recorded = 0
        with SessionLocal() as db:
            repo = ExecutionRepository(db)
            case_row = repo.get_case_execution(execution_id, test_case_id)
            if case_row is None:
                return 0
            for idx, item in enumerate(assertions):
                a_id = item.get("assertion_id") or item.get("id")
                idem_key = f"{test_case_id}:assert:{idx}:{a_id or item.get('assertion_type', '')}"
                if repo.get_assertion_by_idempotency(execution_id, idem_key) is not None:
                    continue
                exp_val = item.get("expected_value")
                act_val = item.get("actual_value")
                if isinstance(exp_val, str):
                    exp_val = redact_sensitive_text(exp_val)
                if isinstance(act_val, str):
                    act_val = redact_sensitive_text(act_val)
                db.add(
                    TestAssertionExecution(
                        execution_id=execution_id,
                        test_case_execution_id=case_row.id,
                        test_case_id=test_case_id,
                        idempotency_key=idem_key,
                        assertion_id=str(a_id) if a_id else None,
                        assertion_type=str(item.get("assertion_type", "unknown")),
                        status=str(item.get("status", "inconclusive")),
                        critical=bool(item.get("critical", True)),
                        validation_layer=str(item.get("validation_layer", "ui")),
                        expected_value_json=exp_val,
                        actual_value_json=act_val,
                        duration_ms=float(item.get("duration_ms", 0.0) or 0.0),
                        timeout_ms=item.get("timeout_ms"),
                        failure_reason=item.get("failure_reason"),
                        message=redact_sensitive_text(str(item.get("message", ""))),
                        requirement_id=item.get("requirement_id"),
                        evidence_refs_json=list(item.get("evidence_refs") or []),
                    )
                )
                recorded += 1
            db.commit()
        return recorded

    def compute_execution_metrics(
        self,
        *,
        execution_id: str,
        total_planned_tests: int,
        started_at_iso: str | None = None,
    ) -> dict[str, Any]:
        """Compute full Module 6 execution metrics from persisted case and assertion records."""
        calc = ExecutionMetricsCalculator()
        with SessionLocal() as db:
            repo = ExecutionRepository(db)
            ex = db.get(TestExecution, execution_id)
            cases = list(repo.list_case_executions(execution_id))
            asserts = list(repo.list_assertion_executions(execution_id))
            total_dur_ms = 0.0
            if ex is not None and ex.started_at is not None:
                end_t = ex.completed_at or utc_now()
                start_t = ex.started_at
                if start_t.tzinfo is None:
                    end_t = end_t.replace(tzinfo=None)
                total_dur_ms = max(0.0, (end_t - start_t).total_seconds() * 1000.0)
            metrics = calc.calculate(
                total_planned_tests=total_planned_tests,
                case_rows=cases,
                assertion_rows=asserts if asserts else None,
                total_execution_duration_ms=total_dur_ms,
            )
            return metrics.model_dump(mode="json")

    def record_step_execution(
        self,
        *,
        execution_id: str,
        test_case_id: str,
        idempotency_key: str,
        step_order: int,
        action: str,
        result: dict[str, Any],
        started_at: Any = None,
        completed_at: Any = None,
        sanitised_parameters: dict[str, Any] | None = None,
        evidence_refs: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Record step result idempotently. Returns False if idempotency_key was already recorded."""
        with SessionLocal() as db:
            repo = ExecutionRepository(db)
            if repo.get_step_by_idempotency(execution_id, idempotency_key) is not None:
                return False
            case_row = repo.get_case_execution(execution_id, test_case_id)
            if case_row is None:
                return False

            db.add(
                TestStepExecution(
                    execution_id=execution_id,
                    test_case_execution_id=case_row.id,
                    test_case_id=test_case_id,
                    idempotency_key=idempotency_key,
                    step_order=step_order,
                    action=action,
                    status=str(result.get("status", "error")),
                    duration_ms=float(result.get("duration_ms", 0.0) or 0.0),
                    sanitised_parameters_json=_sanitise_payload(sanitised_parameters or {}),
                    result_data_json=_sanitise_payload(dict(result.get("data") or {})),
                    evidence_refs_json=list(evidence_refs or []),
                    error_code=result.get("error_code"),
                    error_message=redact_sensitive_text(result.get("error_message")),
                    started_at=started_at,
                    completed_at=completed_at,
                )
            )
            db.commit()
            return True

    def step_already_executed(self, execution_id: str, idempotency_key: str) -> dict[str, Any] | None:
        """Check DB idempotency store before re-executing a step on resume."""
        with SessionLocal() as db:
            row = ExecutionRepository(db).get_step_by_idempotency(execution_id, idempotency_key)
            if row is None:
                return None
            return {
                "action": row.action,
                "status": row.status,
                "duration_ms": row.duration_ms,
                "data": row.result_data_json,
                "error_code": row.error_code,
                "error_message": row.error_message,
            }

    def record_failure(
        self,
        *,
        execution_id: str,
        test_case_id: str | None,
        step_order: int | None,
        classification: FailureClassificationSchema,
    ) -> None:
        with SessionLocal() as db:
            case_exec_id = None
            if test_case_id:
                c = ExecutionRepository(db).get_case_execution(execution_id, test_case_id)
                if c is not None:
                    case_exec_id = c.id
            db.add(
                FailureClassification(
                    execution_id=execution_id,
                    test_case_execution_id=case_exec_id,
                    step_order=step_order,
                    category=classification.category,
                    is_application_defect=classification.is_application_defect,
                    recoverable=classification.recoverable,
                    message=redact_sensitive_text(classification.message),
                    details_json=_sanitise_payload(classification.details),
                )
            )
            db.commit()

    def record_recovery_attempt(
        self,
        *,
        execution_id: str,
        test_case_id: str | None,
        step_order: int,
        strategy_name: str,
        attempt_number: int,
        succeeded: bool,
        message: str,
    ) -> None:
        with SessionLocal() as db:
            case_exec_id = None
            if test_case_id:
                c = ExecutionRepository(db).get_case_execution(execution_id, test_case_id)
                if c is not None:
                    case_exec_id = c.id
            db.add(
                RecoveryAttempt(
                    execution_id=execution_id,
                    test_case_execution_id=case_exec_id,
                    step_order=step_order,
                    strategy_name=strategy_name,
                    attempt_number=attempt_number,
                    succeeded=succeeded,
                    message=redact_sensitive_text(message),
                )
            )
            db.commit()

    def get_or_create_approval_request(
        self,
        *,
        execution_id: str,
        test_case_id: str,
        step_order: int,
        approved_version_id: str,
        owner_id: str,
        action: str,
        parameters: dict[str, Any],
        risk_level: str,
        risk_reasons: list[str],
        ttl_seconds: int,
    ) -> dict[str, Any]:
        """Idempotently create or fetch a step approval request, expiring stale ones."""
        with SessionLocal() as db:
            repo = ExecutionRepository(db)
            existing = repo.get_approval_for_step(
                execution_id=execution_id,
                test_case_id=test_case_id,
                step_order=step_order,
                approved_version_id=approved_version_id,
            )
            now = utc_now()
            if existing is not None:
                exp = existing.expires_at
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=now.tzinfo)
                if existing.status == "pending" and now >= exp:
                    existing.status = "expired"
                    existing.decided_at = now
                    db.commit()
                return {
                    "id": existing.id,
                    "status": existing.status,
                    "created": False,
                }

            req = ExecutionApprovalRequest(
                execution_id=execution_id,
                test_case_id=test_case_id,
                step_order=step_order,
                approved_version_id=approved_version_id,
                owner_id=owner_id,
                action=action,
                parameters_json=_sanitise_payload(parameters),
                risk_level=risk_level,
                risk_reasons_json=risk_reasons,
                status="pending",
                expires_at=now + timedelta(seconds=ttl_seconds),
            )
            db.add(req)
            db.commit()
            return {"id": req.id, "status": req.status, "created": True}

    def get_healing_attempt_by_idempotency(
        self, execution_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        """Fetch persisted HealingAttempt state for idempotent LangGraph interrupt replay."""
        with SessionLocal() as db:
            row = (
                db.query(HealingAttempt)
                .filter(
                    HealingAttempt.execution_id == execution_id,
                    HealingAttempt.idempotency_key == idempotency_key,
                )
                .first()
            )
            if row is None:
                return None
            appr = (
                db.query(HealingApprovalRecord)
                .filter(HealingApprovalRecord.healing_attempt_id == row.id)
                .order_by(HealingApprovalRecord.created_at.desc())
                .first()
            )
            return {
                "id": row.id,
                "status": row.status,
                "strategy_name": row.strategy_name,
                "healing_level": row.healing_level,
                "decision_category": row.decision_category,
                "proposed_locator": row.proposed_locator_json,
                "requires_approval": row.requires_approval,
                "approval_status": appr.status if appr else row.approval_status,
                "approval_id": appr.id if appr else None,
                "confidence_score": row.confidence_score,
                "message": row.message,
            }

    def record_approved_healing_override(
        self,
        *,
        attempt_id: str,
        execution_id: str,
        approved_version_id: str,
        test_case_id: str,
        step_order: int,
        original_locator: dict[str, Any],
        override_locator: dict[str, Any],
        reviewer: str | None = None,
    ) -> None:
        with SessionLocal() as db:
            row = db.get(HealingAttempt, attempt_id)
            if row is not None:
                row.approval_status = "approved"
                row.status = "healed_pending_verification"
            existing_ov = (
                db.query(ExecutionLocatorOverride)
                .filter(
                    ExecutionLocatorOverride.execution_id == execution_id,
                    ExecutionLocatorOverride.test_case_id == test_case_id,
                    ExecutionLocatorOverride.step_order == step_order,
                )
                .first()
            )
            if existing_ov is not None:
                existing_ov.healing_attempt_id = attempt_id
                existing_ov.override_locator_json = override_locator
            else:
                db.add(
                    ExecutionLocatorOverride(
                        execution_id=execution_id,
                        healing_attempt_id=attempt_id,
                        approved_version_id=approved_version_id,
                        test_case_id=test_case_id,
                        step_order=step_order,
                        original_locator_json=original_locator,
                        override_locator_json=override_locator,
                        verified=False,
                    )
                )
            db.commit()

    def finalize_healing_verification(
        self,
        *,
        settings: Settings,
        execution_id: str,
        attempt_ids: list[str],
        assertions_passed: bool,
        has_assertions: bool,
        after_screenshot: dict[str, Any] | None = None,
        page_url: str | None = None,
        page_fingerprint: str | None = None,
        discovery_run_id: str | None = None,
    ) -> int:
        """Promote verified healing attempts into memory ONLY after required assertions satisfy verification."""
        if not attempt_ids:
            return 0
        from app.healing.memory import HealingMemoryService

        verified_count = 0
        require_assert = settings.HEALING_REQUIRE_ASSERTION_VERIFICATION
        can_verify = assertions_passed and (has_assertions or not require_assert)

        with SessionLocal() as db:
            mem = HealingMemoryService(db, settings)
            ex = db.get(TestExecution, execution_id)
            for aid in attempt_ids:
                row = db.get(HealingAttempt, aid)
                if row is None or row.status in {"rejected", "blocked", "not_recoverable"}:
                    continue
                ev = dict(row.evidence_json or {})
                if after_screenshot is not None:
                    ev["after_screenshot"] = after_screenshot
                ev["assertion_verified"] = bool(can_verify)
                row.evidence_json = ev

                if can_verify:
                    row.status = "verified_healed"
                    row.verification_status = "verified"
                    verified_count += 1
                    ov = (
                        db.query(ExecutionLocatorOverride)
                        .filter(
                            ExecutionLocatorOverride.healing_attempt_id == row.id,
                        )
                        .first()
                    )
                    if ov is not None:
                        ov.verified = True
                    mem.promote_verified_attempt(
                        attempt=row,
                        page_url=page_url or ev.get("page_url"),
                        page_fingerprint=page_fingerprint,
                        discovery_run_id=discovery_run_id,
                        approval_reference=row.approval_status,
                    )
                else:
                    row.status = "inconclusive" if (assertions_passed and not has_assertions and require_assert) else "failed"
                    row.verification_status = "unverified"
                    if row.memory_mapping_id:
                        mem.record_reuse_failure(
                            row.memory_mapping_id,
                            "Original required assertions failed after memory-based healing.",
                        )
            if ex is not None:
                ex.healing_attempts_count = (
                    db.query(HealingAttempt)
                    .filter(HealingAttempt.execution_id == execution_id)
                    .count()
                )
                ex.verified_healings_count = (
                    db.query(HealingAttempt)
                    .filter(
                        HealingAttempt.execution_id == execution_id,
                        HealingAttempt.status == "verified_healed",
                    )
                    .count()
                )
            db.commit()
        return verified_count

    def update_execution_healing_counters(self, execution_id: str) -> None:
        with SessionLocal() as db:
            ex = db.get(TestExecution, execution_id)
            if ex is not None:
                ex.healing_attempts_count = (
                    db.query(HealingAttempt)
                    .filter(HealingAttempt.execution_id == execution_id)
                    .count()
                )
                ex.verified_healings_count = (
                    db.query(HealingAttempt)
                    .filter(
                        HealingAttempt.execution_id == execution_id,
                        HealingAttempt.status == "verified_healed",
                    )
                    .count()
                )
                db.commit()


@dataclass
class ExecutionRuntime:
    """Non-serialisable runtime dependencies injected via LangGraph config."""

    settings: Settings
    browser_adapter: BaseExecutionBrowserAdapter
    recovery_strategy: Any
    assertion_evaluator: Any
    event_emitter: ExecutionEventEmitter
    persistence: ExecutionPersistenceService
    cancel_event: asyncio.Event
    execution_engine: "ExecutionEngine | None" = None
    approved_snapshot: dict[str, Any] = field(default_factory=dict)
    credential_vault: dict[str, str] = field(default_factory=dict)
    dataset_id: str | None = None
    dataset_version_id: str | None = None
    dataset_rows: list[dict[str, Any]] = field(default_factory=list)
    dataset_target_case_id: str | None = None
    captured_outputs: dict[str, Any] = field(default_factory=dict)
    discovered_elements: dict[str, dict[str, Any]] = field(default_factory=dict)
    discovery_run_id: str | None = None
    latest_full_observation: dict[str, Any] | None = None
    recent_network_events: list[dict[str, Any]] = field(default_factory=list)
    healing_enabled_override: bool | None = None
    healing_llm_override: bool | None = None
    evidence_service: Any | None = None
    evidence_policy_overrides: dict[str, Any] | None = None
    rca_service: Any | None = None
    rca_llm_enabled_override: bool | None = None
