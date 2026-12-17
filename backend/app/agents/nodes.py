"""Asynchronous LangGraph orchestration nodes for deterministic, bounded test execution."""

import inspect
import time
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from app.agents.failures import classify_action_failure
from app.agents.runtime import ExecutionRuntime
from app.agents.state import AgentOrchestrationState
from app.core.exceptions import TargetNotAuthorisedError, ZTestException
from app.core.security import sanitise_url, validate_target_url_policy
from app.database.session import SessionLocal
from app.discovery.url_utils import is_same_origin
from app.execution.schemas import AssertionEvaluationDetail
from app.schemas.browser import LocatorSpec, SupportedActionName
from app.test_data.runtime_resolver import RuntimeDataResolver
from app.test_data.unique_manager import UniqueDataManager
from app.utils.datetime import utc_now

_SUPPORTED_ACTIONS: frozenset[str] = frozenset(SupportedActionName.__args__)  # type: ignore[attr-defined]


def _get_execution_engine(runtime: ExecutionRuntime) -> Any:
    if runtime.execution_engine is not None:
        return runtime.execution_engine
    from app.execution.engine import ExecutionEngine

    return ExecutionEngine(runtime.settings)


def _get_runtime(config: RunnableConfig) -> ExecutionRuntime:
    return config["configurable"]["runtime"]


def _is_cancelled(state: AgentOrchestrationState, runtime: ExecutionRuntime) -> bool:
    return bool(state.get("cancellation_requested") or runtime.cancel_event.is_set())


def _is_timed_out(state: AgentOrchestrationState) -> bool:
    deadline = state.get("deadline_epoch")
    return deadline is not None and time.time() >= float(deadline)


def _get_test_cases(runtime: ExecutionRuntime) -> list[dict[str, Any]]:
    return list(runtime.approved_snapshot.get("test_cases") or [])


async def validate_plan_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Verify plan ownership, approval, immutability, supported actions, and target URLs."""
    runtime = _get_runtime(config)
    loaded = runtime.persistence.load_approved_plan_context(
        test_plan_id=state["test_plan_id"],
        owner_id=state["owner_id"],
    )
    if not loaded.get("valid"):
        reason = str(loaded.get("reason", "Approved plan validation failed."))
        return {
            "plan_valid": False,
            "lifecycle_status": "failed",
            "error_info": {"code": "INVALID_OR_UNAPPROVED_PLAN", "message": reason},
        }

    snapshot: dict[str, Any] = runtime.approved_snapshot or loaded["snapshot"]
    raw_test_cases = list(snapshot.get("test_cases") or [])
    if not raw_test_cases:
        return {
            "plan_valid": False,
            "lifecycle_status": "failed",
            "error_info": {"code": "EMPTY_TEST_PLAN", "message": "Approved plan has zero test cases."},
        }

    # Expand approved parameterized dataset rows while strictly honoring AGENT_MAX_TEST_CASES_PER_EXECUTION
    test_cases: list[dict[str, Any]] = []
    if runtime.dataset_rows:
        target_case_id = runtime.dataset_target_case_id
        matching = [
            tc for tc in raw_test_cases
            if (target_case_id is None or str(tc.get("id")) == target_case_id)
        ]
        if not matching:
            matching = raw_test_cases
        for tc in matching:
            for ds_row in runtime.dataset_rows:
                r_idx = int(ds_row.get("row_index", 0))
                cloned = dict(tc)
                cloned["base_test_case_id"] = str(tc["id"])
                cloned["id"] = f"{tc['id']}__row_{r_idx}"
                cloned["title"] = f"{tc['title']} [dataset row {r_idx}]"
                cloned["dataset_row"] = ds_row
                test_cases.append(cloned)
    else:
        test_cases = raw_test_cases

    if len(test_cases) > runtime.settings.AGENT_MAX_TEST_CASES_PER_EXECUTION:
        return {
            "plan_valid": False,
            "lifecycle_status": "failed",
            "error_info": {
                "code": "MAX_TEST_CASES_EXCEEDED",
                "message": (
                    f"Plan contains {len(test_cases)} cases, exceeding "
                    f"AGENT_MAX_TEST_CASES_PER_EXECUTION={runtime.settings.AGENT_MAX_TEST_CASES_PER_EXECUTION}."
                ),
            },
        }

    base_url = str(loaded["base_url"])
    for tc in test_cases:
        for step in tc.get("steps") or []:
            action = str(step.get("action", ""))
            if step.get("is_future_capability") or action not in _SUPPORTED_ACTIONS:
                return {
                    "plan_valid": False,
                    "lifecycle_status": "failed",
                    "error_info": {
                        "code": "UNSUPPORTED_CAPABILITY",
                        "message": f"Test case '{tc.get('title')}' uses unsupported action '{action}'.",
                    },
                }
            if action == "navigate" and step.get("url"):
                try:
                    validate_target_url_policy(str(step["url"]), runtime.settings)
                except TargetNotAuthorisedError as exc:
                    return {
                        "plan_valid": False,
                        "lifecycle_status": "failed",
                        "error_info": {"code": "TARGET_NOT_AUTHORISED", "message": exc.message},
                    }
                if not runtime.settings.DISCOVERY_ALLOW_EXTERNAL_LINKS and not is_same_origin(
                    str(step["url"]), base_url
                ):
                    return {
                        "plan_valid": False,
                        "lifecycle_status": "failed",
                        "error_info": {
                            "code": "EXTERNAL_NAVIGATION_BLOCKED",
                            "message": f"Step navigates outside authorised target origin '{base_url}'.",
                        },
                    }

    expanded_snapshot = {
        **snapshot,
        "test_cases": test_cases,
        "base_url": snapshot.get("base_url") or base_url,
    }
    runtime.approved_snapshot = expanded_snapshot
    return {
        "plan_valid": True,
        "application_id": loaded["application_id"],
        "approved_version_id": state.get("approved_version_id") or loaded["approved_version_id"],
        "approved_version_number": int(state.get("approved_version_number") or loaded["approved_version_number"]),
        "total_test_cases": len(test_cases),
    }


async def initialize_execution_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Initialize execution lifecycle timers, DB status, and emit execution_started."""
    runtime = _get_runtime(config)
    if _is_cancelled(state, runtime):
        return {"cancellation_requested": True, "lifecycle_status": "cancelled"}

    now_iso = utc_now().isoformat()
    deadline = time.time() + float(runtime.settings.AGENT_MAX_EXECUTION_SECONDS)
    runtime.persistence.update_execution_status(
        state["execution_id"],
        status="running",
        total_test_cases=state["total_test_cases"],
        started=True,
    )
    ev_session_id: str | None = None
    if runtime.evidence_service is not None:
        ev_session_id, resolved_pol = runtime.evidence_service.start_execution_session(
            execution_id=state["execution_id"],
            application_id=state["application_id"],
            owner_id=state["owner_id"],
            dataset_version_id=state.get("dataset_version_id"),
            policy_overrides=state.get("evidence_policy") or runtime.evidence_policy_overrides,
        )
        runtime.evidence_service.record_timeline_event(
            execution_id=state["execution_id"],
            event_type="execution_started",
            summary=f"Execution started ({state['total_test_cases']} test case(s)).",
            severity="info",
            metadata={"evidence_session_id": ev_session_id, "video_enabled": resolved_pol.video_enabled, "trace_enabled": resolved_pol.trace_enabled},
        )
    await runtime.event_emitter.emit(
        execution_id=state["execution_id"],
        event_type="execution_started",
        message="Test execution orchestration started.",
        payload={
            "test_plan_id": state["test_plan_id"],
            "approved_version_number": state["approved_version_number"],
            "total_test_cases": state["total_test_cases"],
        },
    )
    return {
        "lifecycle_status": "running",
        "started_at": now_iso,
        "deadline_epoch": deadline,
        "current_test_index": 0,
        "current_step_index": 0,
        "action_count": 0,
        "retry_count": 0,
        "total_retries": 0,
        "llm_calls_used": 0,
        "llm_tokens_used": 0,
        "healing_attempts_test": 0,
        "healing_attempts_execution": 0,
        "healing_llm_calls": 0,
        "step_locator_overrides": {},
        "case_healing_attempt_ids": [],
        "case_healed_step_count": 0,
        "evidence_session_id": ev_session_id,
    }


