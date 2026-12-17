"""Strict Pydantic schemas for Module 8 AI-powered self-healing, fingerprinting, similarity, memory, and metrics."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.browser import LocatorSpec

HealingDecisionCategory = Literal[
    "auto_eligible",
    "additional_validation_required",
    "llm_recommendation_required",
    "human_review_required",
    "candidate_rejected",
]

HealingLevel = Literal[
    "level1_memory",
    "level1_alternative_locator",
    "level1_deterministic",
    "level2_similarity",
    "level3_llm_assisted",
    "none",
]

HealingStatus = Literal[
    "attempted",
    "healed_pending_verification",
    "verified_healed",
    "awaiting_approval",
    "rejected",
    "failed",
    "inconclusive",
    "blocked",
    "not_recoverable",
]

MappingStatus = Literal["active", "invalidated", "superseded"]


class ElementFingerprint(BaseModel):
    """Identity metadata of an element excluding unstable XPath/coordinates and sensitive values."""

    model_config = ConfigDict(extra="forbid")

    element_id: str | None = None
    html_tag: str | None = None
    semantic_role: str | None = None
    accessible_name: str | None = None
    visible_text: str | None = None
    associated_label: str | None = None
    placeholder: str | None = None
    html_id: str | None = None
    test_id: str | None = None
    input_type: str | None = None
    stable_attributes: dict[str, str] = Field(default_factory=dict)
    form_context: str | None = None
    parent_container: str | None = None
    nearby_headings: list[str] = Field(default_factory=list)
    page_id: str | None = None
    page_url: str | None = None
    frame_context: str | None = "main"
    original_action_intent: str | None = None
    locator_candidates: list[dict[str, Any]] = Field(default_factory=list)
    is_sensitive: bool = False


class SimilarityScoreBreakdown(BaseModel):
    """Transparent deterministic multi-feature similarity score breakdown (heuristic, not probability)."""

    model_config = ConfigDict(extra="forbid")

    accessible_name_score: float | None = Field(default=None, ge=0.0, le=1.0)
    visible_text_score: float | None = Field(default=None, ge=0.0, le=1.0)
    label_score: float | None = Field(default=None, ge=0.0, le=1.0)
    role_compatibility_score: float | None = Field(default=None, ge=0.0, le=1.0)
    input_type_compatibility_score: float | None = Field(default=None, ge=0.0, le=1.0)
    form_context_score: float | None = Field(default=None, ge=0.0, le=1.0)
    nearby_heading_score: float | None = Field(default=None, ge=0.0, le=1.0)
    stable_attribute_score: float | None = Field(default=None, ge=0.0, le=1.0)

    weighted_score: float = Field(..., ge=0.0, le=1.0)
    active_feature_weights: dict[str, float] = Field(default_factory=dict)
    missing_features: list[str] = Field(default_factory=list)
    hard_gate_passed: bool = True
    hard_gate_failures: list[str] = Field(default_factory=list)
    score_note: str = "Heuristic similarity score only; not a calibrated probability."


class HealingCandidate(BaseModel):
    """Filtered candidate replacement element with unique locator and score breakdown."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(..., min_length=1, max_length=64)
    fingerprint: ElementFingerprint
    proposed_locator: LocatorSpec
    score_breakdown: SimilarityScoreBreakdown
    rank: int = Field(default=1, ge=1)
    unique_on_page: bool = False
    is_compatible: bool = True
    rejection_reasons: list[str] = Field(default_factory=list)


