"""Strict Pydantic schemas for Module 7 intelligent test data generation, validation, versioning, and approvals."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SemanticFieldType = Literal[
    "name",
    "email",
    "phone_number",
    "password",
    "username",
    "integer",
    "decimal",
    "currency_amount",
    "date",
    "datetime",
    "address",
    "city",
    "postal_code",
    "url",
    "identifier",
    "boolean",
    "dropdown",
    "free_text",
    "unknown",
]

ConstraintSource = Literal[
    "observed_html",
    "explicit_requirement",
    "approved_business_rule",
    "inferred_heuristic",
    "unknown",
]

GenerationStrategy = Literal[
    "valid",
    "invalid",
    "boundary",
    "equivalence_partition",
    "pairwise",
    "business_rule",
    "mixed",
]

DatasetApprovalStatus = Literal["pending", "approved", "rejected"]
DatasetValidationStatus = Literal["pending", "valid", "invalid", "failed"]
DeliveryChannel = Literal["ui", "api_required"]

BusinessRuleType = Literal[
    "date_before",
    "fields_equal",
    "fields_not_equal",
    "numeric_lte",
    "numeric_lt",
    "conditional_required",
    "compatible_pair",
    "unique_key",
]

RuntimeDataSourceType = Literal[
    "dataset",
    "static",
    "credential_ref",
    "unique_runtime_id",
    "captured_output",
]


class SemanticClassificationResult(BaseModel):
    """Deterministic semantic classification with supporting evidence and confidence."""

    model_config = ConfigDict(extra="forbid")

    field_key: str
    semantic_type: SemanticFieldType
    confidence: float = Field(..., ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)
    is_sensitive: bool = False


class ConstraintConflict(BaseModel):
    """Conflict detected between discovered HTML constraints and explicit requirements or rules."""

    model_config = ConfigDict(extra="forbid")

    field_key: str
    constraint_name: str
    discovered_value: Any = None
    requirement_value: Any = None
    message: str


class FieldConstraintSpec(BaseModel):
    """Normalized constraint model separating observed, explicit, approved, and inferred bounds."""

    model_config = ConfigDict(extra="forbid")

    field_key: str = Field(..., min_length=1, max_length=128)
    label: str | None = None
    field_name: str | None = None
    html_type: str | None = None
    semantic_type: SemanticFieldType = "unknown"
    classification_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    classification_evidence: list[str] = Field(default_factory=list)

    source: ConstraintSource = "observed_html"
    required: bool = False
    is_sensitive: bool = False
    disabled: bool = False

    min_value: str | int | float | None = None
    max_value: str | int | float | None = None
    min_inclusive: bool = True
    max_inclusive: bool = True
    step: str | int | float | None = None
    decimal_places: int | None = Field(default=None, ge=0, le=12)

    min_length: int | None = Field(default=None, ge=0)
    max_length: int | None = Field(default=None, ge=0)
    input_format: str | None = None
    pattern: str | None = None

    options: list[str] = Field(default_factory=list)
    min_date: str | None = None
    max_date: str | None = None
    allowed_values: list[Any] = Field(default_factory=list)
    disallowed_values: list[Any] = Field(default_factory=list)
    depends_on_fields: list[str] = Field(default_factory=list)
    unique_required: bool = False
    notification_target: bool = False
    conflicts: list[ConstraintConflict] = Field(default_factory=list)
    unknown_constraints: list[str] = Field(default_factory=list)


class BusinessRuleSpec(BaseModel):
    """Restricted, typed cross-field business rule (no arbitrary code execution permitted)."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str = Field(..., min_length=1, max_length=64)
    rule_type: BusinessRuleType
    description: str = Field(..., min_length=1, max_length=512)
    source_field: str = Field(..., min_length=1, max_length=128)
    target_field: str | None = Field(default=None, max_length=128)
    threshold: str | int | float | None = None
    trigger_value: Any = None
    allowed_pairs: list[tuple[str, str]] = Field(default_factory=list)
    excluded_pairs: list[tuple[str, str]] = Field(default_factory=list)
    allow_equal: bool = False
    source: Literal["explicit_requirement", "approved_business_rule", "llm_candidate"] = (
        "explicit_requirement"
    )
    approved: bool = True