async def create_browser_session_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Create an isolated browser session via the injected browser adapter."""
    runtime = _get_runtime(config)
    session_opts: dict[str, Any] = {}
    if runtime.evidence_service is not None:
        active_ev = runtime.evidence_service.session_manager.get(state["execution_id"])
        if active_ev is not None:
            pol = active_ev.policy
            session_opts = {
                "record_video": pol.video_enabled,
                "video_size": {"width": pol.video_width, "height": pol.video_height},
                "enable_tracing": pol.trace_enabled,
                "trace_screenshots": pol.trace_screenshots,
                "trace_snapshots": pol.trace_snapshots,
                "trace_sources": pol.trace_sources,
                "trace_output_path": active_ev.trace_output_path,
                "capture_network_bodies": pol.capture_network_bodies,
                "capture_console_info": pol.capture_console_info,
            }
    try:
        sig = inspect.signature(runtime.browser_adapter.create_session)
        supports_kwargs = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        filtered_opts = (
            session_opts
            if supports_kwargs
            else {k: v for k, v in session_opts.items() if k in sig.parameters}
        )
        session_id = await runtime.browser_adapter.create_session(
            owner_id=state["owner_id"], **filtered_opts
        )
    except Exception as exc:
        failure = classify_action_failure(
            error_code="BROWSER_UNAVAILABLE",
            error_message=str(exc),
        )
        runtime.persistence.record_failure(
            execution_id=state["execution_id"],
            test_case_id=None,
            step_order=None,
            classification=failure,
        )
        return {
            "browser_session_id": None,
            "lifecycle_status": "failed",
            "failure_classification": failure.model_dump(),
            "error_info": {"code": "BROWSER_UNAVAILABLE", "message": str(exc)},
        }

    runtime.persistence.update_execution_status(
        state["execution_id"],
        status="running",
        browser_session_id=session_id,
    )
    if runtime.evidence_service is not None:
        runtime.evidence_service.bind_browser_session(state["execution_id"], session_id)
        runtime.evidence_service.record_timeline_event(
            execution_id=state["execution_id"],
            event_type="browser_session_created",
            summary="Isolated browser session initialized with evidence monitors.",
            severity="info",
            metadata={"browser_session_id": session_id},
        )
    await runtime.event_emitter.emit(
        execution_id=state["execution_id"],
        event_type="browser_session_created",
        message="Isolated browser session created.",
        payload={"browser_session_id": session_id},
    )
    return {"browser_session_id": session_id}


async def select_test_case_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Select next approved test case or route to completion on bounds/cancellation."""
    runtime = _get_runtime(config)
    if _is_cancelled(state, runtime):
        return {
            "cancellation_requested": True,
            "lifecycle_status": "cancelled",
            "next_route": "finalize_execution",
        }
    if _is_timed_out(state):
        return {
            "lifecycle_status": "failed",
            "error_info": {"code": "EXECUTION_TIMEOUT", "message": "Maximum execution duration exceeded."},
            "next_route": "finalize_execution",
        }

    cases = _get_test_cases(runtime)
    idx = int(state.get("current_test_index", 0))
    if idx >= len(cases):
        return {"next_route": "finalize_execution"}

    tc = cases[idx]
    tc_id = str(tc["id"])
    engine = _get_execution_engine(runtime)

    sid = state.get("browser_session_id")
    iso_opts: dict[str, Any] = {}
    if runtime.evidence_service is not None:
        active_ev = runtime.evidence_service.session_manager.get(state["execution_id"])
        if active_ev is not None:
            pol = active_ev.policy
            iso_opts = {
                "capture_network_bodies": pol.capture_network_bodies,
                "capture_console_info": pol.capture_console_info,
            }
    sid_updated, rotated = await engine.isolation.prepare_case_session(
        browser_adapter=runtime.browser_adapter,
        owner_id=state["owner_id"],
        test_index=idx,
        test_case=tc,
        current_session_id=sid,
        session_options=iso_opts,
    )
    if rotated and sid_updated:
        runtime.persistence.update_execution_status(
            state["execution_id"],
            status="running",
            browser_session_id=sid_updated,
        )
        if runtime.evidence_service is not None:
            runtime.evidence_service.bind_browser_session(state["execution_id"], sid_updated)

    if runtime.evidence_service is not None:
        runtime.evidence_service.record_timeline_event(
            execution_id=state["execution_id"],
            event_type="test_started",
            summary=f"Started test case '{tc['title']}'.",
            severity="info",
            test_case_id=tc_id,
            metadata={"order_index": idx, "isolated_session": rotated},
        )

    cursor = {"network_seq": 0, "console_seq": 0}
    if sid_updated and hasattr(runtime.browser_adapter, "get_telemetry_cursor"):
        try:
            cursor = await runtime.browser_adapter.get_telemetry_cursor(
                sid_updated, owner_id=state["owner_id"]
            )
        except Exception:
            pass

    ds_row = tc.get("dataset_row") or {}
    ds_row_idx = ds_row.get("row_index") if isinstance(ds_row, dict) else None
    runtime.persistence.ensure_case_execution(
        execution_id=state["execution_id"],
        test_case_id=tc_id,
        title=str(tc["title"]),
        order_index=idx,
        dataset_row_index=int(ds_row_idx) if ds_row_idx is not None else None,
        dataset_version_id=runtime.dataset_version_id,
    )
    await runtime.event_emitter.emit(
        execution_id=state["execution_id"],
        event_type="test_case_started",
        message=f"Starting test case '{tc['title']}'.",
        payload={
            "test_case_id": tc_id,
            "order_index": idx,
            "isolated_session": rotated,
            "dataset_row_index": ds_row_idx,
        },
    )

    precond = engine.preconditions.validate(
        test_case=tc,
        plan_valid=bool(state.get("plan_valid", True)),
        approved_version_id=state.get("approved_version_id"),
        base_url=runtime.approved_snapshot.get("base_url"),
        browser_session_id=sid_updated,
        current_observation=state.get("current_page_observation"),
        credential_vault=runtime.credential_vault,
    )
    precond_dicts = [c.model_dump(mode="json") for c in precond.checks]

    # Validate Module 7 runtime step data references before starting steps
    ds_values = dict(ds_row.get("values") or {}) if isinstance(ds_row, dict) else {}
    ref_validator = RuntimeDataResolver(
        dataset_values=ds_values,
        credential_vault=runtime.credential_vault,
        captured_outputs=runtime.captured_outputs,
    )
    ref_errors = ref_validator.validate_step_references(list(tc.get("steps") or []))
    if ref_errors and precond.all_satisfied:
        from app.execution.schemas import PreconditionCheckResult, TestPreconditionSummary

        precond_dicts.append(
            PreconditionCheckResult(
                precondition_id="sys_runtime_data_refs",
                precondition_type="test_data",
                description="All step data references must resolve.",
                status="blocked",
                message=ref_errors[0],
            ).model_dump(mode="json")
        )
        precond = TestPreconditionSummary(
            all_satisfied=False,
            gate_outcome="blocked",
            checks=[],
            summary_message=ref_errors[0],
        )

    started_epoch = time.perf_counter()

    if not precond.all_satisfied:
        err_code = "PRECONDITION_FAILED" if precond.gate_outcome == "blocked" else "PRECONDITION_INCONCLUSIVE"
        if precond.gate_outcome == "blocked":
            failure = classify_action_failure(
                error_code="PRECONDITION_FAILED",
                error_message=precond.summary_message,
            )
            failure_dict = failure.model_dump()
            runtime.persistence.record_failure(
                execution_id=state["execution_id"],
                test_case_id=tc_id,
                step_order=None,
                classification=failure,
            )
        else:
            failure_dict = None
        return {
            "browser_session_id": sid_updated,
            "current_test_case_id": tc_id,
            "current_step_index": 0,
            "retry_count": 0,
            "current_test_outcome": precond.gate_outcome,
            "current_case_assertions": list(tc.get("assertions") or []),
            "failure_classification": failure_dict,
            "error_info": {"code": err_code, "message": precond.summary_message},
            "case_net_seq_start": cursor.get("network_seq", 0),
            "case_console_seq_start": cursor.get("console_seq", 0),
            "case_started_epoch": started_epoch,
            "case_precondition_results": precond_dicts,
            "case_step_telemetry": [],
            "case_evidence_refs": None,
            "case_cleanup_results": [],
            "case_contradictory_evidence": [],
            "case_soft_failure_count": 0,
            "case_duration_ms": None,
            "active_dataset_row_index": int(ds_row_idx) if ds_row_idx is not None else None,
            "generated_unique_ids": [],
            "healing_attempts_test": 0,
            "step_locator_overrides": {},
            "case_healing_attempt_ids": [],
            "case_healed_step_count": 0,
            "next_route": "store_result",
        }

    return {
        "browser_session_id": sid_updated,
        "current_test_case_id": tc_id,
        "current_step_index": 0,
        "retry_count": 0,
        "current_test_outcome": "running",
        "current_case_assertions": list(tc.get("assertions") or []),
        "failure_classification": None,
        "case_net_seq_start": cursor.get("network_seq", 0),
        "case_console_seq_start": cursor.get("console_seq", 0),
        "case_started_epoch": started_epoch,
        "case_precondition_results": precond_dicts,
        "case_step_telemetry": [],
        "case_evidence_refs": None,
        "case_cleanup_results": [],
        "case_contradictory_evidence": [],
        "case_soft_failure_count": 0,
        "case_duration_ms": None,
        "active_dataset_row_index": int(ds_row_idx) if ds_row_idx is not None else None,
        "generated_unique_ids": [],
        "healing_attempts_test": 0,
        "step_locator_overrides": {},
        "case_healing_attempt_ids": [],
        "case_healed_step_count": 0,
        "next_route": "observe_page",
    }


