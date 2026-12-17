"""Pydantic schemas for browser automation sessions, observations, actions, monitoring, and screenshots."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

LocatorStrategy = Literal[
    "auto",
    "test_id",
    "role",
    "label",
    "placeholder",
    "text",
    "css",
    "ref_id",
]

SupportedActionName = Literal[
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

ScreenshotType = Literal["viewport", "full_page", "element"]
SessionStatus = Literal["active", "idle_expired", "closed", "crashed"]


class LocatorSpec(BaseModel):
    """Structured deterministic locator specification."""

    strategy: LocatorStrategy = "auto"
    value: str | None = None
    role: str | None = None
    name: str | None = None
    exact: bool = False
    ref_id: str | None = None


class AmbiguousCandidate(BaseModel):
    """Summary of an individual matching candidate when multiple elements match a locator."""

    index: int
    tag: str
    role: str | None = None
    name: str | None = None
    text: str | None = None
    test_id: str | None = None


class BrowserActionResult(BaseModel):
    """Structured response envelope returned by every browser action tool."""

    action: str
    status: Literal["success", "error"]
    session_id: str
    duration_ms: float
    data: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None


class HeadingInfo(BaseModel):
    """Visible page heading extracted during observation."""

    level: int
    text: str


class ObservedElement(BaseModel):
    """Compact representation of a visible interactive element."""

    ref_id: str
    category: Literal["button", "link", "input", "dropdown", "checkbox", "interactive"]
    tag: str
    role: str | None = None
    accessible_name: str | None = None
    label: str | None = None
    placeholder: str | None = None
    text: str | None = None
    input_type: str | None = None
    required: bool = False
    disabled: bool = False
    checked: bool | None = None
    value_redacted: bool = False
    html_id: str | None = None
    test_id: str | None = None
    name_attr: str | None = None
    stable_attributes: dict[str, str] = Field(default_factory=dict)
    form_context: str | None = None
    parent_container: str | None = None
    nearby_headings: list[str] = Field(default_factory=list)
    frame_context: str | None = None
    locator_candidates: list[dict[str, Any]] = Field(default_factory=list)


class PageObservation(BaseModel):
    """Structured compact page snapshot for agent/API consumption."""

    observation_id: str
    session_id: str
    navigation_generation: int
    url: str
    title: str
    headings: list[HeadingInfo] = Field(default_factory=list)
    visible_text: str = ""
    text_truncated: bool = False
    elements: list[ObservedElement] = Field(default_factory=list)
    buttons: list[ObservedElement] = Field(default_factory=list)
    links: list[ObservedElement] = Field(default_factory=list)
    inputs: list[ObservedElement] = Field(default_factory=list)
    dropdowns: list[ObservedElement] = Field(default_factory=list)
    checkboxes: list[ObservedElement] = Field(default_factory=list)
    observed_at: datetime


class NetworkEvent(BaseModel):
    """Captured HTTP response, redirect, incomplete, cancelled, or network-level request failure."""

    event_type: Literal[
        "request_failed",
        "request_cancelled",
        "request_incomplete",
        "http_error",
        "http_response",
    ]
    request_id: str | None = None
    method: str
    url: str
    endpoint_path: str | None = None
    status_code: int | None = None
    status_category: str | None = None
    resource_type: str
    failure_reason: str | None = None
    redirect_from_url: str | None = None
    redirect_to_url: str | None = None
    page_url: str | None = None
    duration_ms: float | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    incomplete: bool = False
    sequence_id: int | None = None
    timestamp: datetime


class ConsoleEvent(BaseModel):
    """Captured JavaScript page error or browser console message with deduplication counts."""

    event_type: Literal[
        "pageerror",
        "console_error",
        "console_warning",
        "console_log",
        "console_info",
    ]
    message: str
    source: str | None = None
    line_number: int | None = None
    page_url: str | None = None
    occurrence_count: int = 1
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    sequence_id: int | None = None
    timestamp: datetime


class ScreenshotMetadata(BaseModel):
    """Metadata describing a captured screenshot stored in evidence storage."""

    screenshot_id: str
    session_id: str
    filename: str
    screenshot_type: ScreenshotType
    page_url: str
    timestamp: datetime
    size_bytes: int
    mime_type: str = "image/png"
    masked: bool = False


class SessionInfo(BaseModel):
    """Status summary for a browser session."""

    session_id: str
    owner_id: str
    status: SessionStatus
    current_url: str
    created_at: datetime
    last_activity_at: datetime
    navigation_generation: int


class CreateSessionRequest(BaseModel):
    """Request body for creating an isolated browser session."""

    owner_id: str = Field(default="dev", min_length=1, max_length=128)
    viewport_width: int = Field(default=1280, ge=320, le=3840)
    viewport_height: int = Field(default=720, ge=240, le=2160)


class NavigateRequest(BaseModel):
    """Request body for navigating an existing browser session."""

    url: str = Field(..., min_length=1, max_length=2048)
    wait_until: Literal["load", "domcontentloaded", "networkidle"] = "load"


class ScreenshotRequest(BaseModel):
    """Request body for capturing a screenshot."""

    screenshot_type: ScreenshotType = "viewport"
    locator: LocatorSpec | None = None


class ExecuteActionRequest(BaseModel):
    """Request body for executing a supported browser action tool."""

    action: SupportedActionName
    url: str | None = None
    locator: LocatorSpec | None = None
    value: str | None = None
    key: str | None = None
    attribute: str | None = None
    scroll_x: int = 0
    scroll_y: int = 500
    screenshot_type: ScreenshotType = "viewport"
    wait_state: Literal["visible", "attached", "hidden"] = "visible"
    timeout_ms: int | None = Field(default=None, ge=250, le=120000)


class ConsoleEventsResponse(BaseModel):
    """Response payload for session console events."""

    session_id: str
    events: list[ConsoleEvent] = Field(default_factory=list)


class NetworkEventsResponse(BaseModel):
    """Response payload for session network events."""

    session_id: str
    events: list[NetworkEvent] = Field(default_factory=list)
