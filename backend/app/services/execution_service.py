"""Execution orchestration service, bounded background coordinator, HITL approval, and resume."""

import asyncio
from dataclasses import dataclass
import logging
from typing import Any
import uuid

from langgraph.errors import GraphRecursionError
from langgraph.types import Command
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.agents.assertions import BaseAssertionEvaluator
from app.agents.checkpointer import SQLiteCheckpointSaver, resolve_checkpoint_db_path
from app.agents.graph import build_execution_graph
from app.agents.recovery import BaseRecoveryStrategy, DeterministicRecoveryStrategy
from app.agents.runtime import (
    BaseExecutionBrowserAdapter,
    ExecutionEventEmitter,
    ExecutionPersistenceService,
    ExecutionRuntime,
    Module2BrowserAdapter,
)
from app.agents.state import AgentOrchestrationState
from app.browser.engine import BrowserEngine
from app.core.config import Settings
from app.core.exceptions import (
    ExecutionAccessDeniedError,
    ExecutionLimitError,
    ExecutionStateError,
    NotFoundError,
    PlanApprovalError,
    ValidationError,
)
from app.database.session import SessionLocal
from app.evidence.service import EvidenceService
from app.execution.assertion_engine import AssertionEngine
from app.execution.engine import ExecutionEngine
from app.execution.schemas import ExecutionMetricsSchema
from app.healing.engine import SelfHealingEngine
from app.llm.service import LLMService
from app.models.discovery import DiscoveredElement
from app.models.execution import ExecutionApprovalRequest, TestExecution
from app.models.healing import HealingApprovalRecord
from app.models.planning import TestPlan, TestPlanVersion
from app.models.test_data import TestDataset, TestDatasetVersion
from app.rca.service import RCAService
from app.repositories.execution_repository import ExecutionRepository
from app.schemas.execution import (
    ApprovalDecisionRequest,
    ExecutionApprovalRequestSchema,
    ExecutionEventSchema,
    ExecutionProgressSchema,
    FailureClassificationDetailSchema,
    ResumeExecutionRequest,
    StartExecutionRequest,
    TestAssertionExecutionSchema,
    TestCaseExecutionSchema,
    TestExecutionSummarySchema,
    TestStepExecutionSchema,
)
from app.utils.datetime import utc_now

logger = logging.getLogger("ztest.services.execution")


@dataclass(slots=True)
class _ActiveExecutionHandle:
    task: asyncio.Task[None]
    cancel_event: asyncio.Event