async def observe_page_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Observe the active page cleanly using Module 2 observation or mock adapter."""
    runtime = _get_runtime(config)
    if _is_cancelled(state, runtime):
        return {
            "cancellation_requested": True,
            "current_test_outcome": "cancelled",
            "next_route": "store_result",
        }

    sid = state.get("browser_session_id")
    if not sid:
        failure = classify_action_failure(
            error_code="BROWSER_UNAVAILABLE",
            error_message="Browser session missing before page observation.",
        )
        return {
            "failure_classification": failure.model_dump(),
            "next_route": "classify_failure",
        }

    try:
        obs = await runtime.browser_adapter.observe(sid, owner_id=state["owner_id"])
    except Exception as exc:
        failure = classify_action_failure(
            error_code="BROWSER_UNAVAILABLE",
            error_message=f"Page observation failed: {exc}",
        )
        return {
            "failure_classification": failure.model_dump(),
            "latest_action_result": {
                "action": "observe",
                "status": "error",
                "error_code": "BROWSER_UNAVAILABLE",
                "error_message": str(exc),
            },
            "next_route": "classify_failure",
        }

    runtime.latest_full_observation = obs
    compact_obs = {k: v for k, v in obs.items() if k != "elements"}
    return {"current_page_observation": compact_obs, "next_route": "select_action"}


async def select_action_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Deterministically retrieve the next step from the approved plan without LLM calls."""
    runtime = _get_runtime(config)
    if _is_cancelled(state, runtime):
        return {
            "cancellation_requested": True,
            "current_test_outcome": "cancelled",
            "next_route": "store_result",
        }
    if _is_timed_out(state):
        return {
            "current_test_outcome": "automation_error",
            "error_info": {"code": "EXECUTION_TIMEOUT", "message": "Maximum execution duration exceeded."},
            "next_route": "store_result",
        }

    action_count = int(state.get("action_count", 0))
    if action_count >= runtime.settings.AGENT_MAX_STEPS:
        return {
            "current_test_outcome": "blocked",
            "error_info": {
                "code": "MAX_ACTION_STEPS_REACHED",
                "message": f"Execution stopped after reaching AGENT_MAX_STEPS={runtime.settings.AGENT_MAX_STEPS}.",
            },
            "next_route": "store_result",
        }

    cases = _get_test_cases(runtime)
    tc = cases[int(state["current_test_index"])]
    steps = list(tc.get("steps") or [])
    step_idx = int(state.get("current_step_index", 0))

    if step_idx >= len(steps):
        return {"next_route": "assertion"}

    step = steps[step_idx]
    # Store sanitised action metadata in state (never raw credentials)
    sanitised_step = {
        "step_order": int(step["step_order"]),
        "action": str(step["action"]),
        "description": str(step.get("description", "")),
        "locator": step.get("locator"),
        "target_element_id": step.get("target_element_id"),
        "target_page_id": step.get("target_page_id"),
        "input_value": None if step.get("test_data_ref") else step.get("input_value"),
        "test_data_ref": step.get("test_data_ref"),
        "key": step.get("key"),
        "attribute": step.get("attribute"),
        "url": sanitise_url(step["url"]) if step.get("url") else None,
        "scroll_x": step.get("scroll_x") or 0,
        "scroll_y": step.get("scroll_y") or 500,
        "wait_state": step.get("wait_state") or "visible",
        "timeout_ms": step.get("timeout_ms"),
        "element_id": step.get("element_id"),
        "element_key": step.get("element_key"),
        "action_intent": step.get("action_intent"),
        "require_approval_on_heal": step.get("require_approval_on_heal"),
        "alternative_locators": step.get("alternative_locators"),
        "element_fingerprint": step.get("element_fingerprint"),
    }
    return {
        "current_step_order": sanitised_step["step_order"],
        "current_action": sanitised_step,
        "approval_status": "not_required",
        "pending_approval_id": None,
        "next_route": "validate_action",
    }


async def validate_action_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Validate step parameters/security and pause via LangGraph interrupt() for HITL approvals."""
    runtime = _get_runtime(config)
    step = state.get("current_action") or {}
    action = str(step.get("action", ""))
    cases = _get_test_cases(runtime)
    tc = cases[int(state["current_test_index"])]
    tc_id = str(tc["id"])

    if action not in _SUPPORTED_ACTIONS:
        failure = classify_action_failure(
            error_code="UNSUPPORTED_ACTION",
            error_message=f"Unsupported action '{action}'.",
            action=action,
        )
        return {
            "failure_classification": failure.model_dump(),
            "next_route": "classify_failure",
        }

    if action == "navigate" and step.get("url"):
        try:
            validate_target_url_policy(str(step["url"]), runtime.settings)
        except TargetNotAuthorisedError as exc:
            failure = classify_action_failure(
                error_code="TARGET_NOT_AUTHORISED",
                error_message=exc.message,
                action=action,
            )
            return {
                "failure_classification": failure.model_dump(),
                "next_route": "classify_failure",
            }

    # Check if this action requires execution-time human approval
    risk_level = str(tc.get("risk_level", "low"))
    needs_hitl = bool(
        state.get("require_step_approval_for_high_risk", True)
        and risk_level in {"high", "restricted"}
        and action == "click"
    )
    if not needs_hitl:
        return {"approval_status": "not_required", "next_route": "execute_action"}

    # Idempotency: check/create approval request bound to execution + step + approved plan version
    approval_info = runtime.persistence.get_or_create_approval_request(
        execution_id=state["execution_id"],
        test_case_id=tc_id,
        step_order=int(step["step_order"]),
        approved_version_id=state["approved_version_id"],
        owner_id=state["owner_id"],
        action=action,
        parameters={
            "description": step.get("description"),
            "locator": step.get("locator"),
            "url": step.get("url"),
        },
        risk_level=risk_level,
        risk_reasons=list(tc.get("risk_reasons") or []),
        ttl_seconds=runtime.settings.AGENT_APPROVAL_TIMEOUT_SECONDS,
    )

    approval_id = str(approval_info["id"])
    db_status = str(approval_info["status"])

    if db_status == "pending":
        runtime.persistence.update_execution_status(
            state["execution_id"],
            status="awaiting_approval",
        )
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="approval_requested",
            message=f"Approval required for '{action}' in '{tc['title']}' (risk: {risk_level}).",
            payload={
                "approval_id": approval_id,
                "test_case_id": tc_id,
                "step_order": int(step["step_order"]),
                "action": action,
                "risk_level": risk_level,
            },
        )
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="execution_paused",
            message="Execution paused awaiting human approval.",
            payload={"approval_id": approval_id},
        )

        # LangGraph HITL interrupt — suspends graph execution and persists checkpoint
        resume_payload = interrupt(
            {
                "approval_id": approval_id,
                "execution_id": state["execution_id"],
                "test_case_id": tc_id,
                "step_order": int(step["step_order"]),
                "approved_version_id": state["approved_version_id"],
                "action": action,
                "risk_level": risk_level,
                "description": step.get("description"),
            }
        )

        # Executed after Command(resume=...)
        decision = (
            str(resume_payload.get("decision", "rejected"))
            if isinstance(resume_payload, dict)
            else str(resume_payload)
        )
        runtime.persistence.update_execution_status(state["execution_id"], status="running")
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="execution_resumed",
            message=f"Execution resumed with approval decision '{decision}'.",
            payload={"approval_id": approval_id, "decision": decision},
        )
        db_status = decision

    if db_status == "approved":
        return {
            "lifecycle_status": "running",
            "approval_status": "approved",
            "pending_approval_id": approval_id,
            "next_route": "execute_action",
        }

    err_code = "APPROVAL_EXPIRED" if db_status == "expired" else "APPROVAL_REJECTED"
    failure = classify_action_failure(
        error_code=err_code,
        error_message=f"Action '{action}' was not approved (status='{db_status}').",
        action=action,
    )
    runtime.persistence.record_failure(
        execution_id=state["execution_id"],
        test_case_id=tc_id,
        step_order=int(step["step_order"]),
        classification=failure,
    )
    return {
        "lifecycle_status": "running",
        "approval_status": db_status,
        "pending_approval_id": approval_id,
        "current_test_outcome": "blocked",
        "failure_classification": failure.model_dump(),
        "next_route": "store_result",
    }


async def execute_action_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Execute the validated browser action idempotently via Module 2 adapter."""
    runtime = _get_runtime(config)
    if _is_cancelled(state, runtime):
        return {
            "cancellation_requested": True,
            "current_test_outcome": "cancelled",
            "next_route": "store_result",
        }
    if _is_timed_out(state):
        return {
            "current_test_outcome": "automation_error",
            "error_info": {"code": "EXECUTION_TIMEOUT", "message": "Maximum execution duration exceeded."},
            "next_route": "store_result",
        }

    step = state["current_action"]
    assert step is not None
    tc_id = str(state["current_test_case_id"])
    step_order = int(step["step_order"])
    step_key = f"{tc_id}:{step_order}"
    overrides = state.get("step_locator_overrides") or {}
    effective_step = {**step, "locator": overrides[step_key]} if step_key in overrides else step
    idempotency_key = f"{tc_id}:{step_order}"

    # Prevent duplicate side effects on checkpoint resume / LangGraph node replay
    if idempotency_key in (state.get("executed_side_effect_keys") or []):
        prev = runtime.persistence.step_already_executed(state["execution_id"], idempotency_key)
        if prev is not None and prev.get("status") == "success":
            return {"latest_action_result": prev}

    prev_db = runtime.persistence.step_already_executed(state["execution_id"], idempotency_key)
    if prev_db is not None and prev_db.get("status") == "success":
        return {
            "latest_action_result": prev_db,
            "executed_side_effect_keys": [idempotency_key],
        }

    sid = state.get("browser_session_id")
    if not sid:
        return {
            "latest_action_result": {
                "action": step["action"],
                "status": "error",
                "error_code": "BROWSER_UNAVAILABLE",
                "error_message": "Browser session missing during step execution.",
            }
        }

    await runtime.event_emitter.emit(
        execution_id=state["execution_id"],
        event_type="step_started",
        message=f"Executing step {step_order}: {step['action']}.",
        payload={"test_case_id": tc_id, "step_order": step_order, "action": step["action"]},
    )

    step_start_cursor = {"network_seq": 0, "console_seq": 0}
    if runtime.evidence_service is not None and hasattr(runtime.browser_adapter, "get_telemetry_cursor"):
        try:
            step_start_cursor = await runtime.browser_adapter.get_telemetry_cursor(
                sid, owner_id=state["owner_id"]
            )
        except Exception:
            pass
        runtime.evidence_service.record_timeline_event(
            execution_id=state["execution_id"],
            event_type="step_started",
            summary=f"Executing step {step_order}: {step['action']}.",
            severity="info",
            test_case_id=tc_id,
            step_order=step_order,
        )
        await runtime.evidence_service.capture_screenshot_artifact(
            browser_adapter=runtime.browser_adapter,
            browser_session_id=sid,
            execution_id=state["execution_id"],
            owner_id=state["owner_id"],
            trigger_reason="before_action",
            screenshot_type="viewport",
            test_case_id=tc_id,
            step_order=step_order,
        )

    engine = _get_execution_engine(runtime)
    cases = _get_test_cases(runtime)
    idx = int(state.get("current_test_index", 0))
    tc = cases[idx] if idx < len(cases) else {}
    ds_row = tc.get("dataset_row") or {}
    ds_values = dict(ds_row.get("values") or {}) if isinstance(ds_row, dict) else {}
    unique_mgr = UniqueDataManager(
        prefix=runtime.settings.TEST_DATA_UNIQUE_PREFIX,
        execution_id=state["execution_id"],
        dataset_id=runtime.dataset_id or "ds",
    )
    runtime_resolver = RuntimeDataResolver(
        dataset_values=ds_values,
        credential_vault=runtime.credential_vault,
        captured_outputs=runtime.captured_outputs,
        unique_manager=unique_mgr,
    )
    result, detail = await engine.step_executor.execute_step(
        browser_adapter=runtime.browser_adapter,
        session_id=sid,
        owner_id=state["owner_id"],
        execution_id=state["execution_id"],
        test_case_id=tc_id,
        step=effective_step,
        credential_vault=runtime.credential_vault,
        runtime_resolver=runtime_resolver,
    )

    if runtime.evidence_service is not None:
        step_end_cursor = step_start_cursor
        if hasattr(runtime.browser_adapter, "get_telemetry_cursor"):
            try:
                step_end_cursor = await runtime.browser_adapter.get_telemetry_cursor(
                    sid, owner_id=state["owner_id"]
                )
            except Exception:
                pass
        runtime.evidence_service.record_step_boundary(
            execution_id=state["execution_id"],
            test_case_id=tc_id,
            step_order=step_order,
            action=str(step["action"]),
            net_seq_start=int(step_start_cursor.get("network_seq", 0)),
            net_seq_end=int(step_end_cursor.get("network_seq", 0)),
            console_seq_start=int(step_start_cursor.get("console_seq", 0)),
            console_seq_end=int(step_end_cursor.get("console_seq", 0)),
        )
        runtime.evidence_service.record_timeline_event(
            execution_id=state["execution_id"],
            event_type="browser_action",
            summary=f"Step {step_order} ({step['action']}) -> {result.get('status')}.",
            severity="info" if result.get("status") == "success" else "warning",
            test_case_id=tc_id,
            step_order=step_order,
            metadata={"error_code": result.get("error_code"), "duration_ms": result.get("duration_ms")},
        )
        if result.get("status") == "success":
            await runtime.evidence_service.capture_screenshot_artifact(
                browser_adapter=runtime.browser_adapter,
                browser_session_id=sid,
                execution_id=state["execution_id"],
                owner_id=state["owner_id"],
                trigger_reason="after_action",
                screenshot_type="viewport",
                test_case_id=tc_id,
                step_order=step_order,
            )
        else:
            shot_type = (
                "full_page" if runtime.settings.EVIDENCE_SCREENSHOT_FULL_PAGE_ON_FAILURE else "viewport"
            )
            await runtime.evidence_service.capture_screenshot_artifact(
                browser_adapter=runtime.browser_adapter,
                browser_session_id=sid,
                execution_id=state["execution_id"],
                owner_id=state["owner_id"],
                trigger_reason="action_failure",
                screenshot_type=shot_type,
                test_case_id=tc_id,
                step_order=step_order,
            )
            await runtime.evidence_service.capture_dom_failure_snapshot(
                browser_adapter=runtime.browser_adapter,
                browser_session_id=sid,
                execution_id=state["execution_id"],
                owner_id=state["owner_id"],
                test_case_id=tc_id,
                step_order=step_order,
                trigger_reason="action_failure_dom",
            )
    existing_uniques = list(state.get("generated_unique_ids") or [])
    for uv in unique_mgr.tracked_values():
        if uv not in existing_uniques:
            existing_uniques.append(uv)

    telemetry_list = list(state.get("case_step_telemetry") or [])
    for ev_ref in detail.evidence_refs:
        if ev_ref.get("kind") == "telemetry_window":
            telemetry_list.append({"step_order": step_order, **ev_ref})

    new_action_count = int(state.get("action_count", 0)) + 1
    runtime.persistence.update_execution_status(
        state["execution_id"],
        status="running",
        action_count=new_action_count,
    )

    recorded_keys: list[str] = []
    if result.get("status") == "success":
        runtime.persistence.record_step_execution(
            execution_id=state["execution_id"],
            test_case_id=tc_id,
            idempotency_key=idempotency_key,
            step_order=step_order,
            action=str(step["action"]),
            result=result,
            started_at=detail.started_at,
            completed_at=detail.completed_at,
            sanitised_parameters=detail.sanitised_parameters,
            evidence_refs=detail.evidence_refs,
        )
        recorded_keys.append(idempotency_key)
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="step_completed",
            message=f"Step {step_order} ({step['action']}) succeeded.",
            payload={"test_case_id": tc_id, "step_order": step_order, "duration_ms": result.get("duration_ms")},
        )
    else:
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="action_failed",
            message=f"Step {step_order} ({step['action']}) failed: {result.get('error_code')}.",
            payload={
                "test_case_id": tc_id,
                "step_order": step_order,
                "error_code": result.get("error_code"),
            },
        )

    return {
        "action_count": new_action_count,
        "latest_action_result": result,
        "executed_side_effect_keys": recorded_keys,
        "case_step_telemetry": telemetry_list,
        "generated_unique_ids": existing_uniques,
    }


