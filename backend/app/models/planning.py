"""SQLAlchemy ORM models for Module 4 AI test planning, versioning, approvals, coverage, and LLM metrics."""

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
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.utils.datetime import utc_now


class TestPlan(Base):
    """Top-level test plan generated from user requirements and a discovery run."""

    __tablename__ = "test_plans"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    application_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    discovery_run_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovery_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)
    requirements_text: Mapped[str] = mapped_column(Text, nullable=False)
    cache_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    current_version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    approved_version_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    warnings_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    versions: Mapped[list["TestPlanVersion"]] = relationship(
        back_populates="test_plan",
        cascade="all, delete-orphan",
    )
    suites: Mapped[list["TestSuite"]] = relationship(
        back_populates="test_plan",
        cascade="all, delete-orphan",
    )
    test_cases: Mapped[list["TestCase"]] = relationship(
        back_populates="test_plan",
        cascade="all, delete-orphan",
    )
    requirement_references: Mapped[list["RequirementReference"]] = relationship(
        back_populates="test_plan",
        cascade="all, delete-orphan",
    )
    approval_records: Mapped[list["ApprovalRecord"]] = relationship(
        back_populates="test_plan",
        cascade="all, delete-orphan",
    )
    validation_results: Mapped[list["PlanValidationResult"]] = relationship(
        back_populates="test_plan",
        cascade="all, delete-orphan",
    )
    coverage_reports: Mapped[list["PlanCoverageReport"]] = relationship(
        back_populates="test_plan",
        cascade="all, delete-orphan",
    )
    llm_usage_metrics: Mapped[list["LLMUsageMetric"]] = relationship(
        back_populates="test_plan",
        cascade="all, delete-orphan",
    )


class TestPlanVersion(Base):
    """Immutable snapshot created when a validated test plan is approved."""

    __tablename__ = "test_plan_versions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    is_immutable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    approved_by: Mapped[str] = mapped_column(String(128), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    test_plan: Mapped["TestPlan"] = relationship(back_populates="versions")


class TestSuite(Base):
    """Logical grouping of generated test cases within a test plan."""

    __tablename__ = "test_suites"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="functional")

    test_plan: Mapped["TestPlan"] = relationship(back_populates="suites")
    test_cases: Mapped[list["TestCase"]] = relationship(back_populates="suite")


class TestCase(Base):
    """Structured executable test case generated from requirements and discovery map."""

    __tablename__ = "test_cases"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    suite_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("test_suites.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    signature: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    priority: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    generation_source: Mapped[str] = mapped_column(String(32), nullable=False, default="llm")
    requirement_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    page_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    element_references_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    preconditions_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    expected_results_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    evidence_sources_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    risk_level: Mapped[str] = mapped_column(String(32), nullable=False, default="low", index=True)
    risk_reasons_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    approval_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    needs_clarification: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    clarification_notes_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    assumptions_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    cleanup_requirements_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    test_data_refs_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    test_plan: Mapped["TestPlan"] = relationship(back_populates="test_cases")
    suite: Mapped["TestSuite | None"] = relationship(back_populates="test_cases")
    steps: Mapped[list["TestStep"]] = relationship(
        back_populates="test_case",
        cascade="all, delete-orphan",
        order_by="TestStep.step_order",
    )
    assertions: Mapped[list["TestAssertion"]] = relationship(
        back_populates="test_case",
        cascade="all, delete-orphan",
        order_by="TestAssertion.assertion_order",
    )


class TestStep(Base):
    """Ordered browser action step belonging to a TestCase."""

    __tablename__ = "test_steps"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_case_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    locator_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    target_element_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    target_page_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    input_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    test_data_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attribute: Mapped[str | None] = mapped_column(String(128), nullable=True)
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    scroll_x: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scroll_y: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wait_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    timeout_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_future_capability: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    test_case: Mapped["TestCase"] = relationship(back_populates="steps")


class TestAssertion(Base):
    """Deterministic assertion attached to a TestCase."""

    __tablename__ = "test_assertions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_case_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    assertion_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    assertion_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_element_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    locator_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    expected_value_json: Mapped[Any] = mapped_column(JSON, nullable=True)
    match_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="contains")
    supported_by_current_engine: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    requires_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    evidence_source: Mapped[str] = mapped_column(String(512), nullable=False)

    test_case: Mapped["TestCase"] = relationship(back_populates="assertions")


class RequirementReference(Base):
    """Analyzed requirement item extracted from user input and linked to test cases."""

    __tablename__ = "requirement_references"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    req_key: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="functional")
    target_scope: Mapped[str] = mapped_column(String(64), nullable=False, default="workflow")
    explicit_expectations_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    inferred_assumptions_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    missing_expectations_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    ambiguities_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    needs_clarification: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    test_plan: Mapped["TestPlan"] = relationship(back_populates="requirement_references")


class ApprovalRecord(Base):
    """Audit trail of human review and approval decisions on plans and test cases."""

    __tablename__ = "approval_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str] = mapped_column(String(32), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    reviewer: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan_version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    test_plan: Mapped["TestPlan"] = relationship(back_populates="approval_records")


class PlanValidationResult(Base):
    """Persisted deterministic validation summary for a TestPlan."""

    __tablename__ = "plan_validation_results"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    errors_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    warnings_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    checked_rules_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    validated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    test_plan: Mapped["TestPlan"] = relationship(back_populates="validation_results")


class PlanCoverageReport(Base):
    """Persisted planned-coverage metrics distinguishing planned vs executed coverage."""

    __tablename__ = "plan_coverage_reports"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    coverage_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    calculated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    test_plan: Mapped["TestPlan"] = relationship(back_populates="coverage_reports")


class LLMUsageMetric(Base):
    """Token, latency, and cache telemetry recorded per LLM call."""

    __tablename__ = "llm_usage_metrics"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    test_plan_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    test_plan: Mapped["TestPlan"] = relationship(back_populates="llm_usage_metrics")
