"""Pydantic schemas for Module 3 website discovery, DOM intelligence, and application maps."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

DiscoveryStatus = Literal[
    "pending",
    "running",
    "completed",
    "partially_completed",
    "failed",
    "cancelled",
]

PageCategory = Literal[
    "login",
    "registration",
    "dashboard",
    "listing",
    "data_entry_form",
    "details",
    "settings",
    "search",
    "reports",
    "error_page",
    "unknown",
]

WorkflowType = Literal[
    "login",
    "search",
    "create_record",
    "edit_record",
    "view_record",
    "filter_records",
    "pagination",
    "navigation",
]


class LocatorCandidate(BaseModel):
    """Ranked deterministic locator candidate compatible with Module 2 LocatorSpec."""

    strategy: Literal["test_id", "role", "label", "placeholder", "text", "css"]
    value: str | None = None
    role: str | None = None
    name: str | None = None
    exact: bool = False
    priority: int = 1


class HeadingSchema(BaseModel):
    """Visible heading extracted from a page."""

    level: int
    text: str


class TableSummarySchema(BaseModel):
    """Compact structural summary of a visible table."""

    caption: str | None = None
    headers: list[str] = Field(default_factory=list)
    row_count: int = 0


class DialogSummarySchema(BaseModel):
    """Compact summary of an active or declared dialog/modal."""

    title: str | None = None
    role: str = "dialog"
    is_open: bool = False


class DiscoveredElementSchema(BaseModel):
    """Compact discovered interactive element with locator candidates and safety metadata."""

    id: str | None = None
    page_id: str | None = None
    element_key: str
    category: str
    tag: str
    role: str | None = None
    accessible_name: str | None = None
    label: str | None = None
    placeholder: str | None = None
    test_id: str | None = None
    input_type: str | None = None
    required: bool = False
    disabled: bool = False
    sensitive: bool = False
    validation_rules: dict[str, Any] = Field(default_factory=dict)
    locator_candidates: list[LocatorCandidate] = Field(default_factory=list)
    is_destructive_candidate: bool = False
    requires_approval: bool = False


class FormFieldSchema(BaseModel):
    """Field summary inside a native HTML or JS-driven form."""

    element_key: str
    name: str | None = None
    label: str | None = None
    placeholder: str | None = None
    field_type: str
    required: bool = False
    disabled: bool = False
    sensitive: bool = False
    observed_constraints: dict[str, Any] = Field(default_factory=dict)
    inferred_constraints: list[str] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)
    locator_candidates: list[LocatorCandidate] = Field(default_factory=list)


class DiscoveredFormSchema(BaseModel):
    """Structured native HTML or JS-driven form extracted during discovery."""

    id: str | None = None
    page_id: str | None = None
    form_identifier: str
    name: str | None = None
    inferred_purpose: str
    is_native_form: bool = True
    fields: list[FormFieldSchema] = Field(default_factory=list)
    submit_controls: list[dict[str, Any]] = Field(default_factory=list)
    cancel_controls: list[dict[str, Any]] = Field(default_factory=list)
    validation_messages: list[str] = Field(default_factory=list)


class NavigationEdgeSchema(BaseModel):
    """Directed navigation relationship or blocked/skipped navigation candidate."""

    id: str | None = None
    source_page_id: str
    target_page_id: str | None = None
    target_url: str
    normalised_target_url: str
    source_type: str
    label: str | None = None
    locator_candidates: list[LocatorCandidate] = Field(default_factory=list)
    status: str
    requires_approval: bool = False


class DiscoveredPageSummary(BaseModel):
    """Compact discovered page summary used in listings and application maps."""

    id: str
    url: str
    normalised_url: str
    title: str
    depth: int
    http_status: int | None = None
    fingerprint: str
    duplicate_of_page_id: str | None = None
    category: str
    classification_confidence: float
    classification_evidence: list[str] = Field(default_factory=list)
    headings: list[HeadingSchema] = Field(default_factory=list)
    auth_required: bool = False
    discovered_at: datetime


class DiscoveredPageDetail(DiscoveredPageSummary):
    """Detailed discovered page view including elements, forms, tables, dialogs, and text excerpt."""

    visible_text_excerpt: str = ""
    navigation_items: list[dict[str, Any]] = Field(default_factory=list)
    tables: list[TableSummarySchema] = Field(default_factory=list)
    dialogs: list[DialogSummarySchema] = Field(default_factory=list)
    validation_messages: list[str] = Field(default_factory=list)
    elements: list[DiscoveredElementSchema] = Field(default_factory=list)
    forms: list[DiscoveredFormSchema] = Field(default_factory=list)
    outgoing_edges: list[NavigationEdgeSchema] = Field(default_factory=list)


class PotentialWorkflowSchema(BaseModel):
    """Inferred unverified workflow candidate assembled from discovered pages and elements."""

    id: str | None = None
    workflow_key: str
    name: str
    workflow_type: str
    related_page_ids: list[str] = Field(default_factory=list)
    relevant_elements: list[dict[str, Any]] = Field(default_factory=list)
    observed_evidence: list[str] = Field(default_factory=list)
    inferred_steps: list[str] = Field(default_factory=list)
    confidence_level: Literal["high", "medium", "low"] = "medium"
    confidence_score: float = 0.5
    requires_approval: bool = False
    potential_side_effects: list[str] = Field(default_factory=list)


class StartDiscoveryRequest(BaseModel):
    """Request body for starting a bounded website discovery run."""

    target_url: str = Field(..., min_length=1, max_length=2048)
    application_name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    max_pages: int | None = Field(default=None, ge=1, le=500)
    max_depth: int | None = Field(default=None, ge=0, le=20)
    max_duration_seconds: int | None = Field(default=None, ge=5, le=3600)


class DiscoveryRunSummary(BaseModel):
    """Summary and status response for a discovery run."""

    id: str
    application_id: str
    status: DiscoveryStatus
    target_url: str
    max_pages: int
    max_depth: int
    max_duration_seconds: int
    pages_discovered: int
    pages_visited: int
    pages_failed: int
    current_depth: int
    current_url: str | None = None
    warnings: list[str] = Field(default_factory=list)
    coverage_limitations: list[str] = Field(default_factory=list)
    statistics: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime


class DiscoveryProgressSchema(BaseModel):
    """Structured live progress information for polling a discovery run."""

    run_id: str
    status: DiscoveryStatus
    pages_discovered: int
    pages_visited: int
    pages_failed: int
    current_depth: int
    current_url: str | None = None
    max_pages: int
    max_depth: int
    max_duration_seconds: int
    elapsed_seconds: float
    warnings: list[str] = Field(default_factory=list)


class PageFingerprintSummary(BaseModel):
    """Page fingerprint mapping for duplicate and regression tracking."""

    page_id: str
    normalised_url: str
    fingerprint: str
    duplicate_of_page_id: str | None = None
    category: str


class ApplicationMapSchema(BaseModel):
    """Compact structured application map designed for downstream Module 4+ AI consumption."""

    application_id: str
    application_name: str
    base_url: str
    discovery_id: str
    status: DiscoveryStatus
    pages: list[DiscoveredPageSummary] = Field(default_factory=list)
    navigation_relationships: list[NavigationEdgeSchema] = Field(default_factory=list)
    interactive_elements: list[DiscoveredElementSchema] = Field(default_factory=list)
    forms: list[DiscoveredFormSchema] = Field(default_factory=list)
    potential_workflows: list[PotentialWorkflowSchema] = Field(default_factory=list)
    page_fingerprints: list[PageFingerprintSummary] = Field(default_factory=list)
    statistics: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    coverage_limitations: list[str] = Field(default_factory=list)