async def evaluate_action_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Deterministically evaluate action result without LLM involvement."""
    if _is_timed_out(state):
        return {
            "lifecycle_status": "failed",
            "error_info": {
                "code": "EXECUTION_TIMEOUT",
                "message": "Maximum execution duration exceeded.",
            },
            "failure_classification": {
                "category": "action_timeout",
                "is_application_defect": False,
                "recoverable": False,
                "message": "Maximum execution duration exceeded.",
                "details": {"error_code": "EXECUTION_TIMEOUT"},
            },
            "next_route": "classify_failure",
        }
    result = state.get("latest_action_result") or {}
    if result.get("status") == "success":
        return {"next_route": "advance_step"}
    return {"next_route": "classify_failure"}


async def classify_failure_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Classify failure deterministically and decide whether bounded recovery is permitted."""
    runtime = _get_runtime(config)
    existing = state.get("failure_classification")
    if existing is not None:
        classification = classify_action_failure(
            error_code=str((existing.get("details") or {}).get("error_code") or "BROWSER_ACTION_FAILED"),
            error_message=existing.get("message"),
            action=(existing.get("details") or {}).get("action"),
        )
        # Preserve exact pre-classified category if provided
        from app.schemas.execution import FailureClassificationSchema

        classification = FailureClassificationSchema.model_validate(existing)
    else:
        res = state.get("latest_action_result") or {}
        step = state.get("current_action") or {}
        classification = classify_action_failure(
            error_code=res.get("error_code"),
            error_message=res.get("error_message"),
            action=step.get("action"),
        )

    tc_id = state.get("current_test_case_id")
    step_order = state.get("current_step_order")
    runtime.persistence.record_failure(
        execution_id=state["execution_id"],
        test_case_id=tc_id,
        step_order=step_order,
        classification=classification,
    )

    retry_count = int(state.get("retry_count", 0))
    healing_active = (
        hasattr(runtime.recovery_strategy, "attempt_healing")
        and (
            runtime.healing_enabled_override
            if runtime.healing_enabled_override is not None
            else runtime.settings.HEALING_ENABLED
        )
    )
    can_ambiguous_heal = bool(healing_active and classification.category == "ambiguous_locator")
    can_recover = bool(
        (classification.recoverable or can_ambiguous_heal)
        and retry_count < runtime.settings.AGENT_MAX_RETRIES
        and int(state.get("action_count", 0)) < runtime.settings.AGENT_MAX_STEPS
    )

    if can_recover:
        return {
            "failure_classification": classification.model_dump(),
            "next_route": "recovery",
        }

    # Record terminal failed step when retries exhausted or non-recoverable
    if tc_id and step_order and state.get("latest_action_result"):
        res = state["latest_action_result"] or {}
        runtime.persistence.record_step_execution(
            execution_id=state["execution_id"],
            test_case_id=tc_id,
            idempotency_key=f"{tc_id}:{step_order}:failed:{retry_count}",
            step_order=step_order,
            action=str((state.get("current_action") or {}).get("action", "unknown")),
            result=res,
        )

    outcome = (
        "blocked"
        if classification.category in {"security_policy_violation", "authentication_required", "precondition_failure"}
        else "automation_error"
    )
    return {
        "failure_classification": classification.model_dump(),
        "current_test_outcome": outcome,
        "next_route": "store_result",
    }