class ExecutionCoordinator:
    """Manages LangGraph compilation, SQLite checkpointing, background tasks, and lifecycle recovery."""

    def __init__(
        self,
        settings: Settings,
        browser_engine: BrowserEngine | None = None,
        *,
        browser_adapter: BaseExecutionBrowserAdapter | None = None,
        recovery_strategy: BaseRecoveryStrategy | None = None,
        assertion_evaluator: BaseAssertionEvaluator | None = None,
        healing_llm_service: LLMService | None = None,
        rca_service: RCAService | None = None,
        rca_llm_service: LLMService | None = None,
    ) -> None:
        self.settings = settings
        self.browser_adapter: BaseExecutionBrowserAdapter = browser_adapter or Module2BrowserAdapter(
            browser_engine  # type: ignore[arg-type]
        )
        self.healing_llm_service = healing_llm_service or (
            LLMService(settings) if settings.HEALING_LLM_ENABLED else None
        )
        self.rca_llm_service = rca_llm_service or (
            LLMService(settings) if settings.RCA_LLM_ENABLED else None
        )
        self.recovery_strategy = recovery_strategy or (
            SelfHealingEngine(settings, llm_service=self.healing_llm_service)
            if settings.HEALING_ENABLED
            else DeterministicRecoveryStrategy()
        )
        self.assertion_evaluator = assertion_evaluator or AssertionEngine(settings)
        self.execution_engine = ExecutionEngine(settings)
        self.evidence_service = EvidenceService(settings)
        self.rca_service = rca_service or RCAService(settings, llm_service=self.rca_llm_service)
        self.event_emitter = ExecutionEventEmitter()
        self.persistence = ExecutionPersistenceService()
        self._active_tasks: dict[str, _ActiveExecutionHandle] = {}
        self._lock = asyncio.Lock()

        self.checkpointer: SQLiteCheckpointSaver | None = (
            SQLiteCheckpointSaver(resolve_checkpoint_db_path(settings))
            if settings.AGENT_CHECKPOINT_ENABLED
            else None
        )
        self.graph = build_execution_graph(checkpointer=self.checkpointer)

    def recover_on_startup(self) -> int:
        """Mark stale active executions left by an unexpected restart as interrupted."""
        with SessionLocal() as db:
            inspector = inspect(db.get_bind())
            if not inspector.has_table("test_executions"):
                return 0
            recovered = ExecutionRepository(db).mark_stale_active_executions_interrupted()
            db.commit()
            if recovered:
                logger.warning(
                    "Marked interrupted executions after backend restart",
                    extra={"recovered_count": recovered},
                )
            return recovered

    def active_execution_count(self) -> int:
        return len(self._active_tasks)

    async def drain_terminal_tasks(self) -> None:
        """Join terminal runs before admitting another execution; never overlap browser cleanup."""
        terminal = {"completed", "failed", "cancelled", "interrupted", "awaiting_approval", "paused"}
        retiring = []
        with SessionLocal() as db:
            for execution_id, handle in list(self._active_tasks.items()):
                record = db.get(TestExecution, execution_id)
                if handle.task.done() or (record is not None and record.status in terminal):
                    retiring.append(handle.task)
        if retiring:
            await asyncio.wait(retiring, timeout=2.0)

    def active_execution_ids(self) -> set[str]:
        return set(self._active_tasks.keys())

    async def launch_execution(
        self,
        *,
        execution_id: str,
        thread_id: str,
        owner_id: str,
        test_plan_id: str,
        application_id: str,
        approved_version_id: str,
        approved_version_number: int,
        require_step_approval_for_high_risk: bool,
        credential_vault: dict[str, str] | None = None,
        dataset_id: str | None = None,
        dataset_row_indices: list[int] | None = None,
        healing_enabled: bool | None = None,
        healing_llm_enabled: bool | None = None,
        evidence_policy: dict[str, Any] | None = None,
        rca_enabled: bool | None = None,
        rca_llm_enabled: bool | None = None,
        application_version: str | None = None,
        resume_command: Command | None = None,
    ) -> None:
        """Start or resume an orchestrated LangGraph execution in a bounded background task."""
        await self.drain_terminal_tasks()
        async with self._lock:
            max_conc = self.settings.AGENT_MAX_CONCURRENT_EXECUTIONS
            if len(self._active_tasks) >= max_conc:
                raise ExecutionLimitError(max_conc)

            cancel_event = asyncio.Event()
            task = asyncio.create_task(
                self._run_graph_task(
                    execution_id=execution_id,
                    thread_id=thread_id,
                    owner_id=owner_id,
                    test_plan_id=test_plan_id,
                    application_id=application_id,
                    approved_version_id=approved_version_id,
                    approved_version_number=approved_version_number,
                    require_step_approval_for_high_risk=require_step_approval_for_high_risk,
                    credential_vault=credential_vault or {},
                    dataset_id=dataset_id,
                    dataset_row_indices=dataset_row_indices,
                    healing_enabled=healing_enabled,
                    healing_llm_enabled=healing_llm_enabled,
                    evidence_policy=evidence_policy,
                    rca_enabled=rca_enabled,
                    rca_llm_enabled=rca_llm_enabled,
                    application_version=application_version,
                    cancel_event=cancel_event,
                    resume_command=resume_command,
                ),
                name=f"ztest-exec-{execution_id[:8]}",
            )
            self._active_tasks[execution_id] = _ActiveExecutionHandle(
                task=task, cancel_event=cancel_event
            )
            task.add_done_callback(lambda _t: self._active_tasks.pop(execution_id, None))

    def request_cancel(self, execution_id: str) -> bool:
        """Signal an active execution task to cancel cleanly."""
        handle = self._active_tasks.get(execution_id)
        if handle is None:
            return False
        handle.cancel_event.set()
        return True

    async def await_execution(self, execution_id: str) -> None:
        """Await completion or pause of an active background execution task (useful in tests)."""
        handle = self._active_tasks.get(execution_id)
        if handle is not None:
            await handle.task

    async def get_checkpoint_state(self, thread_id: str, owner_id: str) -> dict[str, Any] | None:
        """Retrieve checkpointed state values after verifying thread ownership."""
        if self.checkpointer is None:
            return None
        self.checkpointer.verify_thread_ownership(thread_id, owner_id)
        config = {"configurable": {"thread_id": thread_id, "owner_id": owner_id}}
        snapshot = await self.graph.aget_state(config)
        if snapshot is None or not snapshot.values:
            return None
        return dict(snapshot.values)

    async def shutdown(self) -> None:
        """Cancel active executions, await cleanup, and close the SQLite checkpointer."""
        handles = list(self._active_tasks.values())
        for h in handles:
            h.cancel_event.set()
        for h in handles:
            try:
                await h.task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug("Ignored execution shutdown error", extra={"error": str(exc)})
        self._active_tasks.clear()
        if self.checkpointer is not None:
            self.checkpointer.close()

    async def _run_graph_task(
        self,
        *,
        execution_id: str,
        thread_id: str,
        owner_id: str,
        test_plan_id: str,
        application_id: str,
        approved_version_id: str,
        approved_version_number: int,
        require_step_approval_for_high_risk: bool,
        credential_vault: dict[str, str],
        dataset_id: str | None,
        dataset_row_indices: list[int] | None,
        healing_enabled: bool | None,
        healing_llm_enabled: bool | None,
        evidence_policy: dict[str, Any] | None,
        rca_enabled: bool | None = None,
        rca_llm_enabled: bool | None = None,
        application_version: str | None = None,
        cancel_event: asyncio.Event | None = None,
        resume_command: Command | None = None,
    ) -> None:
        assert cancel_event is not None
        loaded = self.persistence.load_approved_plan_context(
            test_plan_id=test_plan_id,
            owner_id=owner_id,
        )
        snap = dict(loaded.get("snapshot") or {}) if loaded.get("valid") else {}
        # Pin runtime to this execution's immutable version, including restart/resume.
        with SessionLocal() as db:
            execution_record = db.get(TestExecution, execution_id)
            pinned = db.get(TestPlanVersion, approved_version_id)
            if pinned is not None:
                snap = dict(pinned.snapshot_json or {})
            selected = (execution_record.stats_json or {}).get("selected_test_case_ids") if execution_record else None
            if execution_record is not None:
                dataset_row_indices = (execution_record.stats_json or {}).get("dataset_row_indices", dataset_row_indices)
            if selected:
                snap["test_cases"] = [c for c in snap.get("test_cases", []) if c["id"] in selected]
        if loaded.get("valid") and not snap.get("base_url") and loaded.get("base_url"):
            snap["base_url"] = loaded["base_url"]
        discovery_run_id = snap.get("discovery_run_id")
        disc_elements: dict[str, dict[str, Any]] = {}
        if discovery_run_id:
            with SessionLocal() as db:
                for el in (
                    db.query(DiscoveredElement)
                    .filter(DiscoveredElement.discovery_run_id == str(discovery_run_id))
                    .limit(500)
                    .all()
                ):
                    disc_elements[el.element_key] = {
                        "element_id": el.id,
                        "page_id": el.page_id,
                        "tag": el.tag,
                        "role": el.role,
                        "accessible_name": el.accessible_name,
                        "label": el.label,
                        "placeholder": el.placeholder,
                        "text": el.accessible_name or el.label,
                        "field_type": el.input_type or el.category,
                        "test_id": el.test_id,
                        "sensitive": el.sensitive,
                        "locator_candidates": list(el.locator_candidates_json or []),
                    }
        ds_ctx: dict[str, Any] = {}
        if dataset_id:
            ds_ctx = self.persistence.load_approved_dataset_context(
                dataset_id=dataset_id,
                owner_id=owner_id,
                row_indices=dataset_row_indices,
            )
            if not ds_ctx.get("valid"):
                logger.warning(
                    "execution_dataset_context_invalid",
                    extra={"execution_id": execution_id, "reason": ds_ctx.get("reason")},
                )
                self.persistence.update_execution_status(execution_id, status="failed", completed=True,
                    error_message="Approved dataset context is unavailable; execution was not started.")
                return
            if ds_ctx.get("valid"):
                with SessionLocal() as db:
                    bound_execution = db.get(TestExecution, execution_id)
                    pinned_dataset = db.get(TestDatasetVersion, bound_execution.dataset_version_id) if bound_execution and bound_execution.dataset_version_id else None
                    if pinned_dataset is not None:
                        pinned_rows = list((pinned_dataset.snapshot_json or {}).get("rows") or [])
                        if dataset_row_indices is not None:
                            pinned_rows = [r for r in pinned_rows if r.get("row_index") in dataset_row_indices]
                        ds_ctx = {**ds_ctx, "rows": pinned_rows, "dataset_version_id": pinned_dataset.id}
        runtime = ExecutionRuntime(
            settings=self.settings,
            browser_adapter=self.browser_adapter,
            recovery_strategy=self.recovery_strategy,
            assertion_evaluator=self.assertion_evaluator,
            event_emitter=self.event_emitter,
            persistence=self.persistence,
            cancel_event=cancel_event,
            execution_engine=self.execution_engine,
            approved_snapshot=snap,
            credential_vault=credential_vault,
            dataset_id=ds_ctx.get("dataset_id") if ds_ctx.get("valid") else None,
            dataset_version_id=ds_ctx.get("dataset_version_id") if ds_ctx.get("valid") else None,
            dataset_rows=list(ds_ctx.get("rows") or []) if ds_ctx.get("valid") else [],
            dataset_target_case_id=ds_ctx.get("test_case_id") if ds_ctx.get("valid") else None,
            discovered_elements=disc_elements,
            discovery_run_id=str(discovery_run_id) if discovery_run_id else None,
            healing_enabled_override=healing_enabled,
            healing_llm_override=healing_llm_enabled,
            evidence_service=self.evidence_service,
            evidence_policy_overrides=evidence_policy,
            rca_service=self.rca_service,
            rca_llm_enabled_override=rca_llm_enabled,
        )

        config = {
            "configurable": {
                "thread_id": thread_id,
                "owner_id": owner_id,
                "runtime": runtime,
            },
            "recursion_limit": self.settings.AGENT_MAX_GRAPH_ITERATIONS,
        }

        if resume_command is not None:
            graph_input: Any = resume_command
        else:
            graph_input = AgentOrchestrationState(
                execution_id=execution_id,
                thread_id=thread_id,
                owner_id=owner_id,
                application_id=application_id,
                test_plan_id=test_plan_id,
                approved_version_id=approved_version_id,
                approved_version_number=approved_version_number,
                dataset_id=ds_ctx.get("dataset_id") if ds_ctx.get("valid") else dataset_id,
                dataset_version_id=ds_ctx.get("dataset_version_id") if ds_ctx.get("valid") else None,
                active_dataset_row_index=None,
                require_step_approval_for_high_risk=require_step_approval_for_high_risk,
                cancellation_requested=False,
                lifecycle_status="pending",
                assertion_result_refs=[],
                executed_side_effect_keys=[],
                evidence_policy=evidence_policy,
                rca_enabled=rca_enabled,
                rca_llm_enabled=rca_llm_enabled,
                rca_application_version=application_version,
                rca_llm_calls_used=0,
                rca_analysis_ids=[],
                rca_defect_draft_ids=[],
                reproduction_candidate_draft_ids=[],
            )

        try:
            await self.graph.ainvoke(graph_input, config=config)
        except GraphRecursionError:
            msg = (
                f"Execution halted: graph reached AGENT_MAX_GRAPH_ITERATIONS="
                f"{self.settings.AGENT_MAX_GRAPH_ITERATIONS}."
            )
            logger.error(msg, extra={"execution_id": execution_id})
            self.persistence.update_execution_status(
                execution_id, status="failed", error_message=msg, completed=True
            )
        except asyncio.CancelledError:
            self.persistence.update_execution_status(
                execution_id,
                status="cancelled",
                error_message="Execution task cancelled.",
                completed=True,
            )
            raise
        except Exception as exc:
            logger.exception("Unhandled LangGraph execution error", extra={"execution_id": execution_id})
            self.persistence.update_execution_status(
                execution_id,
                status="failed",
                error_message=str(exc),
                completed=True,
            )
        finally:
            # Guarantee browser & partial evidence cleanup on terminal failures where cleanup_node wasn't reached
            close_info: dict[str, Any] | None = None
            with SessionLocal() as db:
                ex = db.get(TestExecution, execution_id)
                if ex is not None and ex.status != "awaiting_approval":
                    if ex.browser_session_id:
                        sid = ex.browser_session_id
                        try:
                            close_info = await self.browser_adapter.close_session(sid, owner_id=owner_id)
                        except Exception:
                            close_info = None
                        ex.browser_session_id = None
                        db.commit()
                    if self.evidence_service.session_manager.get(execution_id) is not None:
                        try:
                            has_fail = bool(
                                ex.failed_count > 0
                                or ex.automation_error_count > 0
                                or ex.status in {"failed", "interrupted"}
                            )
                            self.evidence_service.finalize_execution_session(
                                execution_id=execution_id,
                                final_status=ex.status,
                                has_failures=has_fail,
                                trace_path=(close_info or {}).get("trace_path"),
                                video_path=(close_info or {}).get("video_path"),
                                remaining_network_events=(close_info or {}).get("remaining_network_events"),
                                remaining_console_events=(close_info or {}).get("remaining_console_events"),
                                browser_errors=(close_info or {}).get("errors"),
                            )
                        except Exception:
                            pass


