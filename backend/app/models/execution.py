"""SQLAlchemy ORM models for Module 5 LangGraph test execution orchestration."""

from datetime import datetime
from typing import Any
import uuid

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.utils.datetime import utc_now


class TestExecution(Base):
    """Top-level orchestrated execution run for an immutable approved TestPlanVersion."""

    __tablename__ = "test_executions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    application_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    approved_version_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plan_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    approved_version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    browser_session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    total_test_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_test_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    blocked_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    automation_error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inconclusive_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cancelled_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    action_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_tokens_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    require_step_approval_for_high_risk: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    dataset_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    dataset_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    healing_attempts_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    verified_healings_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    stats_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    test_case_executions: Mapped[list["TestCaseExecution"]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
        order_by="TestCaseExecution.order_index",
    )
    step_executions: Mapped[list["TestStepExecution"]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
    )
    events: Mapped[list["ExecutionEvent"]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
        order_by="ExecutionEvent.created_at",
    )
    failure_classifications: Mapped[list["FailureClassification"]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
    )
    recovery_attempts: Mapped[list["RecoveryAttempt"]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
    )
    approval_requests: Mapped[list["ExecutionApprovalRequest"]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
    )
    assertion_executions: Mapped[list["TestAssertionExecution"]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
    )


class TestCaseExecution(Base):
    """Execution result record for a single approved test case within a TestExecution."""

    __tablename__ = "test_case_executions"
    __table_args__ = (
        UniqueConstraint("execution_id", "test_case_id", name="uq_case_exec_per_execution"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dataset_row_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dataset_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    generated_unique_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    healed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    healing_status: Mapped[str] = mapped_column(String(64), nullable=False, default="none")
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    assertion_results_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    precondition_results_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    evidence_refs_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    cleanup_results_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    metrics_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    execution: Mapped["TestExecution"] = relationship(back_populates="test_case_executions")


class TestStepExecution(Base):
    """Idempotent execution record for a single browser action step."""

    __tablename__ = "test_step_executions"
    __table_args__ = (
        UniqueConstraint("execution_id", "idempotency_key", name="uq_step_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_case_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_id: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sanitised_parameters_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    result_data_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    evidence_refs_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    execution: Mapped["TestExecution"] = relationship(back_populates="step_executions")


class ExecutionEvent(Base):
    """Sanitised structured progress event emitted during orchestrated execution."""

    __tablename__ = "execution_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    message: Mapped[str] = mapped_column(String(512), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    execution: Mapped["TestExecution"] = relationship(back_populates="events")


class FailureClassification(Base):
    """Structured failure classification distinguishing application defects vs automation issues."""

    __tablename__ = "failure_classifications"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_execution_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("test_case_executions.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    step_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    is_application_defect: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    recoverable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    execution: Mapped["TestExecution"] = relationship(back_populates="failure_classifications")


class RecoveryAttempt(Base):
    """Audit record for deterministic (or future AI) recovery attempts."""

    __tablename__ = "recovery_attempts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_execution_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("test_case_executions.id", ondelete="CASCADE"),
        nullable=True,
    )
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    succeeded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    execution: Mapped["TestExecution"] = relationship(back_populates="recovery_attempts")


class ExecutionApprovalRequest(Base):
    """Human-in-the-loop approval record bound to execution, action, params, and plan version."""

    __tablename__ = "execution_approval_requests"
    __table_args__ = (
        UniqueConstraint(
            "execution_id",
            "test_case_id",
            "step_order",
            "approved_version_id",
            name="uq_exec_approval_step",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_id: Mapped[str] = mapped_column(String(32), nullable=False)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_version_id: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    parameters_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    risk_level: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_reasons_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    decision_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decision_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    execution: Mapped["TestExecution"] = relationship(back_populates="approval_requests")


class TestAssertionExecution(Base):
    """Normalised per-assertion evaluation record with expected/actual comparison and idempotency."""

    __tablename__ = "test_assertion_executions"
    __table_args__ = (
        UniqueConstraint("execution_id", "idempotency_key", name="uq_assertion_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_case_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    assertion_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    assertion_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    validation_layer: Mapped[str] = mapped_column(String(32), nullable=False, default="ui")
    expected_value_json: Mapped[Any] = mapped_column(JSON, nullable=True)
    actual_value_json: Mapped[Any] = mapped_column(JSON, nullable=True)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    timeout_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    requirement_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence_refs_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    execution: Mapped["TestExecution"] = relationship(back_populates="assertion_executions")
