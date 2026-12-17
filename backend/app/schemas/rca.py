"""Pydantic schemas for Module 10 AI-Powered Root Cause Analysis, Validation, Fingerprinting, and Defect Drafts."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

FailureCategory = Literal[
    "frontend_failure",
    "backend_api_failure",
    "network_failure",
    "authentication_failure",
    "authorisation_failure",
    "validation_failure",
    "navigation_failure",
    "business_logic_failure",
    "persistence_behaviour_failure",
    "performance_failure",
    "integration_failure",
    "ui_functionality_failure",
    "automation_failure",
    "environment_failure",
    "unknown_failure",
]

FailureLayer = Literal[
    "user_interface",
    "frontend_application_logic",
    "network",
    "backend_api",
    "business_logic",
    "database_or_persistence",
    "external_integration",
    "authentication",
    "authorisation",
    "test_automation_infrastructure",
    "environment",
    "unknown",
]

EvidenceStrength = Literal["strong", "moderate", "weak", "insufficient", "contradictory"]
DefectSeverity = Literal["critical", "high", "medium", "low", "informational"]
DefectPriority = Literal["p1_immediate", "p2_high", "p3_medium", "p4_low", "informational"]
RCAStatus = Literal[
    "pending",
    "completed",
    "deterministic_only",
    "inconclusive",
    "skipped_not_eligible",
    "failed",
]
ReviewStatus = Literal["pending_review", "approved", "overridden", "rejected", "verified"]


class RCAEvidenceItemSchema(BaseModel):
    """Normalised, redacted evidence reference owned by the authorised execution."""

    evidence_id: str
    evidence_kind: Literal[
        "network_event",
        "console_event",
        "artifact",
        "assertion",
        "step",
        "healing_attempt",
        "dom_snapshot",
        "timeline_event",
    ]
    summary: str
    timestamp: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class FailureContextSchema(BaseModel):
    """Compact, redacted failure context constructed strictly from Module 5-9 evidence."""

    application_id: str
    application_version: str | None = None
    environment: str = "testing"
    execution_id: str
    test_case_id: str
    test_case_title: str = ""
    dataset_version_id: str | None = None
    original_test_outcome: str
    original_test_objective: str = ""
    approved_requirement_refs: list[str] = Field(default_factory=list)
    approved_business_importance: str = "medium"
    failed_steps: list[dict[str, Any]] = Field(default_factory=list)
    failed_assertions: list[dict[str, Any]] = Field(default_factory=list)
    expected_result: str = ""
    actual_observed_result: str = ""
    relevant_network_events: list[dict[str, Any]] = Field(default_factory=list)
    expected_http_errors: list[dict[str, Any]] = Field(default_factory=list)
    relevant_console_errors: list[dict[str, Any]] = Field(default_factory=list)
    unrelated_console_count: int = 0
    background_polling_filtered_count: int = 0
    relevant_dom_observations: list[dict[str, Any]] = Field(default_factory=list)
    relevant_timeline: list[dict[str, Any]] = Field(default_factory=list)
    healing_attempts: list[dict[str, Any]] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    evidence_items: dict[str, RCAEvidenceItemSchema] = Field(default_factory=dict)
    valid_evidence_ids: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    known_limitations: list[str] = Field(default_factory=list)
    context_fingerprint: str = ""
    context_char_count: int = 0
    truncated: bool = False


class MatchedRuleResultSchema(BaseModel):
    """Result from a single deterministic RCA detection rule."""

    rule_id: str
    rule_name: str
    matched: bool = True
    failure_categories: list[FailureCategory] = Field(default_factory=list)
    suspected_layers: list[FailureLayer] = Field(default_factory=list)
    observed_location_layer: FailureLayer = "unknown"
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    observed_facts: list[str] = Field(default_factory=list)
    known_limitations: list[str] = Field(default_factory=list)
    summary: str = ""
    requires_llm_disambiguation: bool = False


class ObservedFactSchema(BaseModel):
    """Fact directly observed in verified execution evidence."""

    fact_id: str
    statement: str
    observed_layer: FailureLayer
    evidence_ids: list[str] = Field(default_factory=list)
    verified: bool = True


class InvestigationRecommendationSchema(BaseModel):
    """Actionable next investigation step grounded in observed evidence or explicit hypotheses."""

    title: str
    action_description: str
    target_layer: FailureLayer
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    hypothesis_id: str | None = None


class RootCauseHypothesisSchema(BaseModel):
    """Bounded, falsifiable hypothesis explaining an observed failure."""

    model_config = ConfigDict(from_attributes=True)

    hypothesis_id: str
    description: str
    suspected_failure_layer: FailureLayer
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    evidence_strength: EvidenceStrength = "weak"
    recommended_verification_steps: list[str] = Field(default_factory=list)
    origin: Literal["deterministic", "llm_assisted"] = "deterministic"
    validated: bool = True
    rank_order: int = 1


class LLMObsFactInput(BaseModel):
    """Strict schema for factual observations cited by the LLM."""

    model_config = ConfigDict(extra="forbid")

    statement: str = Field(..., min_length=3, max_length=600)
    evidence_ids: list[str] = Field(default_factory=list)
    observed_layer: FailureLayer = "unknown"
    cited_http_status: int | None = None
    cited_endpoint_path: str | None = None
    cited_event_type: str | None = None


class LLMHypothesisItem(BaseModel):
    """Strict schema for a bounded hypothesis returned by Groq."""

    model_config = ConfigDict(extra="forbid")

    description: str = Field(..., min_length=5, max_length=800)
    suspected_failure_layer: FailureLayer
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    recommended_verification_steps: list[str] = Field(default_factory=list)


class LLMInvestigationRecItem(BaseModel):
    """Strict schema for recommended investigation step returned by Groq."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=3, max_length=200)
    action_description: str = Field(..., min_length=5, max_length=600)
    target_layer: FailureLayer
    supporting_evidence_ids: list[str] = Field(default_factory=list)


