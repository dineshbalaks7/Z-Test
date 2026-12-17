"""Strict, flat JSON-schema-friendly Pydantic models sent to ChatGroq structured output."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LLMAnalyzedRequirement(BaseModel):
    """Structured interpretation of a single user requirement item."""

    model_config = ConfigDict(extra="forbid")

    req_id: str
    category: Literal[
        "positive",
        "negative",
        "boundary",
        "navigation",
        "functional",
        "workflow",
        "regression",
    ]
    target_scope: Literal["page", "form", "module", "workflow", "regression"]
    target_page_ids: list[str] = Field(default_factory=list)
    explicit_expectations: list[str] = Field(default_factory=list)
    inferred_assumptions: list[str] = Field(default_factory=list)
    missing_expectations: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    needs_clarification: bool = False


class LLMRequirementAnalysisOutput(BaseModel):
    """Structured output returned by requirement analysis LLM step."""

    model_config = ConfigDict(extra="forbid")

    requirements: list[LLMAnalyzedRequirement] = Field(default_factory=list)


class LLMGeneratedStep(BaseModel):
    """Flat, json_schema-compatible representation of one browser action step."""

    model_config = ConfigDict(extra="forbid")

    action: Literal[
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
    description: str
    target_page_id: str | None = None
    target_element_key: str | None = None
    locator_strategy: Literal[
        "test_id",
        "role",
        "label",
        "placeholder",
        "text",
        "css",
    ] | None = None
    locator_value: str | None = None
    locator_role: str | None = None
    locator_name: str | None = None
    input_value: str | None = None
    test_data_ref: str | None = None
    key: str | None = None
    attribute: str | None = None
    url: str | None = None


class LLMGeneratedAssertion(BaseModel):
    """Flat, json_schema-compatible assertion output."""

    model_config = ConfigDict(extra="forbid")

    assertion_type: Literal[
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
    target_page_id: str | None = None
    target_element_key: str | None = None
    expected_value: str | None = None
    match_mode: Literal["exact", "contains", "regex", "status_code"] = "contains"
    evidence_source: str


class LLMGeneratedTestCase(BaseModel):
    """Structured test case returned by the LLM test planning step."""

    model_config = ConfigDict(extra="forbid")

    title: str
    description: str
    category: Literal[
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
    priority: Literal["critical", "high", "medium", "low"] = "medium"
    suite_name: str = "Functional"
    requirement_ids: list[str] = Field(default_factory=list)
    page_ids: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    steps: list[LLMGeneratedStep] = Field(default_factory=list)
    expected_results: list[str] = Field(default_factory=list)
    assertions: list[LLMGeneratedAssertion] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification_notes: list[str] = Field(default_factory=list)
    cleanup_requirements: list[str] = Field(default_factory=list)


class LLMTestPlanBatchOutput(BaseModel):
    """Structured batch of generated test cases returned by Groq/Mock LLM."""

    model_config = ConfigDict(extra="forbid")

    test_cases: list[LLMGeneratedTestCase] = Field(default_factory=list)
