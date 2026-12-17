"""Strict Pydantic schemas for Module 4 test plans, suites, test cases, steps, assertions, coverage, and approvals."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.browser import LocatorSpec, ScreenshotType

PlanStatus = Literal[
    "draft",
    "generating",
    "validation_failed",
    "pending_review",
    "approved",
    "rejected",
    "failed",
    "cancelled",
]

ApprovalStatus = Literal["pending", "approved", "rejected", "changes_requested"]
RiskLevel = Literal["low", "medium", "high", "restricted"]
PriorityLevel = Literal["critical", "high", "medium", "low"]

TestCaseCategory = Literal[
    "positive",
    "negative",
    "boundary",
    "required_field",
    "format_validation",
    "navigation",
    "functional",
    "workflow",
    "ui_state",
    "error_handling",
    "regression",
]

SupportedStepAction = Literal[
    "navigate",
    "click",
    "fill",
    "clear",
    "select_option",
    "check",
    "uncheck",
    "press_key",
    "read_text",
    "read_attribute",
    "is_visible",
    "is_enabled",
    "wait_for_element",
    "scroll",
    "reload",
    "go_back",
    "get_title",
    "get_url",
    "capture_screenshot",
]

FutureStepAction = Literal[
    "hover",
    "upload_file",
    "drag_and_drop",
    "switch_tab",
]

StepAction = Literal[
    "navigate",
    "click",
    "fill",
    "clear",
    "select_option",
    "check",
    "uncheck",
    "press_key",
    "read_text",
    "read_attribute",
    "is_visible",
    "is_enabled",
    "wait_for_element",
    "scroll",
    "reload",
    "go_back",
    "get_title",
    "get_url",
    "capture_screenshot",
    "hover",
    "upload_file",
    "drag_and_drop",
    "switch_tab",
]

FUTURE_ONLY_ACTIONS: frozenset[str] = frozenset(
    {"hover", "upload_file", "drag_and_drop", "switch_tab"}
)

AssertionType = Literal[
    "visible_text",
    "element_visible",
    "element_hidden",
    "element_enabled",
    "element_disabled",
    "field_valid",
    "field_invalid",
    "expected_url",
    "expected_title",
    "expected_field_value",
    "http_status",
    "record_visible",
]

FUTURE_ASSERTION_TYPES: frozenset[str] = frozenset({"http_status", "record_visible"})


class PreconditionSchema(BaseModel):
    """Explicit precondition required before executing a test case."""

    model_config = ConfigDict(extra="forbid")

    id: str
    description: str
    precondition_type: Literal[
        "unauthenticated",
        "authenticated_test_account",
        "navigation",
        "seed_data",
        "environment",
    ] = "navigation"
    test_data_ref: str | None = None


class TestDataReferenceSchema(BaseModel):
    """Non-sensitive reference to test inputs or secret vault aliases."""

    model_config = ConfigDict(extra="forbid")

    ref_key: str
    data_type: str
    source: Literal["synthetic", "boundary", "test_account_vault", "user_specified"] = "synthetic"
    description: str
    is_sensitive: bool = False


class ElementReferenceSchema(BaseModel):
    """Traceability link back to a Module 3 discovered element or approved user locator."""

    model_config = ConfigDict(extra="forbid")

    page_id: str | None = None
    element_id: str | None = None
    element_key: str | None = None
    label: str | None = None
    locator_used: LocatorSpec
    is_user_provided: bool = False


class AssumptionSchema(BaseModel):
    """Explicit assumption noted where requirements or discovery left ambiguity."""

    model_config = ConfigDict(extra="forbid")

    assumption_id: str
    description: str
    reason: str
    requires_confirmation: bool = True


class RequirementReferenceSchema(BaseModel):
    """Analyzed requirement item extracted from user natural language requirements."""

    model_config = ConfigDict(extra="forbid")

    req_id: str
    raw_text: str
    category: str = "functional"
    target_scope: str = "workflow"
    explicit_expectations: list[str] = Field(default_factory=list)
    inferred_assumptions: list[str] = Field(default_factory=list)
    missing_expectations: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    needs_clarification: bool = False


class TestStepSchema(BaseModel):
    """Strictly validated browser action step compatible with Module 2 actions."""

    model_config = ConfigDict(extra="forbid")

    step_order: int = Field(..., ge=1)
    action: StepAction
    description: str = Field(..., min_length=1, max_length=512)
    locator: LocatorSpec | None = None
    target_element_id: str | None = None
    target_page_id: str | None = None
    input_value: str | None = None
    test_data_ref: str | None = None
    key: str | None = None
    attribute: str | None = None
    url: str | None = None
    scroll_x: int | None = None
    scroll_y: int | None = None
    wait_state: Literal["visible", "attached", "hidden"] | None = None
    screenshot_type: ScreenshotType | None = None
    timeout_ms: int | None = Field(default=None, ge=250, le=120000)
    is_future_capability: bool = False

    @model_validator(mode="after")
    def validate_action_parameters(self) -> "TestStepSchema":
        """Enforce action-specific required fields and flag future-only capabilities."""
        if self.action in FUTURE_ONLY_ACTIONS:
            self.is_future_capability = True

        if self.action == "navigate" and not (self.url or self.target_page_id):
            raise ValueError("Action 'navigate' requires 'url' or 'target_page_id'.")

        if self.action in {
            "click",
            "clear",
            "check",
            "uncheck",
            "read_text",
            "is_visible",
            "is_enabled",
            "wait_for_element",
        } and self.locator is None:
            raise ValueError(f"Action '{self.action}' requires 'locator'.")

        if self.action in {"fill", "select_option"}:
            if self.locator is None:
                raise ValueError(f"Action '{self.action}' requires 'locator'.")
            if self.input_value is None and self.test_data_ref is None:
                raise ValueError(
                    f"Action '{self.action}' requires either 'input_value' or 'test_data_ref'."
                )

        if self.action == "press_key" and not (self.key and self.key.strip()):
            raise ValueError("Action 'press_key' requires 'key'.")

        if self.action == "read_attribute":
            if self.locator is None or not (self.attribute and self.attribute.strip()):
                raise ValueError("Action 'read_attribute' requires 'locator' and 'attribute'.")

        return self


class AssertionSchema(BaseModel):
    """Structured deterministic assertion compatible with future execution modules."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    assertion_type: AssertionType
    target_element_id: str | None = None
    locator: LocatorSpec | None = None
    expected_value: str | int | bool | None = None
    match_mode: Literal["exact", "contains", "regex", "status_code"] = "contains"
    supported_by_current_engine: bool = True
    requires_review: bool = False
    evidence_source: str = Field(..., min_length=1, max_length=512)

    @model_validator(mode="after")
    def check_engine_support(self) -> "AssertionSchema":
        if self.assertion_type in FUTURE_ASSERTION_TYPES:
            self.supported_by_current_engine = False
            self.requires_review = True
        return self