class LLMRCAAnalysisOutput(BaseModel):
    """Strict Pydantic structured output expected from the Groq LLM RCA analyser."""

    model_config = ConfigDict(extra="forbid")

    abstain: bool = False
    abstention_reason: str | None = Field(default=None, max_length=500)
    failure_categories: list[FailureCategory] = Field(default_factory=list)
    suspected_layers: list[FailureLayer] = Field(default_factory=list)
    observed_facts: list[LLMObsFactInput] = Field(default_factory=list)
    hypotheses: list[LLMHypothesisItem] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    investigation_recommendations: list[LLMInvestigationRecItem] = Field(default_factory=list)
    uncertainty_notes: list[str] = Field(default_factory=list)


class EvidenceValidationReportSchema(BaseModel):
    """Result of deterministic validation checking every cited ID and structured semantic claim."""

    passed: bool = True
    valid_evidence_ids: list[str] = Field(default_factory=list)
    fabricated_evidence_ids: list[str] = Field(default_factory=list)
    cross_execution_rejected_ids: list[str] = Field(default_factory=list)
    semantic_mismatches: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    downgraded_claims: list[str] = Field(default_factory=list)
    requires_human_review: bool = False


class SeverityRecommendationSchema(BaseModel):
    """Severity and priority recommendation kept separate with human override audit support."""

    model_config = ConfigDict(from_attributes=True)

    id: str | None = None
    analysis_id: str | None = None
    suggested_severity: DefectSeverity
    suggested_priority: DefectPriority
    is_provisional: bool = True
    rationale: str
    factors_json: dict[str, Any] = Field(default_factory=dict)
    override_severity: DefectSeverity | None = None
    override_priority: DefectPriority | None = None
    overridden_by: str | None = None
    override_reason: str | None = None
    overridden_at: datetime | None = None


class DefectDraftSchema(BaseModel):
    """Structured defect draft generated ONLY for eligible application defects (never raw automation errors)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    analysis_id: str
    application_id: str
    execution_id: str
    test_case_id: str
    test_plan_id: str | None = None
    dataset_version_id: str | None = None
    title: str
    description: str
    affected_functionality: str
    environment: str
    application_version: str | None = None
    expected_behaviour: str
    actual_behaviour: str
    observed_execution_steps: list[dict[str, Any]] = Field(default_factory=list)
    reproduction_steps: list[str] = Field(default_factory=list)
    failure_categories: list[str] = Field(default_factory=list)
    suspected_failure_layers: list[str] = Field(default_factory=list)
    suggested_severity: str
    suggested_priority: str
    observed_facts: list[dict[str, Any]] = Field(default_factory=list)
    root_cause_hypotheses: list[dict[str, Any]] = Field(default_factory=list)
    investigation_recommendations: list[dict[str, Any]] = Field(default_factory=list)
    evidence_references: list[str] = Field(default_factory=list)
    known_limitations: list[str] = Field(default_factory=list)
    failure_fingerprint: str
    reproduction_status: str = "pending_reproduction"
    review_status: str = "pending_review"
    created_at: datetime


class DuplicateCandidateSchema(BaseModel):
    """Potential duplicate defect draft with deterministic matching reasons (no auto-merge)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    source_defect_draft_id: str
    candidate_defect_draft_id: str
    match_type: str
    similarity_score: float
    reasons_json: list[str] = Field(default_factory=list)
    status: str = "potential_duplicate"
    created_at: datetime