async def recovery_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Attempt bounded self-healing or transient deterministic recovery without blind mutation retries."""
    runtime = _get_runtime(config)
    failure = state.get("failure_classification") or {}
    step = state.get("current_action") or {}
    tc_id = str(state.get("current_test_case_id") or "")
    step_order = int(step.get("step_order") or 0)
    retry_count = int(state.get("retry_count", 0)) + 1
    total_retries = int(state.get("total_retries", 0)) + 1
    failure_cat = str(failure.get("category", "unexpected_browser_state"))

    if hasattr(runtime.recovery_strategy, "attempt_healing"):
        idem_key = f"{tc_id}:{step_order}:heal:{retry_count}"
        existing_attempt = runtime.persistence.get_healing_attempt_by_idempotency(
            state["execution_id"], idem_key
        )
        if existing_attempt is not None and existing_attempt.get("requires_approval"):
            # Idempotent replay path after LangGraph HITL interrupt resume
            approval_decision = existing_attempt.get("approval_status", "pending")
            if approval_decision == "pending":
                resume_payload = interrupt(
                    {
                        "approval_type": "healing",
                        "healing_attempt_id": existing_attempt["id"],
                        "execution_id": state["execution_id"],
                        "test_case_id": tc_id,
                        "step_order": step_order,
                        "action": step.get("action"),
                        "proposed_locator": existing_attempt.get("proposed_locator"),
                        "confidence_score": existing_attempt.get("confidence_score"),
                    }
                )
                if isinstance(resume_payload, dict) and resume_payload.get("decision") in {"approved", "rejected"}:
                    approval_decision = str(resume_payload["decision"])

            if approval_decision == "approved" and existing_attempt.get("proposed_locator"):
                override_loc = dict(existing_attempt["proposed_locator"])
                runtime.persistence.record_approved_healing_override(
                    attempt_id=existing_attempt["id"],
                    execution_id=state["execution_id"],
                    approved_version_id=state["approved_version_id"],
                    test_case_id=tc_id,
                    step_order=step_order,
                    original_locator=dict(step.get("locator") or {}),
                    override_locator=override_loc,
                )
                await runtime.event_emitter.emit(
                    execution_id=state["execution_id"],
                    event_type="execution_resumed",
                    message=f"Approved healed locator for step {step_order} in '{tc_id}'.",
                    payload={"healing_attempt_id": existing_attempt["id"]},
                )
                overrides = dict(state.get("step_locator_overrides") or {})
                overrides[f"{tc_id}:{step_order}"] = override_loc
                heal_ids = list(state.get("case_healing_attempt_ids") or [])
                if existing_attempt["id"] not in heal_ids:
                    heal_ids.append(existing_attempt["id"])
                return {
                    "retry_count": retry_count,
                    "total_retries": total_retries,
                    "recovery_strategy_used": existing_attempt.get("strategy_name"),
                    "step_locator_overrides": overrides,
                    "case_healing_attempt_ids": heal_ids,
                    "case_healed_step_count": int(state.get("case_healed_step_count", 0)) + 1,
                    "failure_classification": None,
                    "next_route": "execute_action",
                }

            return {
                "retry_count": retry_count,
                "total_retries": total_retries,
                "recovery_strategy_used": existing_attempt.get("strategy_name"),
                "current_test_outcome": "blocked",
                "next_route": "store_result",
            }

        cases = _get_test_cases(runtime)
        idx = int(state.get("current_test_index", 0))
        tc = cases[idx] if idx < len(cases) else {}
        test_heal_count = int(state.get("healing_attempts_test", 0))
        exec_heal_count = int(state.get("healing_attempts_execution", 0))
        heal_llm_calls = int(state.get("healing_llm_calls", 0))
        curr_page_url = (state.get("current_page_observation") or {}).get("url")
        _ = curr_page_url

        if runtime.evidence_service is not None and state.get("browser_session_id"):
            await runtime.evidence_service.capture_screenshot_artifact(
                browser_adapter=runtime.browser_adapter,
                browser_session_id=state.get("browser_session_id"),
                execution_id=state["execution_id"],
                owner_id=state["owner_id"],
                trigger_reason="healing_before",
                screenshot_type="viewport",
                test_case_id=tc_id,
                step_order=step_order,
            )

        decision = await runtime.recovery_strategy.attempt_healing(
            browser_adapter=runtime.browser_adapter,
            owner_id=state["owner_id"],
            browser_session_id=state.get("browser_session_id"),
            failure_category=failure_cat,
            step=step,
            execution_id=state["execution_id"],
            application_id=state["application_id"],
            test_plan_id=state["test_plan_id"],
            approved_version_id=state["approved_version_id"],
            test_case_id=tc_id,
            test_case_risk_level=str(tc.get("risk_level", "low")),
            latest_action_result=state.get("latest_action_result"),
            prior_observation=runtime.latest_full_observation,
            discovered_elements=runtime.discovered_elements,
            discovery_run_id=runtime.discovery_run_id,
            recent_network_events=runtime.recent_network_events,
            action_healing_attempts=retry_count - 1,
            test_healing_attempts=test_heal_count,
            execution_healing_attempts=exec_heal_count,
            execution_llm_calls=heal_llm_calls,
            healing_enabled_override=runtime.healing_enabled_override,
            healing_llm_override=runtime.healing_llm_override,
            attempt_number=retry_count,
        )
        new_llm_calls = int(state.get("llm_calls_used", 0)) + int(decision.llm_calls_used)
        new_llm_tokens = int(state.get("llm_tokens_used", 0)) + int(decision.llm_tokens_used)
        new_heal_llm = heal_llm_calls + int(decision.llm_calls_used)
        new_test_heal = test_heal_count + (1 if decision.healing_attempt_id else 0)
        new_exec_heal = exec_heal_count + (1 if decision.healing_attempt_id else 0)
        if runtime.evidence_service is not None:
            runtime.evidence_service.record_timeline_event(
                execution_id=state["execution_id"],
                event_type="recovery_attempted",
                summary=f"Recovery strategy '{decision.strategy_name}' (recovered={decision.recovered}).",
                severity="info" if decision.recovered else "warning",
                test_case_id=tc_id,
                step_order=step_order,
                healing_attempt_id=decision.healing_attempt_id,
                metadata={"level": decision.healing_level, "confidence": decision.confidence_score},
            )
    else:
        decision = await runtime.recovery_strategy.attempt_recovery(
            browser_adapter=runtime.browser_adapter,
            owner_id=state["owner_id"],
            browser_session_id=state.get("browser_session_id"),
            failure_category=failure_cat,
            step=step,
        )
        new_llm_calls = int(state.get("llm_calls_used", 0))
        new_llm_tokens = int(state.get("llm_tokens_used", 0))
        new_heal_llm = int(state.get("healing_llm_calls", 0))
        new_test_heal = int(state.get("healing_attempts_test", 0))
        new_exec_heal = int(state.get("healing_attempts_execution", 0))

    runtime.persistence.record_recovery_attempt(
        execution_id=state["execution_id"],
        test_case_id=tc_id or None,
        step_order=step_order,
        strategy_name=decision.strategy_name,
        attempt_number=retry_count,
        succeeded=decision.recovered,
        message=decision.message,
    )
    runtime.persistence.update_execution_status(
        state["execution_id"],
        status="running",
        browser_session_id=decision.new_browser_session_id or state.get("browser_session_id"),
        retry_count=total_retries,
        llm_calls_used=new_llm_calls,
        llm_tokens_used=new_llm_tokens,
    )
    runtime.persistence.update_execution_healing_counters(state["execution_id"])
    await runtime.event_emitter.emit(
        execution_id=state["execution_id"],
        event_type="recovery_attempted",
        message=f"Recovery '{decision.strategy_name}' attempted (recovered={decision.recovered}).",
        payload={
            "strategy": decision.strategy_name,
            "attempt": retry_count,
            "recovered": decision.recovered,
            "should_retry_step": decision.should_retry_step,
            "healing_attempt_id": decision.healing_attempt_id,
            "healing_level": decision.healing_level,
        },
    )

    updates: dict[str, Any] = {
        "retry_count": retry_count,
        "total_retries": total_retries,
        "recovery_strategy_used": decision.strategy_name,
        "llm_calls_used": new_llm_calls,
        "llm_tokens_used": new_llm_tokens,
        "healing_llm_calls": new_heal_llm,
        "healing_attempts_test": new_test_heal,
        "healing_attempts_execution": new_exec_heal,
    }
    if decision.new_browser_session_id:
        updates["browser_session_id"] = decision.new_browser_session_id

    if decision.requires_approval and decision.healing_attempt_id and decision.override_locator:
        runtime.persistence.update_execution_status(
            state["execution_id"],
            status="awaiting_approval",
        )
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="approval_requested",
            message=f"Human review required to apply healed locator for step {step_order}.",
            payload={
                "approval_type": "healing",
                "healing_attempt_id": decision.healing_attempt_id,
                "test_case_id": tc_id,
                "step_order": step_order,
                "proposed_locator": decision.override_locator,
                "confidence_score": decision.confidence_score,
            },
        )
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="execution_paused",
            message="Execution paused awaiting healing locator approval.",
            payload={"healing_attempt_id": decision.healing_attempt_id},
        )
        resume_payload = interrupt(
            {
                "approval_type": "healing",
                "healing_attempt_id": decision.healing_attempt_id,
                "execution_id": state["execution_id"],
                "test_case_id": tc_id,
                "step_order": step_order,
                "action": step.get("action"),
                "proposed_locator": decision.override_locator,
                "confidence_score": decision.confidence_score,
            }
        )
        decision_str = (
            str(resume_payload.get("decision"))
            if isinstance(resume_payload, dict)
            else "rejected"
        )
        if decision_str == "approved":
            runtime.persistence.record_approved_healing_override(
                attempt_id=decision.healing_attempt_id,
                execution_id=state["execution_id"],
                approved_version_id=state["approved_version_id"],
                test_case_id=tc_id,
                step_order=step_order,
                original_locator=dict(step.get("locator") or {}),
                override_locator=decision.override_locator,
            )
            overrides = dict(state.get("step_locator_overrides") or {})
            overrides[f"{tc_id}:{step_order}"] = decision.override_locator
            heal_ids = list(state.get("case_healing_attempt_ids") or [])
            heal_ids.append(decision.healing_attempt_id)
            updates["step_locator_overrides"] = overrides
            updates["case_healing_attempt_ids"] = heal_ids
            updates["case_healed_step_count"] = int(state.get("case_healed_step_count", 0)) + 1
            updates["failure_classification"] = None
            updates["next_route"] = "execute_action"
            return updates

        updates["current_test_outcome"] = "blocked"
        updates["next_route"] = "store_result"
        return updates

    if decision.should_retry_step:
        if decision.override_locator:
            overrides = dict(state.get("step_locator_overrides") or {})
            overrides[f"{tc_id}:{step_order}"] = decision.override_locator
            updates["step_locator_overrides"] = overrides
        if decision.healing_attempt_id:
            heal_ids = list(state.get("case_healing_attempt_ids") or [])
            if decision.healing_attempt_id not in heal_ids:
                heal_ids.append(decision.healing_attempt_id)
            updates["case_healing_attempt_ids"] = heal_ids
            updates["case_healed_step_count"] = int(state.get("case_healed_step_count", 0)) + 1
        updates["failure_classification"] = None
        updates["next_route"] = "execute_action"
    else:
        if decision.outcome_status == "inconclusive":
            updates["current_test_outcome"] = "inconclusive"
        elif decision.outcome_status == "blocked":
            updates["current_test_outcome"] = "blocked"
        else:
            updates["current_test_outcome"] = "automation_error"
        updates["next_route"] = "store_result"
    return updates


async def advance_step_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Advance to next step in the current test case or proceed to assertion evaluation."""
    runtime = _get_runtime(config)
    cases = _get_test_cases(runtime)
    tc = cases[int(state["current_test_index"])]
    next_step = int(state.get("current_step_index", 0)) + 1

    if next_step >= len(tc.get("steps") or []):
        return {
            "current_step_index": next_step,
            "retry_count": 0,
            "next_route": "assertion",
        }

    last_action = str((state.get("current_action") or {}).get("action", ""))
    next_route = "observe_page" if last_action in {"navigate", "reload", "go_back", "click"} else "select_action"
    return {
        "current_step_index": next_step,
        "retry_count": 0,
        "next_route": next_route,
    }


