"""Pydantic schemas for Module 9 Intelligent Evidence Collection, Correlation, Timeline, Bundles, and Retention."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EvidenceSessionStatus = Literal["active", "finalizing", "completed", "partial", "failed", "cancelled"]
ArtifactType = Literal["screenshot", "video", "trace", "dom_snapshot", "bundle_zip"]
SensitivityLevel = Literal["standard", "sensitive", "restricted"]
RetentionStatus = Literal["active", "retained_failure", "expired", "deleted"]
CorrelationType = Literal["direct_id", "step_boundary", "redirect_chain", "inferred_temporal", "unassigned"]
TimelineSeverity = Literal["debug", "info", "warning", "error", "critical"]


class EvidenceSessionPolicy(BaseModel):
    """Runtime evidence capture policy resolved from config and execution options."""

    enabled: bool = True
    screenshot_mode: Literal["failures_and_healing", "all_steps", "failures_only", "none"] = "failures_and_healing"
    screenshot_format: Literal["png", "jpeg"] = "png"
    full_page_on_failure: bool = True
    mask_sensitive_elements: bool = True
    video_enabled: bool = False
    video_retain_on_pass: bool = False
    video_width: int = 1280
    video_height: int = 720
    trace_enabled: bool = False
    trace_screenshots: bool = True
    trace_snapshots: bool = True
    trace_sources: bool = False
    capture_network_bodies: bool = False
    capture_console_info: bool = True
    include_raw_html: bool = False


class EvidenceSessionSchema(BaseModel):
    """Public summary of an evidence collection session."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    execution_id: str
    application_id: str
    owner_id: str
    browser_session_id: str | None = None
    dataset_version_id: str | None = None
    status: str
    video_enabled: bool
    trace_enabled: bool
    screenshot_mode: str
    capture_network_bodies: bool
    retention_policy: str
    total_artifacts: int
    total_storage_bytes: int
    quota_breached: bool
    error_count: int
    started_at: datetime
    completed_at: datetime | None = None
    created_at: datetime


class EvidenceArtifactSchema(BaseModel):
    """Metadata describing a stored evidence artifact (never exposing raw server absolute paths)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str
    execution_id: str
    application_id: str
    test_case_id: str | None = None
    step_order: int | None = None
    assertion_id: str | None = None
    healing_attempt_id: str | None = None
    artifact_type: str
    trigger_reason: str
    filename: str
    mime_type: str
    size_bytes: int
    sha256_checksum: str
    redacted: bool
    masked: bool
    sensitivity_level: str
    retention_status: str
    expires_at: datetime | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class EvidenceRecordSchema(BaseModel):
    """Structured snapshot/assertion/healing/redaction/filter record."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str
    execution_id: str
    application_id: str
    test_case_id: str | None = None
    step_order: int | None = None
    assertion_id: str | None = None
    healing_attempt_id: str | None = None
    record_type: str
    redaction_applied: bool
    redaction_note: str | None = None
    summary_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class CollectedNetworkEventSchema(BaseModel):
    """Sanitised network telemetry record captured during execution."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str
    execution_id: str
    test_case_id: str | None = None
    step_order: int | None = None
    request_id: str | None = None
    method: str
    sanitised_url: str
    endpoint_path: str
    resource_type: str
    status_code: int | None = None
    status_category: str
    expected_error: bool
    is_background_polling: bool
    redirect_from_url: str | None = None
    redirect_to_url: str | None = None
    page_url: str | None = None
    duration_ms: float | None = None
    failure_reason: str | None = None
    response_body_preview: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    sequence_id: int | None = None
    timestamp: datetime


class CollectedConsoleEventSchema(BaseModel):
    """Deduplicated, sanitised console / JS error record."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str
    execution_id: str
    test_case_id: str | None = None
    step_order: int | None = None
    event_type: str
    message: str
    source: str | None = None
    line_number: int | None = None
    page_url: str | None = None
    occurrence_count: int
    first_seen_at: datetime
    last_seen_at: datetime
    sequence_id: int | None = None


class ExecutionTimelineEventSchema(BaseModel):
    """Chronological execution timeline entry ordered by UTC timestamp and monotonic sequence ID."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str
    execution_id: str
    test_case_id: str | None = None
    step_order: int | None = None
    assertion_id: str | None = None
    healing_attempt_id: str | None = None
    event_type: str
    severity: str
    summary: str
    association_type: str
    timestamp_utc: datetime
    monotonic_ns: int
    sequence_id: int
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class EvidenceCorrelationLinkSchema(BaseModel):
    """Deterministic or inferred temporal correlation between execution and telemetry objects."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str
    execution_id: str
    source_kind: str
    source_id: str
    target_kind: str
    target_id: str
    correlation_type: str
    confidence_label: str
    reason: str
    created_at: datetime


