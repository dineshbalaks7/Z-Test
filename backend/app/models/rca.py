"""SQLAlchemy ORM models for Module 10 AI-Powered Root Cause Analysis."""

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


class RCAAnalysisRequest(Base):
    """Auditable request record triggering bounded RCA for an execution failure."""

    __tablename__ = "rca_analysis_requests"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    trigger_source: Mapped[str] = mapped_column(String(32), nullable=False, default="langgraph")
    allow_llm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    force_reanalyze: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class FailureContextRecord(Base):
    """Compact redacted context built from Module 5-9 evidence without duplicating binary artifacts."""

    __tablename__ = "rca_failure_contexts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    context_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    valid_evidence_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    context_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class RootCauseAnalysis(Base):
    """Immutable versioned root cause analysis outcome anchored to validated evidence."""

    __tablename__ = "rca_analyses"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    request_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("rca_analysis_requests.id", ondelete="SET NULL"),
        nullable=True,
    )
    failure_context_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("rca_failure_contexts.id", ondelete="SET NULL"),
        nullable=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    application_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)

    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed", index=True)
    analysis_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="deterministic")
    eligible_for_defect_draft: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    original_test_outcome: Mapped[str] = mapped_column(String(32), nullable=False)

    failure_categories_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    observed_layers_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    suspected_layers_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    observed_facts_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    suspected_causes_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    verified_causes_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    rule_findings_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    contradictory_evidence_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    missing_evidence_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    known_limitations_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    evidence_strength: Mapped[str] = mapped_column(String(32), nullable=False, default="insufficient", index=True)
    validation_report_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    investigation_recommendations_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )

    failure_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    llm_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    llm_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    review_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_review", index=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    hypotheses: Mapped[list["RCAHypothesis"]] = relationship(
        back_populates="analysis",
        cascade="all, delete-orphan",
        order_by="RCAHypothesis.rank_order",
    )
    evidence_associations: Mapped[list["RCAEvidenceAssociation"]] = relationship(
        back_populates="analysis",
        cascade="all, delete-orphan",
    )
    severity_recommendation: Mapped["SeverityRecommendation | None"] = relationship(
        back_populates="analysis",
        cascade="all, delete-orphan",
        uselist=False,
    )
    defect_draft: Mapped["DefectDraft | None"] = relationship(
        back_populates="analysis",
        cascade="all, delete-orphan",
        uselist=False,
    )


class RCAHypothesis(Base):
    """Individual competing root cause hypothesis tied to evidence and missing gaps."""

    __tablename__ = "rca_hypotheses"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    analysis_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("rca_analyses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    hypothesis_id: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    suspected_failure_layer: Mapped[str] = mapped_column(String(48), nullable=False)
    supporting_evidence_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    contradicting_evidence_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    missing_evidence_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    evidence_strength: Mapped[str] = mapped_column(String(32), nullable=False, default="weak")
    recommended_verification_steps_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    origin: Mapped[str] = mapped_column(String(32), nullable=False, default="deterministic")
    validated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    rank_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    analysis: Mapped["RootCauseAnalysis"] = relationship(back_populates="hypotheses")


class RCAEvidenceAssociation(Base):
    """Explicit link between an RCA conclusion and a validated Module 9/6 evidence item."""

    __tablename__ = "rca_evidence_associations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    analysis_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("rca_analyses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    evidence_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    evidence_kind: Mapped[str] = mapped_column(String(48), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="supporting")
    validated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)

    analysis: Mapped["RootCauseAnalysis"] = relationship(back_populates="evidence_associations")


class SeverityRecommendation(Base):
    """Suggested defect severity & priority plus audit fields for human overrides."""

    __tablename__ = "rca_severity_recommendations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    analysis_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("rca_analyses.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    suggested_severity: Mapped[str] = mapped_column(String(32), nullable=False)
    suggested_priority: Mapped[str] = mapped_column(String(32), nullable=False)
    is_provisional: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    factors_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    override_severity: Mapped[str | None] = mapped_column(String(32), nullable=True)
    override_priority: Mapped[str | None] = mapped_column(String(32), nullable=True)
    overridden_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    override_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    overridden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    analysis: Mapped["RootCauseAnalysis"] = relationship(back_populates="severity_recommendation")


class DefectDraft(Base):
    """Structured defect draft awaiting Module 11 verification (`pending_reproduction`)."""

    __tablename__ = "rca_defect_drafts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    analysis_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("rca_analyses.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    execution_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    test_case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    test_plan_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    dataset_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)

    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    affected_functionality: Mapped[str] = mapped_column(String(256), nullable=False)
    environment: Mapped[str] = mapped_column(String(64), nullable=False, default="testing")
    application_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_behaviour: Mapped[str] = mapped_column(Text, nullable=False)
    actual_behaviour: Mapped[str] = mapped_column(Text, nullable=False)
    observed_execution_steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    reproduction_steps: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    failure_categories: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    suspected_failure_layers: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    suggested_severity: Mapped[str] = mapped_column(String(32), nullable=False)
    suggested_priority: Mapped[str] = mapped_column(String(32), nullable=False)
    observed_facts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    root_cause_hypotheses: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    investigation_recommendations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    evidence_references: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    known_limitations: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    failure_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    reproduction_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending_reproduction", index=True
    )
    review_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_review", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    analysis: Mapped["RootCauseAnalysis"] = relationship(back_populates="defect_draft")


class FailureFingerprintRecord(Base):
    """Canonical failure signature persisted for duplicate detection and regression tracking."""

    __tablename__ = "rca_failure_fingerprints"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    fingerprint_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    environment: Mapped[str] = mapped_column(String(64), nullable=False)
    application_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    http_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    normalised_endpoint: Mapped[str | None] = mapped_column(String(512), nullable=True, index=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failure_category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    assertion_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    requirement_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    normalised_error_signature: Mapped[str] = mapped_column(String(512), nullable=False)
    test_intent: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class PotentialDuplicateDefect(Base):
    """Potential duplicate relationship between defect drafts (never auto-merged without approval)."""

    __tablename__ = "rca_potential_duplicates"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    source_defect_draft_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("rca_defect_drafts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    candidate_defect_draft_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("rca_defect_drafts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    match_type: Mapped[str] = mapped_column(String(64), nullable=False)
    similarity_score: Mapped[float] = mapped_column(Float, nullable=False)
    reasons_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="potential_duplicate")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class RCACacheEntry(Base):
    """Application-scoped versioned RCA cache keyed by failure, evidence, app version, rule, and prompt versions."""

    __tablename__ = "rca_cache_entries"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    application_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    evidence_context_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    rule_engine_version: Mapped[str] = mapped_column(String(32), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    llm_model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    cached_payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class RCAReviewHistory(Base):
    """Immutable audit log of human reviews, root cause verifications, and severity overrides."""

    __tablename__ = "rca_review_history"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    analysis_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("rca_analyses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    reviewer: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class RCALLMUsageMetric(Base):
    """Token consumption, provider, and latency telemetry recorded for bounded RCA LLM calls."""

    __tablename__ = "rca_llm_usage_metrics"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    analysis_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("rca_analyses.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
