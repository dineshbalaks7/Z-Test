"""Serialisable typed LangGraph agent state definition and reducers."""

import operator
from typing import Annotated, Any, TypedDict


def _merge_unique_str_list(existing: list[str] | None, updates: list[str] | None) -> list[str]:
    """Append-only deduplicating reducer for idempotency keys and event refs."""
    result = list(existing or [])
    seen = set(result)
    for item in updates or []:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


class AgentOrchestrationState(TypedDict, total=False):
    """
    Serialisable LangGraph state for bounded deterministic test plan execution.

    Invariant: never stores live BrowserSession objects, DB sessions, raw credentials,
    API keys, or large raw HTML/screenshot binary payloads.
    """

    execution_id: str
    thread_id: str
    owner_id: str
    application_id: str
    test_plan_id: str
    approved_version_id: str
    approved_version_number: int
    dataset_id: str | None
    dataset_version_id: str | None
    active_dataset_row_index: int | None
    generated_unique_ids: list[str]

    browser_session_id: str | None
    current_test_index: int
    current_step_index: int
    total_test_cases: int
    current_test_case_id: str | None
    current_step_order: int | None
    current_action: dict[str, Any] | None
    current_page_observation: dict[str, Any] | None
    latest_action_result: dict[str, Any] | None

    assertion_result_refs: Annotated[list[dict[str, Any]], operator.add]
    current_case_assertions: list[dict[str, Any]]
    executed_side_effect_keys: Annotated[list[str], _merge_unique_str_list]

    action_count: int
    retry_count: int
    total_retries: int
    llm_calls_used: int
    llm_tokens_used: int

    failure_classification: dict[str, Any] | None
    recovery_strategy_used: str | None
    approval_status: str
    pending_approval_id: str | None
    approval_decision: dict[str, Any] | None
    require_step_approval_for_high_risk: bool

    cancellation_requested: bool
    lifecycle_status: str
    current_test_outcome: str | None
    started_at: str | None
    deadline_epoch: float | None
    completed_at: str | None
    error_info: dict[str, Any] | None

    plan_valid: bool
    next_route: str | None

    # Module 6 execution, assertion, isolation, evidence, and cleanup tracking
    case_net_seq_start: int
    case_console_seq_start: int
    case_started_epoch: float | None
    case_precondition_results: list[dict[str, Any]]
    case_step_telemetry: list[dict[str, Any]]
    case_evidence_refs: dict[str, Any] | None
    case_cleanup_results: list[dict[str, Any]]
    case_contradictory_evidence: list[str]
    case_soft_failure_count: int
    case_duration_ms: float | None

    # Module 8 bounded self-healing tracking (large payloads kept out of checkpoints)
    healing_enabled: bool | None
    healing_llm_enabled: bool | None
    healing_attempts_test: int
    healing_attempts_execution: int
    healing_llm_calls: int
    step_locator_overrides: dict[str, dict[str, Any]]
    case_healing_attempt_ids: list[str]
    case_healed_step_count: int

    # Module 9 bounded evidence session reference (artifacts & logs kept out of checkpoints)
    evidence_session_id: str | None
    evidence_policy: dict[str, Any] | None

    # Module 10 compact RCA identifiers & reproduction routing hook (no large evidence bundles)
    rca_enabled: bool | None
    rca_llm_enabled: bool | None
    rca_application_version: str | None
    rca_llm_calls_used: int
    rca_analysis_ids: Annotated[list[str], _merge_unique_str_list]
    rca_defect_draft_ids: Annotated[list[str], _merge_unique_str_list]
    reproduction_candidate_draft_ids: Annotated[list[str], _merge_unique_str_list]
    pending_post_rca_route: str | None