async def assertion_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Evaluate assertions via Module 6 AssertionEngine, capture evidence, and run approved cleanup."""
    runtime = _get_runtime(config)
    engine = _get_execution_engine(runtime)
    assertions = list(state.get("current_case_assertions") or [])
    tc_id = str(state.get("current_test_case_id") or "")
    sid = state.get("browser_session_id")
    net_since = int(state.get("case_net_seq_start", 0))
    console_since = int(state.get("case_console_seq_start", 0))

    if hasattr(runtime.assertion_evaluator, "evaluate_detailed"):
        details = await runtime.assertion_evaluator.evaluate_detailed(
            browser_adapter=runtime.browser_adapter,
            session_id=sid,
            owner_id=state["owner_id"],
            assertions=assertions,
            net_since_seq=net_since,
            console_since_seq=console_since,
            step_telemetry=list(state.get("case_step_telemetry") or []),
        )
    else:
        raw_results = await runtime.assertion_evaluator.evaluate_assertions(
            browser_adapter=runtime.browser_adapter,
            session_id=sid,
            owner_id=state["owner_id"],
            assertions=assertions,
        )
        details = [
            AssertionEvaluationDetail(
                assertion_id=r.assertion_id,
                assertion_type=r.assertion_type,
                status=r.status,
                critical=getattr(r, "critical", True),
                expected_value=r.expected_value,
                actual_value=r.actual_value,
                duration_ms=getattr(r, "duration_ms", 0.0),
                timeout_ms=getattr(r, "timeout_ms", None),
                failure_reason=getattr(r, "failure_reason", None),
                message=r.message,
                requirement_id=getattr(r, "requirement_id", None),
                validation_layer=getattr(r, "validation_layer", "ui"),
                evidence_refs=list(getattr(r, "evidence_refs", [])),
            )
            for r in raw_results
        ]

    classified = engine.classifier.classify_case(assertions=details)
    serialised = [d.model_dump(mode="json") for d in details]

    if tc_id:
        runtime.persistence.record_assertion_executions(
            execution_id=state["execution_id"],
            test_case_id=tc_id,
            assertions=serialised,
        )

    failure_update = None
    if classified.outcome == "failed":
        failure = classify_action_failure(
            error_code="ASSERTION_FAILED",
            error_message=classified.summary_reason or "One or more required assertions failed.",
        )
        failure_update = failure.model_dump()
        runtime.persistence.record_failure(
            execution_id=state["execution_id"],
            test_case_id=tc_id or None,
            step_order=None,
            classification=failure,
        )
    elif classified.outcome == "automation_error":
        failure = classify_action_failure(
            error_code=next((d.failure_reason for d in details if d.status == "error"), "BROWSER_ACTION_FAILED"),
            error_message=classified.summary_reason or "Assertion encountered automation error.",
        )
        failure_update = failure.model_dump()
        runtime.persistence.record_failure(
            execution_id=state["execution_id"],
            test_case_id=tc_id or None,
            step_order=None,
            classification=failure,
        )

    # Capture failure/success evidence BEFORE approved cleanup mutates browser state
    evidence_bundle = await engine.evidence.capture_case_evidence(
        browser_adapter=runtime.browser_adapter,
        session_id=sid,
        owner_id=state["owner_id"],
        execution_id=state["execution_id"],
        test_case_id=tc_id,
        outcome=classified.outcome,
        assertions=details,
        net_since_seq=net_since,
        console_since_seq=console_since,
    )
    if runtime.evidence_service is not None:
        for d in details:
            runtime.evidence_service.record_timeline_event(
                execution_id=state["execution_id"],
                event_type="assertion_failed" if d.status in {"failed", "error"} else "assertion_evaluated",
                summary=f"Assertion {d.assertion_type} ({d.assertion_id}) -> {d.status}.",
                severity="error" if d.status in {"failed", "error"} else "info",
                test_case_id=tc_id,
                assertion_id=d.assertion_id,
                metadata={"expected": d.expected_value, "actual": d.actual_value},
            )
        if classified.outcome in {"failed", "automation_error", "blocked", "inconclusive"} and sid:
            shot_type = (
                "full_page" if runtime.settings.EVIDENCE_SCREENSHOT_FULL_PAGE_ON_FAILURE else "viewport"
            )
            fail_art = await runtime.evidence_service.capture_screenshot_artifact(
                browser_adapter=runtime.browser_adapter,
                browser_session_id=sid,
                execution_id=state["execution_id"],
                owner_id=state["owner_id"],
                trigger_reason="assertion_failure",
                screenshot_type=shot_type,
                test_case_id=tc_id,
                assertion_id=next((d.assertion_id for d in details if d.status != "passed"), None),
            )
            if fail_art is not None and not evidence_bundle.screenshots:
                evidence_bundle.screenshots.append(fail_art)
            await runtime.evidence_service.capture_dom_failure_snapshot(
                browser_adapter=runtime.browser_adapter,
                browser_session_id=sid,
                execution_id=state["execution_id"],
                owner_id=state["owner_id"],
                test_case_id=tc_id,
                trigger_reason="assertion_failure_dom",
            )
        elif classified.outcome == "passed" and sid:
            await runtime.evidence_service.capture_screenshot_artifact(
                browser_adapter=runtime.browser_adapter,
                browser_session_id=sid,
                execution_id=state["execution_id"],
                owner_id=state["owner_id"],
                trigger_reason="final_state",
                screenshot_type="viewport",
                test_case_id=tc_id,
            )

    # Execute explicitly approved cleanup steps (never alters case functional outcome)
    cases = _get_test_cases(runtime)
    idx = int(state.get("current_test_index", 0))
    tc = cases[idx] if idx < len(cases) else {}
    cleanup_items = await engine.cleanup.run_cleanup(
        browser_adapter=runtime.browser_adapter,
        session_id=sid,
        owner_id=state["owner_id"],
        execution_id=state["execution_id"],
        test_case=tc,
        credential_vault=runtime.credential_vault,
    )
    cleanup_dicts = [c.model_dump(mode="json") for c in cleanup_items]

    # Finalize Module 8 self-healing verification ONLY after evaluating unmodified original assertions
    heal_attempt_ids = list(state.get("case_healing_attempt_ids") or [])
    final_case_outcome = classified.outcome
    if heal_attempt_ids:
        after_shot = None
        if runtime.evidence_service is not None and sid:
            after_shot = await runtime.evidence_service.capture_screenshot_artifact(
                browser_adapter=runtime.browser_adapter,
                browser_session_id=sid,
                execution_id=state["execution_id"],
                owner_id=state["owner_id"],
                trigger_reason="healing_after",
                screenshot_type="viewport",
                test_case_id=tc_id,
                healing_attempt_id=heal_attempt_ids[-1],
            )
        elif sid and hasattr(runtime.browser_adapter, "capture_screenshot"):
            try:
                after_shot = await runtime.browser_adapter.capture_screenshot(
                    sid, owner_id=state["owner_id"], screenshot_type="viewport"
                )
            except Exception:
                after_shot = None
        runtime.persistence.finalize_healing_verification(
            settings=runtime.settings,
            execution_id=state["execution_id"],
            attempt_ids=heal_attempt_ids,
            assertions_passed=(classified.outcome == "passed"),
            has_assertions=(len(assertions) > 0),
            after_screenshot=after_shot,
            page_url=(state.get("current_page_observation") or {}).get("url"),
            discovery_run_id=runtime.discovery_run_id,
        )
        if runtime.evidence_service is not None:
            runtime.evidence_service.record_timeline_event(
                execution_id=state["execution_id"],
                event_type="recovery_completed",
                summary=f"Healing verification finalized (assertions_passed={classified.outcome == 'passed'}).",
                severity="info" if classified.outcome == "passed" else "warning",
                test_case_id=tc_id,
                healing_attempt_id=heal_attempt_ids[-1],
            )
        if (
            classified.outcome == "passed"
            and not assertions
            and runtime.settings.HEALING_REQUIRE_ASSERTION_VERIFICATION
        ):
            final_case_outcome = "inconclusive"

    updates: dict[str, Any] = {
        "assertion_result_refs": [{"test_case_id": tc_id, "results": serialised}],
        "current_test_outcome": final_case_outcome,
        "case_evidence_refs": evidence_bundle.model_dump(mode="json"),
        "case_cleanup_results": cleanup_dicts,
        "case_contradictory_evidence": classified.contradictory_evidence,
        "case_soft_failure_count": classified.soft_failure_count,
        "next_route": "store_result",
    }
    if failure_update is not None:
        updates["failure_classification"] = failure_update
    return updates


async def store_result_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Persist TestCaseExecution outcome, evidence, cleanup, duration, and advance execution."""
    runtime = _get_runtime(config)
    engine = _get_execution_engine(runtime)
    tc_id = state.get("current_test_case_id")
    outcome = str(state.get("current_test_outcome") or "inconclusive")
    if outcome == "running":
        outcome = "inconclusive"

    case_assertions: list[dict[str, Any]] = []
    for entry in reversed(state.get("assertion_result_refs") or []):
        if entry.get("test_case_id") == tc_id:
            case_assertions = list(entry.get("results") or [])
            break

    evidence_dict = state.get("case_evidence_refs")
    if evidence_dict is None and tc_id and outcome in {"failed", "automation_error", "blocked", "inconclusive"}:
        bundle = await engine.evidence.capture_case_evidence(
            browser_adapter=runtime.browser_adapter,
            session_id=state.get("browser_session_id"),
            owner_id=state["owner_id"],
            execution_id=state["execution_id"],
            test_case_id=str(tc_id),
            outcome=outcome,
            assertions=[],
            net_since_seq=int(state.get("case_net_seq_start", 0)),
            console_since_seq=int(state.get("case_console_seq_start", 0)),
        )
        evidence_dict = bundle.model_dump(mode="json")

    cleanup_dicts = list(state.get("case_cleanup_results") or [])
    if not cleanup_dicts and tc_id and outcome in {"failed", "automation_error"}:
        cases = _get_test_cases(runtime)
        idx = int(state.get("current_test_index", 0))
        tc = cases[idx] if idx < len(cases) else {}
        if tc.get("cleanup_steps"):
            cleanup_items = await engine.cleanup.run_cleanup(
                browser_adapter=runtime.browser_adapter,
                session_id=state.get("browser_session_id"),
                owner_id=state["owner_id"],
                execution_id=state["execution_id"],
                test_case=tc,
                credential_vault=runtime.credential_vault,
            )
            cleanup_dicts = [c.model_dump(mode="json") for c in cleanup_items]

    started_epoch = state.get("case_started_epoch")
    duration_ms = (
        round(max(0.0, (time.perf_counter() - float(started_epoch)) * 1000.0), 2)
        if started_epoch is not None
        else None
    )

    err_msg = None
    if state.get("failure_classification"):
        err_msg = state["failure_classification"].get("message")  # type: ignore[union-attr]
    elif state.get("error_info"):
        err_msg = state["error_info"].get("message")  # type: ignore[union-attr]

    if tc_id:
        ds_row_idx = state.get("active_dataset_row_index")
        uniques = list(state.get("generated_unique_ids") or [])
        healed_cnt = int(state.get("case_healed_step_count", 0))
        heal_ids = list(state.get("case_healing_attempt_ids") or [])
        if outcome == "passed":
            heal_status = "passed_with_verified_healing" if healed_cnt > 0 else "passed_without_healing"
        elif outcome == "failed":
            heal_status = "failed_assertion"
        elif outcome == "blocked" and heal_ids:
            heal_status = "blocked_recovery"
        elif outcome == "inconclusive" and heal_ids:
            heal_status = "inconclusive_recovery"
        elif outcome == "automation_error":
            heal_status = "automation_error"
        else:
            heal_status = "none"

        if runtime.evidence_service is not None:
            sid_curr = state.get("browser_session_id")
            raw_net: list[dict[str, Any]] = []
            raw_con: list[dict[str, Any]] = []
            if sid_curr and hasattr(runtime.browser_adapter, "get_network_events"):
                try:
                    raw_net = await runtime.browser_adapter.get_network_events(
                        sid_curr, owner_id=state["owner_id"], since_seq=0
                    )
                except Exception:
                    raw_net = []
            if sid_curr and hasattr(runtime.browser_adapter, "get_console_events"):
                try:
                    raw_con = await runtime.browser_adapter.get_console_events(
                        sid_curr, owner_id=state["owner_id"], since_seq=0
                    )
                except Exception:
                    raw_con = []
            cases_list = _get_test_cases(runtime)
            idx_cur = int(state.get("current_test_index", 0))
            tc_planned = cases_list[idx_cur] if idx_cur < len(cases_list) else {}
            runtime.evidence_service.flush_case_telemetry(
                execution_id=state["execution_id"],
                test_case_id=tc_id,
                raw_network_events=raw_net,
                raw_console_events=raw_con,
                assertions=case_assertions,
                planned_assertions=list(tc_planned.get("assertions") or []),
                contradictory_evidence=list(state.get("case_contradictory_evidence") or []),
            )
            runtime.evidence_service.record_timeline_event(
                execution_id=state["execution_id"],
                event_type="test_completed",
                summary=f"Test case '{tc_id}' finished with outcome '{outcome}'.",
                severity="info" if outcome == "passed" else "warning",
                test_case_id=tc_id,
                metadata={"outcome": outcome, "duration_ms": duration_ms},
            )

        runtime.persistence.finalize_case_execution(
            execution_id=state["execution_id"],
            test_case_id=tc_id,
            outcome=outcome,
            assertion_results=case_assertions,
            error_message=err_msg,
            duration_ms=duration_ms,
            precondition_results=list(state.get("case_precondition_results") or []),
            evidence_refs=evidence_dict or {},
            cleanup_results=cleanup_dicts,
            case_metrics={
                "contradictory_evidence": list(state.get("case_contradictory_evidence") or []),
                "soft_failure_count": int(state.get("case_soft_failure_count", 0)),
                "healing_status": heal_status,
                "healed_step_count": healed_cnt,
            },
            generated_unique_ids=uniques,
            dataset_id=runtime.dataset_id,
            dataset_version_id=runtime.dataset_version_id,
            dataset_row_index=ds_row_idx,
            healed_count=healed_cnt,
            healing_status=heal_status,
        )
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="test_case_completed",
            message=f"Test case '{tc_id}' finished with outcome '{outcome}'.",
            payload={"test_case_id": tc_id, "outcome": outcome, "duration_ms": duration_ms},
        )

    next_index = int(state.get("current_test_index", 0)) + 1
    should_stop = bool(
        _is_cancelled(state, runtime)
        or _is_timed_out(state)
        or int(state.get("action_count", 0)) >= runtime.settings.AGENT_MAX_STEPS
        or (state.get("failure_classification") or {}).get("category") == "browser_crash"
        or next_index >= int(state.get("total_test_cases", 0))
    )
    post_rca_route = "finalize_execution" if should_stop else "select_test_case"
    rca_enabled = (
        bool(state.get("rca_enabled"))
        if state.get("rca_enabled") is not None
        else bool(runtime.settings.RCA_ENABLED)
    )
    should_analyze = bool(
        rca_enabled
        and runtime.rca_service is not None
        and tc_id
        and outcome in {"failed", "automation_error", "blocked", "inconclusive"}
        and not _is_cancelled(state, runtime)
    )

    return {
        "current_test_index": next_index,
        "current_step_index": 0,
        "current_action": None,
        "case_duration_ms": duration_ms,
        "pending_post_rca_route": post_rca_route,
        "next_route": "analyze_failure" if should_analyze else post_rca_route,
    }