class ExecutionService:
    """Application service exposing execution lifecycle, approvals, progress, and results."""

    def __init__(
        self,
        *,
        db: Session,
        coordinator: ExecutionCoordinator,
        settings: Settings,
    ) -> None:
        self.db = db
        self.coordinator = coordinator
        self.settings = settings
        self.repo = ExecutionRepository(db)

    async def start_execution(self, payload: StartExecutionRequest) -> TestExecutionSummarySchema:
        """Verify approved immutable test plan and launch bounded LangGraph execution."""
        plan = self.db.get(TestPlan, payload.test_plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{payload.test_plan_id}' was not found.")
        if plan.owner_id != payload.owner_id:
            raise ExecutionAccessDeniedError(payload.test_plan_id)
        if plan.status != "approved" or plan.approved_version_number is None:
            raise PlanApprovalError(
                f"Test plan '{plan.id}' must be approved before execution (status='{plan.status}')."
            )

        version_row = (
            self.db.query(TestPlanVersion)
            .filter(
                TestPlanVersion.test_plan_id == plan.id,
                TestPlanVersion.version_number == plan.approved_version_number,
                TestPlanVersion.is_immutable.is_(True),
            )
            .first()
        )
        if version_row is None:
            raise PlanApprovalError("Approved immutable TestPlanVersion snapshot not found.")

        cases = list((version_row.snapshot_json or {}).get("test_cases") or [])
        if payload.parent_execution_id:
            parent = self._require_owned_execution(payload.parent_execution_id, payload.owner_id)
            if parent.test_plan_id != plan.id or parent.approved_version_id != version_row.id:
                raise ValidationError("Retest requires the original approved plan version.")
        if payload.selected_test_case_ids:
            wanted_cases = set(payload.selected_test_case_ids)
            if not wanted_cases.issubset({c['id'] for c in cases}):
                raise ValidationError("Selected test cases are outside the approved plan.")
            cases = [c for c in cases if c['id'] in wanted_cases]
        if not cases:
            raise ValidationError("Approved test plan contains zero test cases.")

        dataset_id: str | None = None
        dataset_version_id: str | None = None
        total_cases_count = len(cases)
        if payload.dataset_id:
            ds = self.db.get(TestDataset, payload.dataset_id)
            if ds is None:
                raise NotFoundError(f"Test dataset '{payload.dataset_id}' was not found.")
            if ds.owner_id != payload.owner_id:
                raise ExecutionAccessDeniedError(payload.dataset_id)
            if ds.application_id != plan.application_id:
                raise ValidationError(
                    f"Dataset '{ds.id}' belongs to application '{ds.application_id}', not '{plan.application_id}'."
                )
            if ds.approval_status != "approved" or ds.approved_version_number is None:
                raise PlanApprovalError(
                    f"Test dataset '{ds.id}' must be approved before execution (status='{ds.approval_status}')."
                )
            ds_version = (
                self.db.query(TestDatasetVersion)
                .filter(
                    TestDatasetVersion.dataset_id == ds.id,
                    TestDatasetVersion.version_number == ds.approved_version_number,
                    TestDatasetVersion.is_immutable.is_(True),
                )
                .first()
            )
            if ds_version is None:
                raise PlanApprovalError("Approved immutable TestDatasetVersion snapshot not found.")
            rows = list((ds_version.snapshot_json or {}).get("rows") or [])
            if payload.dataset_row_indices is not None:
                wanted = set(payload.dataset_row_indices)
                rows = [r for r in rows if int(r.get("row_index", -1)) in wanted]
            if not rows:
                raise ValidationError("Selected approved dataset contains zero matching rows.")
            if len(rows) > self.settings.TEST_DATA_MAX_DATASETS_PER_TEST:
                raise ValidationError(
                    f"Selected dataset rows ({len(rows)}) exceed TEST_DATA_MAX_DATASETS_PER_TEST={self.settings.TEST_DATA_MAX_DATASETS_PER_TEST}."
                )
            matching_cases = [
                c for c in cases
                if (ds.test_case_id is None or str(c.get("id")) == ds.test_case_id)
            ] or cases
            total_cases_count = len(matching_cases) * len(rows)
            if total_cases_count > self.settings.AGENT_MAX_TEST_CASES_PER_EXECUTION:
                raise ValidationError(
                    f"Parameterized test expansion ({total_cases_count}) exceeds AGENT_MAX_TEST_CASES_PER_EXECUTION={self.settings.AGENT_MAX_TEST_CASES_PER_EXECUTION}."
                )
            dataset_id = ds.id
            dataset_version_id = ds_version.id

        await self.coordinator.drain_terminal_tasks()
        if self.coordinator.active_execution_count() >= self.settings.AGENT_MAX_CONCURRENT_EXECUTIONS:
            raise ExecutionLimitError(self.settings.AGENT_MAX_CONCURRENT_EXECUTIONS)

        execution_id = uuid.uuid4().hex
        thread_id = f"exec_{execution_id}"
        row = TestExecution(
            id=execution_id,
            application_id=plan.application_id,
            test_plan_id=plan.id,
            approved_version_id=version_row.id,
            approved_version_number=version_row.version_number,
            owner_id=payload.owner_id,
            thread_id=thread_id,
            dataset_id=dataset_id,
            dataset_version_id=dataset_version_id,
            status="pending",
            total_test_cases=total_cases_count,
            stats_json={"selected_test_case_ids": payload.selected_test_case_ids,
                        "parent_execution_id": payload.parent_execution_id,
                        "dataset_row_indices": payload.dataset_row_indices},
            require_step_approval_for_high_risk=payload.require_step_approval_for_high_risk,
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)

        try:
            await self.coordinator.launch_execution(
                execution_id=row.id,
                thread_id=row.thread_id,
                owner_id=row.owner_id,
                test_plan_id=plan.id,
                application_id=plan.application_id,
                approved_version_id=version_row.id,
                approved_version_number=version_row.version_number,
                require_step_approval_for_high_risk=payload.require_step_approval_for_high_risk,
                credential_vault=payload.test_account_credentials,
                dataset_id=dataset_id,
                dataset_row_indices=payload.dataset_row_indices,
                healing_enabled=payload.healing_enabled,
                healing_llm_enabled=payload.healing_llm_enabled,
                evidence_policy=payload.evidence_policy,
                rca_enabled=payload.rca_enabled,
                rca_llm_enabled=payload.rca_llm_enabled,
                application_version=payload.application_version,
            )
        except Exception:
            row.status = "failed"
            row.error_message = "Unable to schedule execution task."
            self.db.commit()
            raise

        return self._to_summary(row)

    def _require_owned_execution(self, execution_id: str, owner_id: str) -> TestExecution:
        ex = self.repo.get_by_id(execution_id)
        if ex is None:
            raise NotFoundError(f"Execution '{execution_id}' was not found.")
        if ex.owner_id != owner_id:
            raise ExecutionAccessDeniedError(execution_id)
        return ex

    def get_execution(self, execution_id: str, *, owner_id: str) -> TestExecutionSummarySchema:
        ex = self._require_owned_execution(execution_id, owner_id)
        return self._to_summary(ex)

    def list_executions(
        self,
        *,
        owner_id: str,
        test_plan_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[TestExecutionSummarySchema]:
        rows = self.repo.list_executions(
            owner_id=owner_id,
            test_plan_id=test_plan_id,
            status=status,
            limit=limit,
            offset=offset,
        )
        return [self._to_summary(r) for r in rows]

    async def get_progress(
        self, execution_id: str, *, owner_id: str
    ) -> ExecutionProgressSchema:
        ex = self._require_owned_execution(execution_id, owner_id)
        ckpt_state = await self.coordinator.get_checkpoint_state(ex.thread_id, owner_id)
        pending_approvals = len(self.repo.list_approvals(execution_id, status="pending"))

        elapsed = 0.0
        if ex.started_at is not None:
            end_t = ex.completed_at or utc_now()
            start_t = ex.started_at
            if start_t.tzinfo is None:
                end_t = end_t.replace(tzinfo=None)
            elapsed = round(max(0.0, (end_t - start_t).total_seconds()), 2)

        return ExecutionProgressSchema(
            execution_id=ex.id,
            status=ex.status,  # type: ignore[arg-type]
            thread_id=ex.thread_id,
            total_test_cases=ex.total_test_cases,
            completed_test_cases=ex.completed_test_cases,
            current_test_index=(
                ckpt_state.get("current_test_index") if ckpt_state else None
            ),
            current_step_index=(
                ckpt_state.get("current_step_index") if ckpt_state else None
            ),
            action_count=ex.action_count,
            retry_count=ex.retry_count,
            llm_calls_used=ex.llm_calls_used,
            checkpoint_available=ckpt_state is not None,
            pending_approval_count=pending_approvals,
            elapsed_seconds=elapsed,
        )

    def list_case_results(
        self, execution_id: str, *, owner_id: str
    ) -> list[TestCaseExecutionSchema]:
        self._require_owned_execution(execution_id, owner_id)
        rows = self.repo.list_case_executions(execution_id)
        return [
            TestCaseExecutionSchema(
                id=r.id,
                execution_id=r.execution_id,
                test_case_id=r.test_case_id,
                title=r.title,
                order_index=r.order_index,
                dataset_row_index=r.dataset_row_index,
                dataset_version_id=r.dataset_version_id,
                generated_unique_ids=list(r.generated_unique_ids_json or []),
                healed_count=r.healed_count,
                healing_status=r.healing_status,
                outcome=r.outcome,  # type: ignore[arg-type]
                assertion_results=list(r.assertion_results_json or []),
                precondition_results=list(r.precondition_results_json or []),
                evidence_refs=dict(r.evidence_refs_json or {}),
                cleanup_results=list(r.cleanup_results_json or []),
                metrics=dict(r.metrics_json or {}),
                duration_ms=r.duration_ms,
                error_message=r.error_message,
                started_at=r.started_at,
                completed_at=r.completed_at,
            )
            for r in rows
        ]

    def list_step_results(
        self,
        execution_id: str,
        *,
        owner_id: str,
        test_case_execution_id: str | None = None,
    ) -> list[TestStepExecutionSchema]:
        self._require_owned_execution(execution_id, owner_id)
        rows = self.repo.list_step_executions(
            execution_id, test_case_execution_id=test_case_execution_id
        )
        return [
            TestStepExecutionSchema(
                id=r.id,
                execution_id=r.execution_id,
                test_case_execution_id=r.test_case_execution_id,
                test_case_id=r.test_case_id,
                step_order=r.step_order,
                action=r.action,
                status=r.status,
                duration_ms=r.duration_ms,
                sanitised_parameters=dict(r.sanitised_parameters_json or {}),
                result_data=dict(r.result_data_json or {}),
                evidence_refs=list(r.evidence_refs_json or []),
                error_code=r.error_code,
                error_message=r.error_message,
                started_at=r.started_at,
                completed_at=r.completed_at,
                executed_at=r.executed_at,
            )
            for r in rows
        ]

    def list_assertions(
        self,
        execution_id: str,
        *,
        owner_id: str,
        test_case_id: str | None = None,
        status: str | None = None,
    ) -> list[TestAssertionExecutionSchema]:
        """List normalised per-assertion evaluation records for an execution."""
        self._require_owned_execution(execution_id, owner_id)
        rows = self.repo.list_assertion_executions(
            execution_id, test_case_id=test_case_id, status=status
        )
        return [
            TestAssertionExecutionSchema(
                id=r.id,
                execution_id=r.execution_id,
                test_case_execution_id=r.test_case_execution_id,
                test_case_id=r.test_case_id,
                assertion_id=r.assertion_id,
                assertion_type=r.assertion_type,
                status=r.status,
                critical=r.critical,
                validation_layer=r.validation_layer,
                expected_value=r.expected_value_json,
                actual_value=r.actual_value_json,
                duration_ms=r.duration_ms,
                timeout_ms=r.timeout_ms,
                failure_reason=r.failure_reason,
                message=r.message,
                requirement_id=r.requirement_id,
                evidence_refs=list(r.evidence_refs_json or []),
                created_at=r.created_at,
            )
            for r in rows
        ]

    def get_metrics(self, execution_id: str, *, owner_id: str) -> ExecutionMetricsSchema:
        """Return computed execution metrics (recomputing live if still in progress)."""
        ex = self._require_owned_execution(execution_id, owner_id)
        raw_metrics = (ex.stats_json or {}).get("execution_metrics")
        if raw_metrics and ex.status in {"completed", "failed", "cancelled"}:
            return ExecutionMetricsSchema.model_validate(raw_metrics)
        calc = self.coordinator.execution_engine.metrics
        cases = list(self.repo.list_case_executions(execution_id))
        asserts = list(self.repo.list_assertion_executions(execution_id))
        total_dur_ms = 0.0
        if ex.started_at is not None:
            end_t = ex.completed_at or utc_now()
            start_t = ex.started_at
            if start_t.tzinfo is None:
                end_t = end_t.replace(tzinfo=None)
            total_dur_ms = max(0.0, (end_t - start_t).total_seconds() * 1000.0)
        return calc.calculate(
            total_planned_tests=ex.total_test_cases,
            case_rows=cases,
            assertion_rows=asserts if asserts else None,
            total_execution_duration_ms=total_dur_ms,
        )

    def list_failures(
        self, execution_id: str, *, owner_id: str
    ) -> list[FailureClassificationDetailSchema]:
        """List structured failure classifications recorded for an execution."""
        self._require_owned_execution(execution_id, owner_id)
        rows = self.repo.list_failures(execution_id)
        return [
            FailureClassificationDetailSchema(
                id=r.id,
                execution_id=r.execution_id,
                test_case_execution_id=r.test_case_execution_id,
                step_order=r.step_order,
                category=r.category,  # type: ignore[arg-type]
                is_application_defect=r.is_application_defect,
                recoverable=r.recoverable,
                message=r.message,
                details=dict(r.details_json or {}),
                created_at=r.created_at,
            )
            for r in rows
        ]

    def list_events(self, execution_id: str, *, owner_id: str) -> list[ExecutionEventSchema]:
        self._require_owned_execution(execution_id, owner_id)
        rows = self.repo.list_events(execution_id)
        return [
            ExecutionEventSchema(
                id=r.id,
                execution_id=r.execution_id,
                event_type=r.event_type,
                message=r.message,
                payload=dict(r.payload_json or {}),
                created_at=r.created_at,
            )
            for r in rows
        ]

    def list_approvals(
        self,
        execution_id: str,
        *,
        owner_id: str,
        status: str | None = None,
    ) -> list[ExecutionApprovalRequestSchema]:
        self._require_owned_execution(execution_id, owner_id)
        rows = self.repo.list_approvals(execution_id, status=status)
        return [self._to_approval_schema(r) for r in rows]

    def decide_approval(
        self,
        execution_id: str,
        approval_id: str,
        payload: ApprovalDecisionRequest,
        *,
        owner_id: str,
    ) -> ExecutionApprovalRequestSchema:
        """Record an authorised human decision on a pending approval request."""
        ex = self._require_owned_execution(execution_id, owner_id)
        req = self.db.get(ExecutionApprovalRequest, approval_id)
        if req is None or req.execution_id != execution_id:
            raise NotFoundError(f"Approval request '{approval_id}' was not found.")
        if req.owner_id != owner_id or req.approved_version_id != ex.approved_version_id:
            raise ExecutionAccessDeniedError(execution_id)
        if req.status != "pending":
            raise ExecutionStateError(
                f"Approval request '{approval_id}' is already in terminal state '{req.status}'."
            )

        now = utc_now()
        exp = req.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=now.tzinfo)
        if now >= exp:
            req.status = "expired"
            req.decided_at = now
            self.db.commit()
            raise ExecutionStateError(f"Approval request '{approval_id}' has expired.")

        req.status = payload.decision
        req.decision_by = payload.reviewer
        req.decision_comment = payload.comment
        req.decided_at = now
        self.db.commit()
        self.db.refresh(req)
        return self._to_approval_schema(req)

    async def resume_execution(
        self,
        execution_id: str,
        payload: ResumeExecutionRequest,
        *,
        owner_id: str,
    ) -> TestExecutionSummarySchema:
        """Resume an awaiting_approval, paused, or interrupted execution from its SQLite checkpoint."""
        ex = self._require_owned_execution(execution_id, owner_id)
        if ex.status not in {"awaiting_approval", "paused", "interrupted"}:
            raise ExecutionStateError(
                f"Execution '{execution_id}' in status '{ex.status}' cannot be resumed."
            )

        ckpt_state = await self.coordinator.get_checkpoint_state(ex.thread_id, owner_id)
        if ckpt_state is None:
            raise ExecutionStateError(
                f"No checkpoint found for execution '{execution_id}'; cannot resume safely."
            )

        resume_cmd: Command
        if ex.status == "awaiting_approval":
            approvals = self.repo.list_approvals(execution_id)
            heal_approvals = (
                self.db.query(HealingApprovalRecord)
                .filter(HealingApprovalRecord.execution_id == execution_id)
                .order_by(HealingApprovalRecord.created_at.desc())
                .all()
            )
            latest_step = approvals[-1] if approvals else None
            latest_heal = heal_approvals[0] if heal_approvals else None

            use_heal = bool(
                latest_heal is not None
                and (latest_step is None or latest_heal.created_at >= latest_step.created_at)
            )
            if use_heal and latest_heal is not None:
                if latest_heal.status == "pending":
                    raise ExecutionStateError(
                        f"Healing approval '{latest_heal.id}' is still pending; decide before resuming."
                    )
                resume_cmd = Command(
                    resume={
                        "decision": latest_heal.status,
                        "healing_attempt_id": latest_heal.healing_attempt_id,
                        "reviewer": latest_heal.decision_by or payload.reviewer,
                    }
                )
            elif latest_step is not None:
                if latest_step.status == "pending":
                    now = utc_now()
                    exp = latest_step.expires_at
                    if exp.tzinfo is None:
                        exp = exp.replace(tzinfo=now.tzinfo)
                    if now >= exp:
                        latest_step.status = "expired"
                        latest_step.decided_at = now
                        self.db.commit()
                    else:
                        raise ExecutionStateError(
                            f"Approval '{latest_step.id}' is still pending; decide before resuming."
                        )

                resume_cmd = Command(
                    resume={
                        "decision": latest_step.status,
                        "approval_id": latest_step.id,
                        "reviewer": latest_step.decision_by or payload.reviewer,
                    }
                )
            else:
                raise ExecutionStateError("No approval record found for awaiting_approval execution.")
        else:
            # Resuming an interrupted/paused execution from last checkpoint
            resume_cmd = Command(resume=None)

        await self.coordinator.drain_terminal_tasks()
        ex.status = "running"
        self.db.commit()
        await self.coordinator.launch_execution(
            execution_id=ex.id,
            thread_id=ex.thread_id,
            owner_id=ex.owner_id,
            test_plan_id=ex.test_plan_id,
            application_id=ex.application_id,
            approved_version_id=ex.approved_version_id,
            approved_version_number=ex.approved_version_number,
            require_step_approval_for_high_risk=ex.require_step_approval_for_high_risk,
            dataset_id=ex.dataset_id,
            resume_command=resume_cmd,
        )
        return self._to_summary(ex)

    async def cancel_execution(
        self, execution_id: str, *, owner_id: str
    ) -> TestExecutionSummarySchema:
        """Cancel a pending, running, awaiting_approval, or paused execution cleanly."""
        ex = self._require_owned_execution(execution_id, owner_id)
        if ex.status in {"completed", "failed", "cancelled"}:
            raise ExecutionStateError(
                f"Cannot cancel execution in terminal status '{ex.status}'."
            )

        signalled = self.coordinator.request_cancel(execution_id)
        if not signalled:
            if ex.browser_session_id:
                try:
                    await self.coordinator.browser_adapter.close_session(
                        ex.browser_session_id, owner_id=owner_id
                    )
                except Exception:
                    pass
                ex.browser_session_id = None
            ex.status = "cancelled"
            ex.completed_at = utc_now()
            self.db.commit()
            await self.coordinator.event_emitter.emit(
                execution_id=execution_id,
                event_type="execution_cancelled",
                message="Execution cancelled while paused/idle.",
            )
        self.db.refresh(ex)
        return self._to_summary(ex)

    @staticmethod
    def _to_summary(ex: TestExecution) -> TestExecutionSummarySchema:
        return TestExecutionSummarySchema(
            id=ex.id,
            application_id=ex.application_id,
            test_plan_id=ex.test_plan_id,
            approved_version_id=ex.approved_version_id,
            approved_version_number=ex.approved_version_number,
            owner_id=ex.owner_id,
            thread_id=ex.thread_id,
            dataset_id=ex.dataset_id,
            dataset_version_id=ex.dataset_version_id,
            healing_attempts_count=ex.healing_attempts_count,
            verified_healings_count=ex.verified_healings_count,
            status=ex.status,  # type: ignore[arg-type]
            browser_session_id=ex.browser_session_id,
            total_test_cases=ex.total_test_cases,
            completed_test_cases=ex.completed_test_cases,
            passed_count=ex.passed_count,
            failed_count=ex.failed_count,
            blocked_count=ex.blocked_count,
            automation_error_count=ex.automation_error_count,
            inconclusive_count=ex.inconclusive_count,
            skipped_count=ex.skipped_count,
            cancelled_count=ex.cancelled_count,
            action_count=ex.action_count,
            retry_count=ex.retry_count,
            llm_calls_used=ex.llm_calls_used,
            llm_tokens_used=ex.llm_tokens_used,
            stats=dict(ex.stats_json or {}),
            metrics=(
                ExecutionMetricsSchema.model_validate(ex.stats_json["execution_metrics"])
                if isinstance(ex.stats_json, dict) and ex.stats_json.get("execution_metrics")
                else None
            ),
            error_message=ex.error_message,
            started_at=ex.started_at,
            completed_at=ex.completed_at,
            created_at=ex.created_at,
        )

    @staticmethod
    def _to_approval_schema(req: ExecutionApprovalRequest) -> ExecutionApprovalRequestSchema:
        return ExecutionApprovalRequestSchema(
            id=req.id,
            execution_id=req.execution_id,
            test_case_id=req.test_case_id,
            step_order=req.step_order,
            approved_version_id=req.approved_version_id,
            owner_id=req.owner_id,
            action=req.action,
            parameters=dict(req.parameters_json or {}),
            risk_level=req.risk_level,
            risk_reasons=list(req.risk_reasons_json or []),
            status=req.status,  # type: ignore[arg-type]
            decision_by=req.decision_by,
            decision_comment=req.decision_comment,
            expires_at=req.expires_at,
            decided_at=req.decided_at,
            created_at=req.created_at,
        )