class BoundaryValueCase(BaseModel):
    """Individual deterministic boundary test value with exact Decimal/date metadata."""

    model_config = ConfigDict(extra="forbid")

    field_key: str
    boundary_position: Literal[
        "below_min",
        "at_min",
        "above_min",
        "below_max",
        "at_max",
        "above_max",
        "single_point",
    ]
    data_type: Literal["integer", "decimal", "length", "date", "datetime"]
    value: Any
    expected_valid: bool
    inclusive_boundary: bool = True
    constraint_ref: str
    delivery_channel: DeliveryChannel = "ui"
    notes: str = ""


class EquivalencePartitionCase(BaseModel):
    """Representative test input mapped to a valid or invalid equivalence partition."""

    model_config = ConfigDict(extra="forbid")

    field_key: str
    partition_id: str
    partition_label: str
    value: Any
    expected_valid: bool
    constraint_ref: str
    delivery_channel: DeliveryChannel = "ui"


class PairwiseCoverageReport(BaseModel):
    """Actual pair-coverage metrics returned by deterministic pairwise generation."""

    model_config = ConfigDict(extra="forbid")

    total_possible_pairs: int
    covered_pairs: int
    uncovered_pairs: int
    excluded_incompatible_pairs: int
    generated_combination_count: int
    complete_coverage_achieved: bool
    limit_applied: int
    notes: list[str] = Field(default_factory=list)


class FieldValidationDetail(BaseModel):
    """Per-field deterministic validation finding for a generated dataset row."""

    model_config = ConfigDict(extra="forbid")

    row_index: int
    field_key: str
    constraint_ref: str
    generated_value: Any
    intended_validity: Literal["valid", "invalid"]
    observed_valid: bool
    validation_errors: list[str] = Field(default_factory=list)
    unsupported_constraints: list[str] = Field(default_factory=list)


class DatasetValidationReport(BaseModel):
    """Aggregate deterministic validation summary before dataset approval."""

    model_config = ConfigDict(extra="forbid")

    is_valid: bool
    total_rows: int
    passed_rows: int
    failed_rows: int
    unintended_violations_count: int = 0
    unsupported_constraints: list[str] = Field(default_factory=list)
    details: list[FieldValidationDetail] = Field(default_factory=list)
    note: str = (
        "Local constraint validation verifies generated data against extracted rules only; "
        "actual application acceptance/rejection must be verified by Module 6 execution."
    )


class RuntimeDataRef(BaseModel):
    """Typed parameter reference resolved deterministically during test execution."""

    model_config = ConfigDict(extra="forbid")

    source_type: RuntimeDataSourceType
    key: str = Field(..., min_length=1, max_length=256)
    dataset_id: str | None = None
    default_value: Any = None
    is_sensitive: bool = False


class DatasetRowSchema(BaseModel):
    """Single immutable or draft generated test data record."""

    model_config = ConfigDict(extra="forbid")

    row_index: int = Field(..., ge=0)
    expected_validity: Literal["valid", "invalid"]
    strategy_tag: str
    values: dict[str, Any] = Field(default_factory=dict)
    intended_violated_constraint: str | None = None
    partition_label: str | None = None
    delivery_channel: DeliveryChannel = "ui"
    expected_outcomes: list[str] = Field(default_factory=list)
    unique_resource_keys: list[str] = Field(default_factory=list)


class DatasetGenerationRequest(BaseModel):
    """API request payload to generate constraint-aware deterministic test datasets."""

    model_config = ConfigDict(extra="forbid")

    application_id: str | None = Field(default=None, max_length=64)
    discovery_run_id: str | None = Field(default=None, max_length=64)
    form_identifier: str | None = Field(default=None, max_length=128)
    test_plan_id: str | None = Field(default=None, max_length=64)
    test_case_id: str | None = Field(default=None, max_length=64)
    owner_id: str = Field(default="default", min_length=1, max_length=128)
    name: str = Field(default="Generated Test Dataset", min_length=1, max_length=200)
    strategy: GenerationStrategy = "mixed"
    locale: str | None = Field(default=None, max_length=32)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    max_rows: int | None = Field(default=None, ge=1, le=200)
    explicit_fields: list[FieldConstraintSpec] = Field(default_factory=list)
    business_rules: list[BusinessRuleSpec] = Field(default_factory=list)
    requirements_text: str | None = Field(default=None, max_length=4000)
    use_llm_for_rules: bool = False
    approved_notification_targets: list[str] = Field(default_factory=list)
    unique_scope_key: str | None = Field(default=None, max_length=64)