class TestCaseSchema(BaseModel):
    """Complete structured test case generated and validated by Module 4."""

    model_config = ConfigDict(extra="forbid")

    id: str
    signature: str
    title: str = Field(..., min_length=1, max_length=256)
    description: str = ""
    category: TestCaseCategory
    priority: PriorityLevel = "medium"
    suite_name: str = "General"
    generation_source: Literal["deterministic", "llm", "hybrid"] = "llm"
    requirement_ids: list[str] = Field(default_factory=list)
    page_ids: list[str] = Field(default_factory=list)
    element_references: list[ElementReferenceSchema] = Field(default_factory=list)
    preconditions: list[PreconditionSchema] = Field(default_factory=list)
    steps: list[TestStepSchema] = Field(..., min_length=1)
    expected_results: list[str] = Field(default_factory=list)
    assertions: list[AssertionSchema] = Field(default_factory=list)
    evidence_sources: list[str] = Field(default_factory=list)
    risk_level: RiskLevel = "low"
    risk_reasons: list[str] = Field(default_factory=list)
    requires_approval: bool = True
    approval_status: ApprovalStatus = "pending"
    needs_clarification: bool = False
    clarification_notes: list[str] = Field(default_factory=list)
    assumptions: list[AssumptionSchema] = Field(default_factory=list)
    cleanup_requirements: list[str] = Field(default_factory=list)
    test_data_refs: list[TestDataReferenceSchema] = Field(default_factory=list)