async def analyze_failure_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Run bounded deterministic + conditional LLM Module 10 RCA without corrupting test verdicts."""
    runtime = _get_runtime(config)
    post_route = str(state.get("pending_post_rca_route") or "finalize_execution")
    if _is_cancelled(state, runtime):
        return {"cancellation_requested": True, "lifecycle_status": "cancelled", "next_route": "finalize_execution"}

    tc_id = state.get("current_test_case_id")
    if runtime.rca_service is None or not tc_id:
        return {"next_route": post_route}

    allow_llm = (
        state.get("rca_llm_enabled")
        if state.get("rca_llm_enabled") is not None
        else runtime.rca_llm_enabled_override
    )
    global_rem = max(0, runtime.settings.AGENT_MAX_LLM_CALLS - int(state.get("llm_calls_used", 0)))
    rca_calls_done = int(state.get("rca_llm_calls_used", 0))

    new_analysis_ids: list[str] = []
    new_draft_ids: list[str] = []
    new_repro_ids: list[str] = []
    added_calls = 0
    added_tokens = 0

    try:
        with SessionLocal() as db:
            row = await runtime.rca_service.analyze_test_case_failure(
                db,
                execution_id=state["execution_id"],
                test_case_id=str(tc_id),
                owner_id=state["owner_id"],
                trigger_source="langgraph",
                application_version=state.get("rca_application_version"),
                allow_llm=allow_llm,
                bypass_cache=False,
                global_remaining_llm_budget=global_rem,
                execution_llm_budget_used=rca_calls_done,
            )
            new_analysis_ids.append(row.id)
            if row.defect_draft is not None:
                new_draft_ids.append(row.defect_draft.id)
                if row.defect_draft.reproduction_status == "pending_reproduction":
                    new_repro_ids.append(row.defect_draft.id)
            added_calls = int(row.llm_calls_used or 0)
            added_tokens = int(row.total_tokens or 0)
            if runtime.evidence_service is not None:
                runtime.evidence_service.record_timeline_event(
                    execution_id=state["execution_id"],
                    event_type="rca_completed",
                    summary=(
                        f"RCA ({row.analysis_mode}) finished for '{tc_id}': "
                        f"categories={row.failure_categories_json}, strength={row.evidence_strength}."
                    ),
                    severity="info",
                    test_case_id=str(tc_id),
                    metadata={
                        "analysis_id": row.id,
                        "defect_draft_id": row.defect_draft.id if row.defect_draft else None,
                        "llm_used": row.llm_used,
                        "cache_hit": row.cache_hit,
                    },
                )
            await runtime.event_emitter.emit(
                execution_id=state["execution_id"],
                event_type="rca_analysis_completed",
                message=f"Root cause analysis completed for test case '{tc_id}' ({row.analysis_mode}).",
                payload={
                    "analysis_id": row.id,
                    "test_case_id": str(tc_id),
                    "categories": row.failure_categories_json,
                    "defect_draft_id": row.defect_draft.id if row.defect_draft else None,
                },
            )
    except Exception as exc:
        # Failure handling guarantee: RCA persistence/LLM errors NEVER fail or alter test execution outcomes
        await runtime.event_emitter.emit(
            execution_id=state["execution_id"],
            event_type="rca_analysis_failed",
            message=f"RCA fallback skipped for '{tc_id}': {str(exc)[:200]}",
            payload={"test_case_id": str(tc_id)},
        )

    updates: dict[str, Any] = {
        "next_route": post_route,
        "rca_analysis_ids": new_analysis_ids,
        "rca_defect_draft_ids": new_draft_ids,
        "reproduction_candidate_draft_ids": new_repro_ids,
    }
    if added_calls or added_tokens:
        updates["llm_calls_used"] = int(state.get("llm_calls_used", 0)) + added_calls
        updates["llm_tokens_used"] = int(state.get("llm_tokens_used", 0)) + added_tokens
        updates["rca_llm_calls_used"] = rca_calls_done + added_calls
    return updates


async def finalize_execution_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Compute final execution lifecycle status, Module 6 metrics, and summary statistics."""
    runtime = _get_runtime(config)
    now_iso = utc_now().isoformat()

    err_msg: str | None = None
    if state.get("error_info"):
        err_msg = str(state["error_info"].get("message"))  # type: ignore[union-attr]

    if _is_cancelled(state, runtime):
        final_status = "cancelled"
        event_type = "execution_cancelled"
        event_msg = "Execution was cancelled."
    elif not state.get("plan_valid", True):
        final_status = "failed"
        event_type = "execution_completed"
        event_msg = "Execution failed pre-run plan validation."
    elif _is_timed_out(state) or (state.get("error_info") or {}).get("code") == "EXECUTION_TIMEOUT":
        final_status = "failed"
        event_type = "execution_completed"
        event_msg = "Maximum execution duration exceeded."
        err_msg = err_msg or "Maximum execution duration exceeded."
    elif state.get("error_info") and state.get("lifecycle_status") == "failed":
        final_status = "failed"
        event_type = "execution_completed"
        event_msg = "Execution terminated with fatal error."
    else:
        final_status = "completed"
        event_type = "execution_completed"
        event_msg = "Orchestrated test execution finished."

    # Release browser and finalize evidence artifacts BEFORE marking terminal status
    # so polling clients immediately see complete evidence, trace, video, and auto-bundles.
    sid = state.get("browser_session_id")
    close_info: dict[str, Any] | None = None
    if sid:
        try:
            close_info = await runtime.browser_adapter.close_session(sid, owner_id=state["owner_id"])
        except Exception:
            close_info = None
    if runtime.evidence_service is not None:
        has_fail = final_status in {"failed", "interrupted"}
        try:
            with SessionLocal() as db:
                from app.models.execution import TestExecution as _TestExecModel

                ex_row = db.get(_TestExecModel, state["execution_id"])
                if ex_row is not None:
                    has_fail = bool(
                        has_fail
                        or ex_row.failed_count > 0
                        or ex_row.automation_error_count > 0
                        or ex_row.blocked_count > 0
                    )
        except Exception:
            pass
        try:
            runtime.evidence_service.finalize_execution_session(
                execution_id=state["execution_id"],
                final_status=final_status,
                has_failures=has_fail,
                trace_path=(close_info or {}).get("trace_path"),
                video_path=(close_info or {}).get("video_path"),
                remaining_network_events=(close_info or {}).get("remaining_network_events"),
                remaining_console_events=(close_info or {}).get("remaining_console_events"),
                browser_errors=(close_info or {}).get("errors"),
            )
        except Exception:
            pass

    # Mark completed timestamp first so duration metric includes full execution span
    runtime.persistence.update_execution_status(
        state["execution_id"],
        status=final_status,
        browser_session_id=None if sid else state.get("browser_session_id"),
        action_count=int(state.get("action_count", 0)),
        retry_count=int(state.get("total_retries", 0)),
        llm_calls_used=int(state.get("llm_calls_used", 0)),
        llm_tokens_used=int(state.get("llm_tokens_used", 0)),
        error_message=err_msg,
        completed=True,
    )
    exec_metrics = runtime.persistence.compute_execution_metrics(
        execution_id=state["execution_id"],
        total_planned_tests=int(state.get("total_test_cases", 0)),
        started_at_iso=state.get("started_at"),
    )
    stats = {
        "total_test_cases": int(state.get("total_test_cases", 0)),
        "action_count": int(state.get("action_count", 0)),
        "total_retries": int(state.get("total_retries", 0)),
        "llm_calls_used": int(state.get("llm_calls_used", 0)),
        "llm_tokens_used": int(state.get("llm_tokens_used", 0)),
        "execution_metrics": exec_metrics,
    }
    runtime.persistence.update_execution_status(
        state["execution_id"],
        status=final_status,
        stats=stats,
    )
    await runtime.event_emitter.emit(
        execution_id=state["execution_id"],
        event_type=event_type,
        message=event_msg,
        payload={"status": final_status, **stats},
    )
    return {
        "lifecycle_status": final_status,
        "completed_at": now_iso,
        "browser_session_id": None if sid else state.get("browser_session_id"),
    }


