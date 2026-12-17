"""SQLAlchemy ORM models for Module 8 self-healing attempts, candidates, memory, overrides, and approvals."""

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


class HealingAttempt(Base):
    """Traceable record of one bounded self-healing attempt for a failed test step."""

    __tablename__ = "healing_attempts"
    __table_args__ = (
        UniqueConstraint("execution_id", "idempotency_key", name="uq_healing_attempt_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    test_plan_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    approved_version_id: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    test_case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)

    failure_category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    healing_level: Mapped[str] = mapped_column(String(64), nullable=False, default="none")
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False)
    decision_category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="attempted", index=True)

    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    llm_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    llm_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_tokens_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_recommendation_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    memory_mapping_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    original_locator_key: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    original_locator_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    proposed_locator_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    original_fingerprint_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    selected_fingerprint_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_required")
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    candidates: Mapped[list["HealingCandidateRecord"]] = relationship(
        back_populates="attempt",
        cascade="all, delete-orphan",
        order_by="HealingCandidateRecord.rank",
    )
    approvals: Mapped[list["HealingApprovalRecord"]] = relationship(
        back_populates="attempt",
        cascade="all, delete-orphan",
    )


class HealingCandidateRecord(Base):
    """Persisted candidate evaluation and similarity score breakdown for auditability."""

    __tablename__ = "healing_candidates"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    healing_attempt_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("healing_attempts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    candidate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    weighted_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    hard_gate_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    unique_on_page: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_compatible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    proposed_locator_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    fingerprint_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    score_breakdown_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    rejection_reasons_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    attempt: Mapped["HealingAttempt"] = relationship(back_populates="candidates")


class VerifiedHealingMapping(Base):
    """Application-scoped persistent healing memory promoted ONLY after assertion verification."""

    __tablename__ = "verified_healing_mappings"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    discovery_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    page_fingerprint: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    page_url_path: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    action_intent: Mapped[str] = mapped_column(String(64), nullable=False)
    original_locator_key: Mapped[str] = mapped_column(String(256), nullable=False, index=True)

    original_locator_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    replacement_locator_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    original_fingerprint_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    replacement_fingerprint_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )

    recovery_strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    score_breakdown_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    llm_recommendation_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    approval_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_result: Mapped[str] = mapped_column(String(64), nullable=False, default="verified")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    invalidation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    successful_reuse_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_reuse_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class ExecutionLocatorOverride(Base):
    """Temporary execution-scoped locator override keeping immutable approved plans untouched."""

    __tablename__ = "execution_locator_overrides"
    __table_args__ = (
        UniqueConstraint(
            "execution_id",
            "test_case_id",
            "step_order",
            name="uq_exec_locator_override_step",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    healing_attempt_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("healing_attempts.id", ondelete="CASCADE"),
        nullable=False,
    )
    approved_version_id: Mapped[str] = mapped_column(String(32), nullable=False)
    test_case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    original_locator_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    override_locator_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class HealingApprovalRecord(Base):
    """Human review / approval audit record for proposed self-healing locator replacements."""

    __tablename__ = "healing_approval_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    healing_attempt_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("healing_attempts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    decision_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    attempt: Mapped["HealingAttempt"] = relationship(back_populates="approvals")
