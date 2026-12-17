"""Pydantic contracts for Module 6 test execution, preconditions, assertions, evidence, cleanup, and metrics."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


AssertionStatus = Literal["passed", "failed", "inconclusive", "unsupported", "error"]
PreconditionStatus = Literal["satisfied", "blocked", "inconclusive", "unsupported"]
CleanupStatus = Literal["passed", "failed", "skipped"]


class PreconditionCheckResult(BaseModel):
    """Outcome of validating an individual test precondition."""

    model_config = ConfigDict(extra="forbid")

    precondition_id: str
    precondition_type: str
    description: str
    status: PreconditionStatus
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class TestPreconditionSummary(BaseModel):
    """Aggregated precondition validation gate for a single test case."""

    model_config = ConfigDict(extra="forbid")

    all_satisfied: bool
    gate_outcome: Literal["proceed", "blocked", "inconclusive"]
    checks: list[PreconditionCheckResult] = Field(default_factory=list)
    summary_message: str = ""


class StepExecutionDetail(BaseModel):
    """Structured result emitted by StepExecutor for an individual step."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    test_case_id: str
    step_id: str
    step_order: int
    action: str
    status: Literal["success", "error", "blocked", "skipped"]
    started_at: datetime
    completed_at: datetime
    duration_ms: float
    sanitised_parameters: dict[str, Any] = Field(default_factory=dict)
    observed_result: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    failure_category: str | None = None
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)


class AssertionEvaluationDetail(BaseModel):
    """Strict structured assertion result preserving timing, layer, requirement, and evidence."""

    model_config = ConfigDict(extra="forbid")

    assertion_id: str | None = None
    assertion_type: str
    status: AssertionStatus
    critical: bool = True
    expected_value: Any = None
    actual_value: Any = None
    duration_ms: float = 0.0
    timeout_ms: int | None = None
    timed_out: bool = False
    failure_reason: str | None = None
    message: str = ""
    requirement_id: str | None = None
    evidence_source: str | None = None
    validation_layer: str = "ui"
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CleanupOutcomeItem(BaseModel):
    """Result of executing an explicitly approved, resource-scoped cleanup step."""

    model_config = ConfigDict(extra="forbid")

    step_order: int
    action: str
    description: str = ""
    status: CleanupStatus
    duration_ms: float = 0.0
    error_message: str | None = None


class EvidenceBundleSchema(BaseModel):
    """Minimal structured evidence references captured for a test case (ready for Module 9)."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    test_case_id: str
    captured_at: datetime
    current_url: str | None = None
    screenshots: list[dict[str, Any]] = Field(default_factory=list)
    network_event_refs: list[dict[str, Any]] = Field(default_factory=list)
    console_error_refs: list[dict[str, Any]] = Field(default_factory=list)
    observed_elements: list[dict[str, Any]] = Field(default_factory=list)
    assertion_timestamps: list[str] = Field(default_factory=list)


class ExecutionMetricsSchema(BaseModel):
    """Deterministic execution metrics calculated at execution finalization (excludes health score)."""

    model_config = ConfigDict(extra="forbid")

    total_planned_tests: int = 0
    total_attempted_tests: int = 0
    passed_tests: int = 0
    failed_tests: int = 0
    blocked_tests: int = 0
    automation_errors: int = 0
    inconclusive_tests: int = 0
    skipped_tests: int = 0
    cancelled_tests: int = 0
    total_assertions: int = 0
    passed_assertions: int = 0
    failed_assertions: int = 0
    inconclusive_or_unsupported_assertions: int = 0
    assertion_evaluation_coverage: float = 0.0
    test_evaluation_coverage: float = 0.0
    pass_rate_among_evaluated_tests: float = 0.0
    average_test_duration_ms: float = 0.0
    total_execution_duration_ms: float = 0.0
    metric_formulas: dict[str, str] = Field(default_factory=dict)


class ResultClassificationOutput(BaseModel):
    """Aggregated case outcome and multi-layer contradiction summary."""

    model_config = ConfigDict(extra="forbid")

    outcome: Literal[
        "passed",
        "failed",
        "blocked",
        "automation_error",
        "inconclusive",
        "skipped",
        "cancelled",
    ]
    soft_failure_count: int = 0
    contradictory_evidence: list[str] = Field(default_factory=list)
    summary_reason: str = ""