class LLMCandidateSelectionOutput(BaseModel):
    """Strict Pydantic contract for bounded Level 3 Groq candidate selection."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal[
        "select_candidate",
        "request_clarification",
        "recommend_human_review",
        "abstain",
    ]
    selected_candidate_id: str | None = Field(default=None, max_length=64)
    rationale: str = Field(..., min_length=1, max_length=500)
    risk_flags: list[str] = Field(default_factory=list, max_length=10)


class HealingEvidenceBundle(BaseModel):
    """Captured sanitised evidence for a healing attempt (Module 9 handoff interface)."""

    model_config = ConfigDict(extra="forbid")

    failure_category: str
    error_code: str | None = None
    failure_message: str
    page_url: str | None = None
    page_title: str | None = None
    original_locator: dict[str, Any] = Field(default_factory=dict)
    proposed_locator: dict[str, Any] | None = None
    before_screenshot: dict[str, Any] | None = None
    after_screenshot: dict[str, Any] | None = None
    candidate_count: int = 0
    validation_passed: bool = False
    validation_errors: list[str] = Field(default_factory=list)
    retry_result: dict[str, Any] | None = None
    assertion_verified: bool | None = None


class HealingAttemptSchema(BaseModel):
    """API response schema describing a single self-healing attempt."""

    id: str
    execution_id: str
    application_id: str
    test_plan_id: str
    approved_version_id: str
    test_case_id: str
    step_order: int
    action: str
    owner_id: str
    failure_category: str
    healing_level: HealingLevel
    strategy_name: str
    decision_category: HealingDecisionCategory
    status: HealingStatus
    confidence_score: float | None = None
    score_margin: float | None = None
    llm_used: bool = False
    llm_tokens_used: int = 0
    llm_recommendation: dict[str, Any] | None = None
    original_locator: dict[str, Any] = Field(default_factory=dict)
    proposed_locator: dict[str, Any] | None = None
    original_fingerprint: dict[str, Any] = Field(default_factory=dict)
    selected_fingerprint: dict[str, Any] | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    requires_approval: bool = False
    approval_status: str = "not_required"
    verification_status: str = "pending"
    duration_ms: float = 0.0
    message: str = ""
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class VerifiedHealingMappingSchema(BaseModel):
    """Persisted application-scoped reusable healing mapping."""

    id: str
    application_id: str
    owner_id: str
    discovery_run_id: str | None = None
    page_fingerprint: str | None = None
    page_url_path: str
    action_intent: str
    original_locator_key: str
    original_locator: dict[str, Any] = Field(default_factory=dict)
    replacement_locator: dict[str, Any] = Field(default_factory=dict)
    original_fingerprint: dict[str, Any] = Field(default_factory=dict)
    replacement_fingerprint: dict[str, Any] = Field(default_factory=dict)
    recovery_strategy: str
    score_breakdown: dict[str, Any] = Field(default_factory=dict)
    llm_recommendation: dict[str, Any] | None = None
    approval_reference: str | None = None
    verification_result: str
    status: MappingStatus
    successful_reuse_count: int
    failed_reuse_count: int
    last_verified_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class HealingApprovalRequest(BaseModel):
    """Approve or reject a healing attempt awaiting human review."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    reviewer: str = Field(..., min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)


class HealingMappingInvalidationRequest(BaseModel):
    """Manually invalidate a stale or unsafe healing mapping."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)


class DraftPlanRevisionFromHealingRequest(BaseModel):
    """Create a new unapproved draft TestPlan revision incorporating a verified healing locator."""

    model_config = ConfigDict(extra="forbid")

    healing_attempt_id: str = Field(..., min_length=1, max_length=64)
    owner_id: str = Field(default="default", min_length=1, max_length=128)
    revision_name: str | None = Field(default=None, max_length=200)
    reviewer: str = Field(default="reviewer", min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)


class DraftPlanRevisionResponse(BaseModel):
    """Summary of the newly created draft TestPlan incorporating healed locator(s)."""

    source_plan_id: str
    source_version_number: int
    draft_plan_id: str
    draft_plan_status: str
    updated_test_case_id: str
    updated_step_order: int
    healing_attempt_id: str
    new_locator: dict[str, Any]


class HealingMetricsSchema(BaseModel):
    """Aggregate Module 8 self-healing success, coverage, and safety metrics."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str | None = None
    application_id: str | None = None
    total_automation_failures: int = 0
    recoverable_failures: int = 0
    recovery_attempts: int = 0
    verified_successful_recoveries: int = 0
    failed_recoveries: int = 0
    inconclusive_recoveries: int = 0
    blocked_recoveries: int = 0
    deterministic_recoveries: int = 0
    llm_assisted_recoveries: int = 0
    healing_memory_hits: int = 0
    successful_memory_reuse: int = 0
    incorrect_replacements: int = 0
    average_recovery_duration_ms: float = 0.0
    llm_calls_consumed: int = 0
    tests_passed_with_healing: int = 0
    recovery_success_rate: float = 0.0
    recovery_eligibility_coverage: float = 0.0
    metrics_note: str = (
        "recovery_success_rate = verified_successful_recoveries / recovery_attempts (0.0 when 0 attempts). "
        "Verified healing requires original test assertions to pass and does not prove unasserted behavior."
    )