class BoundaryGenerationRequest(BaseModel):
    """API request payload to compute deterministic BVA values for constrained fields."""

    model_config = ConfigDict(extra="forbid")

    fields: list[FieldConstraintSpec] = Field(..., min_length=1, max_length=30)
    max_values_per_field: int | None = Field(default=None, ge=1, le=100)


class BoundaryGenerationResponse(BaseModel):
    """Deterministic BVA computation response."""

    cases: list[BoundaryValueCase] = Field(default_factory=list)
    skipped_fields: dict[str, str] = Field(default_factory=dict)


class PairwiseGenerationRequest(BaseModel):
    """API request payload to compute bounded pairwise categorical combinations."""

    model_config = ConfigDict(extra="forbid")

    factors: dict[str, list[Any]] = Field(..., min_length=2)
    required_combinations: list[dict[str, Any]] = Field(default_factory=list)
    excluded_combinations: list[dict[str, Any]] = Field(default_factory=list)
    max_combinations: int | None = Field(default=None, ge=1, le=1000)


class PairwiseGenerationResponse(BaseModel):
    """Bounded pairwise test combinations paired with exact pair coverage metrics."""

    combinations: list[dict[str, Any]] = Field(default_factory=list)
    coverage: PairwiseCoverageReport


class DatasetEditRequest(BaseModel):
    """Request to update rows or metadata on a draft dataset before approval."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    rows: list[DatasetRowSchema] | None = None


class DatasetApprovalRequest(BaseModel):
    """Request to approve or reject a validated dataset."""

    model_config = ConfigDict(extra="forbid")

    reviewer: str = Field(..., min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)


class DatasetCoverageSchema(BaseModel):
    """Constraint, partition, and boundary coverage summary for a generated dataset."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: str
    total_fields: int
    covered_fields: int
    total_constraints: int
    covered_constraints: int
    valid_row_count: int
    invalid_row_count: int
    boundary_row_count: int
    partitions_covered: list[str] = Field(default_factory=list)
    conflicts: list[ConstraintConflict] = Field(default_factory=list)


class TestDatasetVersionSchema(BaseModel):
    """Immutable snapshot metadata for a versioned dataset."""

    id: str
    dataset_id: str
    version_number: int
    is_immutable: bool
    seed: int
    generator_version: str
    constraint_fingerprint: str
    approved_by: str
    approved_at: datetime
    created_at: datetime


class TestDatasetSummarySchema(BaseModel):
    """Compact test dataset summary returned in listings and creation endpoints."""

    id: str
    application_id: str | None = None
    discovery_run_id: str | None = None
    test_plan_id: str | None = None
    test_case_id: str | None = None
    owner_id: str
    name: str
    strategy: GenerationStrategy
    locale: str
    seed: int
    generator_version: str
    current_version_number: int
    approved_version_number: int | None = None
    constraint_fingerprint: str
    validation_status: DatasetValidationStatus
    approval_status: DatasetApprovalStatus
    row_count: int
    llm_calls_used: int = 0
    llm_tokens_used: int = 0
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class TestDatasetDetailSchema(TestDatasetSummarySchema):
    """Full dataset view including extracted constraints, rules, rows, validation, and versions."""

    fields: list[FieldConstraintSpec] = Field(default_factory=list)
    business_rules: list[BusinessRuleSpec] = Field(default_factory=list)
    rows: list[DatasetRowSchema] = Field(default_factory=list)
    validation_report: DatasetValidationReport | None = None
    pairwise_report: PairwiseCoverageReport | None = None
    versions: list[TestDatasetVersionSchema] = Field(default_factory=list)


class DatasetExecutionRefSchema(BaseModel):
    """Execution history reference linking a dataset version/row to an execution."""

    id: str
    dataset_id: str
    dataset_version_id: str | None = None
    execution_id: str
    test_case_id: str
    dataset_row_index: int
    outcome: str
    generated_unique_ids: list[str] = Field(default_factory=list)
    executed_at: datetime
