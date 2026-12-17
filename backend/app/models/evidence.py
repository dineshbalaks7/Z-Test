"""SQLAlchemy ORM models for Module 9 Intelligent Evidence Collection."""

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


class EvidenceSession(Base):
    """Evidence capture session bound to a single test execution."""

    __tablename__ = "evidence_sessions"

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
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    browser_session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dataset_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    video_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    trace_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    screenshot_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="failures_and_healing")
    capture_network_bodies: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    retention_policy: Mapped[str] = mapped_column(String(32), nullable=False, default="standard")

    total_artifacts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_storage_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quota_breached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    artifacts: Mapped[list["EvidenceArtifact"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
    )


class EvidenceArtifact(Base):
    """Metadata and integrity record for a binary/JSON file stored inside storage root."""

    __tablename__ = "evidence_artifacts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("evidence_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    test_case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    step_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    assertion_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    healing_attempt_id: Mapped[str | None] = mapped_column(String(32), nullable=True)

    artifact_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    trigger_reason: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    relative_path: Mapped[str] = mapped_column(String(512), nullable=False)
    filename: Mapped[str] = mapped_column(String(256), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    redacted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    masked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sensitivity_level: Mapped[str] = mapped_column(String(32), nullable=False, default="standard", index=True)
    retention_status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    session: Mapped["EvidenceSession"] = relationship(back_populates="artifacts")


class EvidenceRecord(Base):
    """Structured compact DOM, assertion, healing, redaction, or filter evidence record."""

    __tablename__ = "evidence_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("evidence_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    test_case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    step_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    assertion_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    healing_attempt_id: Mapped[str | None] = mapped_column(String(32), nullable=True)

    record_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    redaction_applied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    redaction_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class CollectedNetworkEvent(Base):
    """Persisted sanitised network telemetry record correlated to test step/case boundaries."""

    __tablename__ = "collected_network_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("evidence_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    test_case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    step_order: Mapped[int | None] = mapped_column(Integer, nullable=True)

    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    sanitised_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    endpoint_path: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    status_category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    expected_error: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_background_polling: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    redirect_from_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    redirect_to_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    page_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_body_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sequence_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class CollectedConsoleEvent(Base):
    """Persisted deduplicated console/pageerror event with occurrence counts."""

    __tablename__ = "collected_console_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("evidence_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    test_case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    step_order: Mapped[int | None] = mapped_column(Integer, nullable=True)

    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    line_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    sequence_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ExecutionTimelineEvent(Base):
    """Chronological execution timeline entry ordered by UTC timestamp and monotonic sequence ID."""

    __tablename__ = "execution_timeline_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("evidence_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    test_case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    step_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    assertion_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    healing_attempt_id: Mapped[str | None] = mapped_column(String(32), nullable=True)

    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="info", index=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    association_type: Mapped[str] = mapped_column(String(32), nullable=False, default="direct")
    timestamp_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    monotonic_ns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sequence_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class EvidenceCorrelationLink(Base):
    """Explicit correlation edge distinguishing direct ID/boundary matches from temporal inferences."""

    __tablename__ = "evidence_correlation_links"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("evidence_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)

    source_kind: Mapped[str] = mapped_column(String(48), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_kind: Mapped[str] = mapped_column(String(48), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    confidence_label: Mapped[str] = mapped_column(String(32), nullable=False, default="deterministic")
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class EvidenceBundleRecord(Base):
    """Self-contained evidence bundle manifest, Module 10 RCA payload, and optional ZIP reference."""

    __tablename__ = "evidence_bundle_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("evidence_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    test_case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    bundle_scope: Mapped[str] = mapped_column(String(32), nullable=False, default="execution")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="complete")
    include_restricted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    rca_context_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    zip_artifact_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    total_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class EvidenceCollectionError(Base):
    """Non-fatal collection errors stored separately so test verdicts remain uncorrupted."""

    __tablename__ = "evidence_collection_errors"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("evidence_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    collector_name: Mapped[str] = mapped_column(String(64), nullable=False)
    test_case_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    step_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    non_fatal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class EvidenceRetentionRecord(Base):
    """Audit trail of retention cleanup decisions, quota enforcement, and active-run skips."""

    __tablename__ = "evidence_retention_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    evidence_session_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    execution_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    policy_action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    artifact_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    artifact_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    bytes_reclaimed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="applied")
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