class EvidenceCollectionErrorSchema(BaseModel):
    """Non-fatal or fatal collector error tracked separately from test pass/fail verdicts."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str
    execution_id: str
    collector_name: str
    test_case_id: str | None = None
    step_order: int | None = None
    error_code: str
    message: str
    non_fatal: bool
    created_at: datetime


class EvidenceRetentionRecordSchema(BaseModel):
    """Audit trail for retention policies, fail-only cleanups, and quota rejections."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str | None = None
    execution_id: str
    policy_action: str
    artifact_id: str | None = None
    artifact_type: str | None = None
    bytes_reclaimed: int
    status: str
    reason: str
    executed_at: datetime


class RedactionSummary(BaseModel):
    """Report of deterministic redactions applied (explicitly acknowledging limits)."""

    applied: bool
    fields_redacted_count: int = 0
    pattern_matches_masked: int = 0
    note: str = (
        "Heuristic secret/PII patterns and sensitive fields were masked; video and trace ZIPs "
        "remain restricted because masking cannot guarantee redaction inside recorded streams."
    )


class FilterDecision(BaseModel):
    """Logged deterministic evidence filtering decision preserving excluded counts."""

    filter_name: str
    included_count: int
    excluded_count: int
    preserved_contradictory_count: int = 0
    reason: str


class RCAContextPreparation(BaseModel):
    """
    Structured, compact, redacted evidence package prepared for Module 10 AI Root Cause Analysis.

    Contains NO LLM inference itself; purely factual evidence, explicit missing-data markers,
    and preserved contradictory evidence.
    """

    execution_id: str
    application_id: str
    test_case_id: str | None = None
    dataset_version_id: str | None = None
    evidence_completeness: Literal["complete", "partial", "empty"] = "complete"
    missing_evidence_notes: list[str] = Field(default_factory=list)
    failed_steps: list[dict[str, Any]] = Field(default_factory=list)
    failed_assertions: list[dict[str, Any]] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    healing_attempts: list[dict[str, Any]] = Field(default_factory=list)
    unexpected_http_errors: list[dict[str, Any]] = Field(default_factory=list)
    expected_http_errors: list[dict[str, Any]] = Field(default_factory=list)
    transport_or_incomplete_requests: list[dict[str, Any]] = Field(default_factory=list)
    console_errors_and_exceptions: list[dict[str, Any]] = Field(default_factory=list)
    dom_failure_snapshots: list[dict[str, Any]] = Field(default_factory=list)
    screenshot_artifact_ids: list[str] = Field(default_factory=list)
    timeline_excerpt: list[dict[str, Any]] = Field(default_factory=list)
    redaction_summary: RedactionSummary = Field(default_factory=RedactionSummary)
    token_budget_char_estimate: int = 0


class EvidenceBundleSchema(BaseModel):
    """Stored evidence bundle metadata and RCA-ready manifest."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    evidence_session_id: str
    execution_id: str
    application_id: str
    test_case_id: str | None = None
    bundle_scope: str
    status: str
    include_restricted: bool
    manifest_json: dict[str, Any] = Field(default_factory=dict)
    rca_context_json: dict[str, Any] = Field(default_factory=dict)
    zip_artifact_id: str | None = None
    total_items: int
    total_size_bytes: int
    created_at: datetime


class EvidenceMetricsSchema(BaseModel):
    """Zero-denominator-safe observability metrics for evidence collection."""

    execution_id: str | None = None
    total_sessions: int = 0
    total_test_cases_evaluated: int = 0
    cases_with_failure_or_error: int = 0
    failure_cases_with_screenshot: int = 0
    failure_screenshot_coverage_rate: float = 0.0
    total_artifacts: int = 0
    total_storage_bytes: int = 0
    screenshot_count: int = 0
    video_count: int = 0
    trace_count: int = 0
    dom_snapshot_count: int = 0
    network_event_count: int = 0
    unexpected_http_error_count: int = 0
    console_error_count: int = 0
    timeline_event_count: int = 0
    collection_error_count: int = 0
    collection_error_rate: float = 0.0
    quota_breached_sessions: int = 0
    metric_formulas: dict[str, str] = Field(default_factory=dict)


class CreateEvidenceBundleRequest(BaseModel):
    """Request to build and optionally export an evidence bundle ZIP."""

    test_case_id: str | None = None
    include_restricted: bool = False
    export_zip: bool = True


class RunRetentionRequest(BaseModel):
    """Request to run retention policy cleanup for expired or redundant artifacts."""

    execution_id: str | None = None
    dry_run: bool = False
    force_purge_passed_videos: bool = True
    force_purge_expired: bool = True
