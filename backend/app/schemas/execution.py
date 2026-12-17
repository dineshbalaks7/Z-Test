"""Pydantic schemas for Module 5 LangGraph test execution orchestration, events, failures, and HITL approvals."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.execution.schemas import ExecutionMetricsSchema

ExecutionLifecycleStatus = Literal[
    "pending",
    "running",
    "awaiting_approval",
    "paused",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
]

TestCaseOutcome = Literal[
    "pending",
    "running",
    "passed",
    "failed",
    "blocked",
    "automation_error",
    "inconclusive",
    "skipped",
    "cancelled",
]

FailureCategory = Literal[
    "locator_not_found",
    "ambiguous_locator",
    "stale_element_reference",
    "navigation_failure",
    "action_timeout",
    "browser_crash",
    "authentication_required",
    "precondition_failure",
    "unsupported_action",
    "security_policy_violation",
    "assertion_failure",
    "unexpected_browser_state",
    "cancellation",
    "internal_execution_error",
]

ApprovalDecisionStatus = Literal["pending", "approved", "rejected", "expired"]


class StartExecutionRequest(BaseModel):
    """Request body to start orchestrated execution of an approved test plan."""

    model_config = ConfigDict(extra="forbid")

    test_plan_id: str = Field(..., min_length=1, max_length=64)
    selected_test_case_ids: list[str] | None = Field(default=None, min_length=1, max_length=30)
    parent_execution_id: str | None = Field(default=None, max_length=64)
    owner_id: str = Field(default="default", min_length=1, max_length=128)
    require_step_approval_for_high_risk: bool = True
    test_account_credentials: dict[str, str] = Field(default_factory=dict)
    dataset_id: str | None = Field(default=None, max_length=64)
    dataset_row_indices: list[int] | None = None
    healing_enabled: bool | None = None
    healing_llm_enabled: bool | None = None
    evidence_policy: dict[str, Any] | None = None
    rca_enabled: bool | None = None
    rca_llm_enabled: bool | None = None
    application_version: str | None = Field(default=None, max_length=64)


class ApprovalDecisionRequest(BaseModel):
    """Request body to approve or reject a paused HITL step approval request."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    reviewer: str = Field(default="reviewer", min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)


class ResumeExecutionRequest(BaseModel):
    """Request body to resume an awaiting_approval, paused, or interrupted execution."""

    model_config = ConfigDict(extra="forbid")

    reviewer: str = Field(default="reviewer", min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)


class FailureClassificationSchema(BaseModel):
    """Structured classification distinguishing software defects from automation failures."""

    model_config = ConfigDict(extra="forbid")

    category: FailureCategory
    is_application_defect: bool
    recoverable: bool
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class AssertionEvaluationResult(BaseModel):
    """Result returned by Module 5/6 assertion evaluators without fabricating unsupported passes."""

    model_config = ConfigDict(extra="forbid")

    assertion_id: str | None = None
    assertion_type: str
    status: Literal["passed", "failed", "inconclusive", "unsupported", "error"]
    message: str
    expected_value: Any = None
    actual_value: Any = None
    duration_ms: float = 0.0
    timeout_ms: int | None = None
    failure_reason: str | None = None
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    requirement_id: str | None = None
    critical: bool = True
    validation_layer: str = "ui"


class TestExecutionSummarySchema(BaseModel):
    """Top-level execution lifecycle status and counters."""

    id: str
    application_id: str
    test_plan_id: str
    approved_version_id: str
    approved_version_number: int
    owner_id: str
    thread_id: str
    dataset_id: str | None = None
    dataset_version_id: str | None = None
    healing_attempts_count: int = 0
    verified_healings_count: int = 0
    status: ExecutionLifecycleStatus
    browser_session_id: str | None = None
    total_test_cases: int
    completed_test_cases: int
    passed_count: int
    failed_count: int
    blocked_count: int
    automation_error_count: int
    inconclusive_count: int
    skipped_count: int
    cancelled_count: int
    action_count: int
    retry_count: int
    llm_calls_used: int
    llm_tokens_used: int
    stats: dict[str, Any] = Field(default_factory=dict)
    metrics: ExecutionMetricsSchema | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime


class ExecutionProgressSchema(BaseModel):
    """Live execution progress combined with latest LangGraph checkpoint cursor if available."""

    execution_id: str
    status: ExecutionLifecycleStatus
    thread_id: str
    total_test_cases: int
    completed_test_cases: int
    current_test_index: int | None = None
    current_step_index: int | None = None
    action_count: int
    retry_count: int
    llm_calls_used: int
    checkpoint_available: bool = False
    pending_approval_count: int = 0
    elapsed_seconds: float = 0.0


class TestCaseExecutionSchema(BaseModel):
    """Persisted outcome for an individual test case execution."""

    id: str
    execution_id: str
    test_case_id: str
    title: str
    order_index: int
    dataset_row_index: int | None = None
    dataset_version_id: str | None = None
    generated_unique_ids: list[str] = Field(default_factory=list)
    healed_count: int = 0
    healing_status: str = "none"
    outcome: TestCaseOutcome
    assertion_results: list[dict[str, Any]] = Field(default_factory=list)
    precondition_results: list[dict[str, Any]] = Field(default_factory=list)
    evidence_refs: dict[str, Any] = Field(default_factory=dict)
    cleanup_results: list[dict[str, Any]] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    duration_ms: float | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class TestStepExecutionSchema(BaseModel):
    """Persisted outcome for a single executed browser action step."""

    id: str
    execution_id: str
    test_case_execution_id: str
    test_case_id: str
    step_order: int
    action: str
    status: str
    duration_ms: float
    sanitised_parameters: dict[str, Any] = Field(default_factory=dict)
    result_data: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    executed_at: datetime


class TestAssertionExecutionSchema(BaseModel):
    """Normalised persisted assertion record with expected vs actual comparison."""

    id: str
    execution_id: str
    test_case_execution_id: str
    test_case_id: str
    assertion_id: str | None = None
    assertion_type: str
    status: str
    critical: bool
    validation_layer: str
    expected_value: Any = None
    actual_value: Any = None
    duration_ms: float
    timeout_ms: int | None = None
    failure_reason: str | None = None
    message: str
    requirement_id: str | None = None
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime


class FailureClassificationDetailSchema(BaseModel):
    """Persisted failure classification record for debugging and Module 7 root cause analysis."""

    id: str
    execution_id: str
    test_case_execution_id: str | None = None
    step_order: int | None = None
    category: FailureCategory
    is_application_defect: bool
    recoverable: bool
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ExecutionEventSchema(BaseModel):
    """Sanitised structured execution progress event."""

    id: str
    execution_id: str
    event_type: str
    message: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ExecutionApprovalRequestSchema(BaseModel):
    """Human-in-the-loop approval request bound to execution, action, parameters, and plan version."""

    id: str
    execution_id: str
    test_case_id: str
    step_order: int
    approved_version_id: str
    owner_id: str
    action: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    risk_level: str
    risk_reasons: list[str] = Field(default_factory=list)
    status: ApprovalDecisionStatus
    decision_by: str | None = None
    decision_comment: str | None = None
    expires_at: datetime
    decided_at: datetime | None = None
    created_at: datetime