class TestSuiteSchema(BaseModel):
    """Logical test suite grouping generated test cases."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    description: str = ""
    category: str = "functional"
    test_case_ids: list[str] = Field(default_factory=list)


class ValidationIssueSchema(BaseModel):
    """Individual deterministic validation error or warning."""

    model_config = ConfigDict(extra="forbid")

    code: str
    severity: Literal["error", "warning"]
    message: str
    test_case_id: str | None = None
    step_order: int | None = None


class PlanValidationResultSchema(BaseModel):
    """Structured deterministic validation report for a test plan."""

    model_config = ConfigDict(extra="forbid")

    is_valid: bool
    errors: list[ValidationIssueSchema] = Field(default_factory=list)
    warnings: list[ValidationIssueSchema] = Field(default_factory=list)
    checked_rules: list[str] = Field(default_factory=list)
    validated_at: datetime


class CoverageSummarySchema(BaseModel):
    """Planned coverage summary distinguishing planned coverage from executed coverage."""

    model_config = ConfigDict(extra="forbid")

    is_executed_coverage: bool = False
    coverage_note: str = (
        "Planned coverage only. Actual executed coverage requires Module 5+ browser test execution."
    )
    total_requirements: int
    covered_requirements: int
    uncovered_requirement_ids: list[str] = Field(default_factory=list)
    total_discovered_pages: int
    covered_page_ids: list[str] = Field(default_factory=list)
    uncovered_page_ids: list[str] = Field(default_factory=list)
    total_discovered_forms: int
    covered_form_ids: list[str] = Field(default_factory=list)
    total_required_fields: int
    covered_required_fields: int
    total_observed_constraints: int
    covered_observed_constraints: int
    uncovered_constraints: list[str] = Field(default_factory=list)
    total_potential_workflows: int
    covered_workflow_ids: list[str] = Field(default_factory=list)
    positive_test_count: int = 0
    negative_test_count: int = 0
    boundary_test_count: int = 0


class LLMUsageMetricSchema(BaseModel):
    """Token and latency metrics recorded for a planning LLM call."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    provider: str
    model_name: str
    purpose: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    cached: bool = False
    created_at: datetime


class ApprovalRecordSchema(BaseModel):
    """Audit record for test case or test plan approval decisions."""

    model_config = ConfigDict(extra="forbid")

    id: str
    target_type: Literal["plan", "test_case"]
    target_id: str
    decision: ApprovalStatus
    reviewer: str
    comment: str | None = None
    plan_version_number: int
    created_at: datetime


class TestPlanVersionSchema(BaseModel):
    """Immutable approved snapshot summary."""

    model_config = ConfigDict(extra="forbid")

    id: str
    version_number: int
    is_immutable: bool
    approved_by: str
    approved_at: datetime
    snapshot: dict[str, Any] = Field(default_factory=dict)


class TestPlanSummarySchema(BaseModel):
    """Status and overview summary for a test plan."""

    id: str
    application_id: str
    discovery_run_id: str
    owner_id: str
    name: str
    status: PlanStatus
    current_version_number: int
    approved_version_number: int | None = None
    test_case_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime


class TestPlanDetailSchema(TestPlanSummarySchema):
    """Complete generated test plan with suites, cases, requirements, validation, coverage, and approvals."""

    requirements_text: str
    requirements: list[RequirementReferenceSchema] = Field(default_factory=list)
    suites: list[TestSuiteSchema] = Field(default_factory=list)
    test_cases: list[TestCaseSchema] = Field(default_factory=list)
    validation: PlanValidationResultSchema | None = None
    coverage: CoverageSummarySchema | None = None
    approvals: list[ApprovalRecordSchema] = Field(default_factory=list)
    versions: list[TestPlanVersionSchema] = Field(default_factory=list)


class StartPlanningRequest(BaseModel):
    """Request body to start test plan generation from a completed discovery run."""

    model_config = ConfigDict(extra="forbid")

    discovery_run_id: str = Field(..., min_length=1, max_length=64)
    requirements_text: str = Field(..., min_length=3, max_length=15000)
    plan_name: str | None = Field(default=None, max_length=256)
    owner_id: str = Field(default="default", min_length=1, max_length=128)
    approved_user_locators: list[LocatorSpec] = Field(default_factory=list)
    target_page_ids: list[str] = Field(default_factory=list)
    target_form_ids: list[str] = Field(default_factory=list)
    target_workflow_ids: list[str] = Field(default_factory=list)
    bypass_cache: bool = False
    use_llm: bool | None = None


class UpdateTestCaseRequest(BaseModel):
    """Request body to edit a draft/pending-review test case before approval."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=256)
    description: str | None = None
    priority: PriorityLevel | None = None
    steps: list[TestStepSchema] | None = Field(default=None, min_length=1)
    expected_results: list[str] | None = None
    assertions: list[AssertionSchema] | None = None
    cleanup_requirements: list[str] | None = None
    remove: bool = False


class PlanApprovalRequest(BaseModel):
    """Request body to approve or reject a test plan."""

    model_config = ConfigDict(extra="forbid")

    reviewer: str = Field(default="reviewer", min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)


class TestCaseApprovalRequest(BaseModel):
    """Request body to approve/reject an individual test case."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected", "changes_requested"] = "approved"
    reviewer: str = Field(default="reviewer", min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)


class RegenerateScenariosRequest(BaseModel):
    """Request body to regenerate selected test cases or requirement scopes."""

    model_config = ConfigDict(extra="forbid")

    test_case_ids: list[str] = Field(default_factory=list)
    additional_instructions: str | None = Field(default=None, max_length=2000)
    reviewer: str = Field(default="reviewer", min_length=1, max_length=128)