async def cleanup_node(
    state: AgentOrchestrationState, config: RunnableConfig
) -> dict[str, Any]:
    """Release isolated browser session resources cleanly and finalize evidence artifacts."""
    runtime = _get_runtime(config)
    sid = state.get("browser_session_id")
    close_info: dict[str, Any] | None = None
    if sid:
        try:
            close_info = await runtime.browser_adapter.close_session(sid, owner_id=state["owner_id"])
        except Exception:
            close_info = None
    if runtime.evidence_service is not None:
        final_status = str(state.get("lifecycle_status") or "completed")
        has_fail = final_status in {"failed", "interrupted"}
        try:
            with SessionLocal() as db:
                from app.models.execution import TestExecution as _TestExecModel

                ex_row = db.get(_TestExecModel, state["execution_id"])
                if ex_row is not None:
                    has_fail = bool(
                        has_fail
                        or ex_row.failed_count > 0
                        or ex_row.automation_error_count > 0
                        or ex_row.blocked_count > 0
                    )
        except Exception:
            pass
        try:
            runtime.evidence_service.finalize_execution_session(
                execution_id=state["execution_id"],
                final_status=final_status,
                has_failures=has_fail,
                trace_path=(close_info or {}).get("trace_path"),
                video_path=(close_info or {}).get("video_path"),
                remaining_network_events=(close_info or {}).get("remaining_network_events"),
                remaining_console_events=(close_info or {}).get("remaining_console_events"),
                browser_errors=(close_info or {}).get("errors"),
            )
        except Exception:
            pass
    runtime.persistence.update_execution_status(
        state["execution_id"],
        status=str(state.get("lifecycle_status") or "completed"),
        browser_session_id=None,
    )
    return {"browser_session_id": None}