class RootCauseAnalysisSchema(BaseModel):
    """Complete Module 10 persisted root cause analysis record."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    execution_id: str
    test_case_id: str
    application_id: str
    application_version: str | None = None
    version_number: int = 1
    status: str
    analysis_mode: str
    eligible_for_defect_draft: bool
    original_test_outcome: str
    failure_categories_json: list[str] = Field(default_factory=list)
    observed_layers_json: list[str] = Field(default_factory=list)
    suspected_layers_json: list[str] = Field(default_factory=list)
    observed_facts_json: list[dict[str, Any]] = Field(default_factory=list)
    suspected_causes_json: list[dict[str, Any]] = Field(default_factory=list)
    verified_causes_json: list[dict[str, Any]] = Field(default_factory=list)
    rule_findings_json: list[dict[str, Any]] = Field(default_factory=list)
    contradictory_evidence_json: list[str] = Field(default_factory=list)
    missing_evidence_json: list[str] = Field(default_factory=list)
    known_limitations_json: list[str] = Field(default_factory=list)
    evidence_strength: str
    validation_report_json: dict[str, Any] = Field(default_factory=dict)
    investigation_recommendations_json: list[dict[str, Any]] = Field(default_factory=list)
    failure_fingerprint: str
    cache_hit: bool = False
    llm_used: bool = False
    llm_calls_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    duration_ms: float = 0.0
    review_status: str = "pending_review"
    reviewed_by: str | None = None
    review_comment: str | None = None
    error_message: str | None = None
    created_at: datetime
    hypotheses: list[RootCauseHypothesisSchema] = Field(default_factory=list)
    defect_draft: DefectDraftSchema | None = None
    severity_recommendation: SeverityRecommendationSchema | None = None


class RequestRCAAnalysisRequest(BaseModel):
    """Authorised request to run RCA for failed cases of a test execution."""

    model_config = ConfigDict(extra="forbid")

    test_case_id: str | None = Field(default=None, max_length=64)
    application_version: str | None = Field(default=None, max_length=64)
    allow_llm: bool | None = None
    force_reanalyze: bool = False


class ReanalyzeRCARequest(BaseModel):
    """Request to run a bounded reanalysis creating a new immutable RCA version."""

    model_config = ConfigDict(extra="forbid")

    application_version: str | None = Field(default=None, max_length=64)
    allow_llm: bool | None = None
    bypass_cache: bool = True
    reason: str = Field(default="Authorised reanalysis requested.", min_length=3, max_length=500)


class ReviewSeverityRequest(BaseModel):
    """Human review/override of suggested defect severity & priority."""

    model_config = ConfigDict(extra="forbid")

    severity: DefectSeverity
    priority: DefectPriority | None = None
    reviewer: str = Field(..., min_length=1, max_length=128)
    reason: str = Field(..., min_length=3, max_length=1000)


class ReviewAnalysisRequest(BaseModel):
    """Human review action for RCA findings (approve, reject, verify root cause)."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected", "verified"]
    reviewer: str = Field(..., min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)
    verified_cause_description: str | None = Field(default=None, max_length=800)


class RCAReviewHistorySchema(BaseModel):
    """Immutable audit record of RCA & severity review decisions."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    analysis_id: str
    action: str
    previous_status: str | None = None
    new_status: str
    reviewer: str
    comment: str | None = None
    details_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class RCAMetricsSchema(BaseModel):
    """Zero-denominator-safe metrics across Module 10 RCA analyses."""

    execution_id: str | None = None
    total_eligible_failures: int = 0
    total_completed_analyses: int = 0
    rule_based_analyses: int = 0
    llm_assisted_analyses: int = 0
    inconclusive_analyses: int = 0
    analysis_failures: int = 0
    average_analysis_duration_ms: float = 0.0
    llm_calls_consumed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    invalid_evidence_references: int = 0
    unsupported_claim_count: int = 0
    potential_duplicate_count: int = 0
    human_reviewed_analysis_count: int = 0
    verified_root_cause_count: int = 0
    metric_formulas: dict[str, str] = Field(default_factory=dict)


class RCAEvaluationReportSchema(BaseModel):
    """Ground-truth benchmark accuracy metrics ONLY calculated over labelled test fixtures."""

    total_labelled_cases: int
    category_accuracy: float
    layer_accuracy: float
    evidence_reference_validity_rate: float
    unsupported_claim_rate: float
    appropriate_abstention_rate: float
    duplicate_precision: float
    duplicate_recall: float
    note: str = "Accuracy metrics computed strictly against provided ground-truth fixture labels."
