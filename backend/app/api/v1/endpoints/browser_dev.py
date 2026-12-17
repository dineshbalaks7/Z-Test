"""Restricted development API endpoints for testing the Playwright browser engine."""

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import FileResponse

from app.browser.engine import BrowserEngine
from app.core.config import Settings, get_settings
from app.core.exceptions import ValidationError
from app.schemas.browser import (
    BrowserActionResult,
    ConsoleEventsResponse,
    CreateSessionRequest,
    ExecuteActionRequest,
    NetworkEventsResponse,
    PageObservation,
    ScreenshotMetadata,
    ScreenshotRequest,
    SessionInfo,
    NavigateRequest,
)


def _require_dev_api(settings: Settings = Depends(get_settings)) -> None:
    if not settings.is_browser_dev_api_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Development browser endpoints are disabled in this environment.",
        )


def _get_engine(request: Request) -> BrowserEngine:
    engine = getattr(request.app.state, "browser_engine", None)
    if engine is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Browser engine is not initialized.",
        )
    return engine


def _get_owner(x_session_owner: str | None = Header(default=None)) -> str:
    return (x_session_owner or "dev").strip() or "dev"


router = APIRouter(
    prefix="/dev/browser",
    tags=["Browser Dev API"],
    dependencies=[Depends(_require_dev_api)],
)


@router.post(
    "/sessions",
    response_model=SessionInfo,
    status_code=status.HTTP_201_CREATED,
    summary="Create an isolated browser session (dev/testing only)",
)
async def create_browser_session(
    payload: CreateSessionRequest,
    engine: BrowserEngine = Depends(_get_engine),
    header_owner: str | None = Header(default=None, alias="X-Session-Owner"),
) -> SessionInfo:
    """Create a new isolated Playwright browser context and page."""
    owner_id = (header_owner or payload.owner_id).strip()
    session = await engine.session_manager.create_session(
        owner_id=owner_id,
        viewport_width=payload.viewport_width,
        viewport_height=payload.viewport_height,
    )
    return session.to_info()


@router.post(
    "/sessions/{session_id}/navigate",
    response_model=BrowserActionResult,
    summary="Navigate session to an authorised URL",
)
async def navigate_session(
    session_id: str,
    payload: NavigateRequest,
    engine: BrowserEngine = Depends(_get_engine),
    owner_id: str = Depends(_get_owner),
) -> BrowserActionResult:
    """Navigate the browser session after SSRF and origin authorisation checks."""
    session = engine.session_manager.get_session(session_id, owner_id=owner_id)
    return await engine.actions.navigate(
        session,
        payload.url,
        wait_until=payload.wait_until,
    )


@router.get(
    "/sessions/{session_id}/observe",
    response_model=PageObservation,
    summary="Observe current page state",
)
async def observe_session_page(
    session_id: str,
    engine: BrowserEngine = Depends(_get_engine),
    owner_id: str = Depends(_get_owner),
) -> PageObservation:
    """Extract compact page observation and temporary element references."""
    session = engine.session_manager.get_session(session_id, owner_id=owner_id)
    async with session.execution_lock:
        return await engine.observer.observe(session)


@router.post(
    "/sessions/{session_id}/actions",
    response_model=BrowserActionResult,
    summary="Execute a supported browser action tool",
)
async def execute_browser_action(
    session_id: str,
    payload: ExecuteActionRequest,
    engine: BrowserEngine = Depends(_get_engine),
    owner_id: str = Depends(_get_owner),
) -> BrowserActionResult:
    """Execute one of the structured, bounded browser actions."""
    session = engine.session_manager.get_session(session_id, owner_id=owner_id)
    actions = engine.actions
    act = payload.action

    if act == "navigate":
        if not payload.url:
            raise ValidationError("url is required for navigate action.")
        return await actions.navigate(session, payload.url, timeout_ms=payload.timeout_ms)
    if act == "click":
        if payload.locator is None:
            raise ValidationError("locator is required for click action.")
        return await actions.click(session, payload.locator, timeout_ms=payload.timeout_ms)
    if act == "fill":
        if payload.locator is None or payload.value is None:
            raise ValidationError("locator and value are required for fill action.")
        return await actions.fill(
            session, payload.locator, payload.value, timeout_ms=payload.timeout_ms
        )
    if act == "clear":
        if payload.locator is None:
            raise ValidationError("locator is required for clear action.")
        return await actions.clear(session, payload.locator, timeout_ms=payload.timeout_ms)
    if act == "select_option":
        if payload.locator is None or payload.value is None:
            raise ValidationError("locator and value are required for select_option action.")
        return await actions.select_option(
            session, payload.locator, payload.value, timeout_ms=payload.timeout_ms
        )
    if act == "check":
        if payload.locator is None:
            raise ValidationError("locator is required for check action.")
        return await actions.check(session, payload.locator, timeout_ms=payload.timeout_ms)
    if act == "uncheck":
        if payload.locator is None:
            raise ValidationError("locator is required for uncheck action.")
        return await actions.uncheck(session, payload.locator, timeout_ms=payload.timeout_ms)
    if act == "press_key":
        if not payload.key:
            raise ValidationError("key is required for press_key action.")
        return await actions.press_key(
            session, payload.key, locator=payload.locator, timeout_ms=payload.timeout_ms
        )
    if act == "read_text":
        if payload.locator is None:
            raise ValidationError("locator is required for read_text action.")
        return await actions.read_text(session, payload.locator, timeout_ms=payload.timeout_ms)
    if act == "read_attribute":
        if payload.locator is None or not payload.attribute:
            raise ValidationError("locator and attribute are required for read_attribute action.")
        return await actions.read_attribute(
            session, payload.locator, payload.attribute, timeout_ms=payload.timeout_ms
        )
    if act == "is_visible":
        if payload.locator is None:
            raise ValidationError("locator is required for is_visible action.")
        return await actions.is_visible(session, payload.locator, timeout_ms=payload.timeout_ms)
    if act == "is_enabled":
        if payload.locator is None:
            raise ValidationError("locator is required for is_enabled action.")
        return await actions.is_enabled(session, payload.locator, timeout_ms=payload.timeout_ms)
    if act == "wait_for_element":
        if payload.locator is None:
            raise ValidationError("locator is required for wait_for_element action.")
        return await actions.wait_for_element(
            session, payload.locator, state=payload.wait_state, timeout_ms=payload.timeout_ms
        )
    if act == "scroll":
        return await actions.scroll(
            session,
            scroll_x=payload.scroll_x,
            scroll_y=payload.scroll_y,
            locator=payload.locator,
            timeout_ms=payload.timeout_ms,
        )
    if act == "reload":
        return await actions.reload(session, timeout_ms=payload.timeout_ms)
    if act == "go_back":
        return await actions.go_back(session, timeout_ms=payload.timeout_ms)
    if act == "get_title":
        return await actions.get_title(session)
    if act == "get_url":
        return await actions.get_url(session)
    if act == "capture_screenshot":
        return await actions.capture_screenshot(
            session,
            screenshot_type=payload.screenshot_type,
            locator=payload.locator,
            timeout_ms=payload.timeout_ms,
        )

    raise ValidationError(f"Unsupported browser action: {act}")


@router.get(
    "/sessions/{session_id}/console",
    response_model=ConsoleEventsResponse,
    summary="Retrieve captured console errors/warnings and page errors",
)
async def get_session_console_events(
    session_id: str,
    engine: BrowserEngine = Depends(_get_engine),
    owner_id: str = Depends(_get_owner),
) -> ConsoleEventsResponse:
    """Return bounded console and pageerror events for the session."""
    session = engine.session_manager.get_session(session_id, owner_id=owner_id)
    return ConsoleEventsResponse(
        session_id=session.session_id,
        events=session.console_monitor.list_events(),
    )


@router.get(
    "/sessions/{session_id}/network",
    response_model=NetworkEventsResponse,
    summary="Retrieve captured HTTP 4xx/5xx and failed network requests",
)
async def get_session_network_events(
    session_id: str,
    engine: BrowserEngine = Depends(_get_engine),
    owner_id: str = Depends(_get_owner),
) -> NetworkEventsResponse:
    """Return bounded failed network and HTTP error events for the session."""
    session = engine.session_manager.get_session(session_id, owner_id=owner_id)
    return NetworkEventsResponse(
        session_id=session.session_id,
        events=session.network_monitor.list_events(),
    )


@router.post(
    "/sessions/{session_id}/screenshots",
    response_model=ScreenshotMetadata,
    summary="Capture viewport, full-page, or element screenshot",
)
async def capture_session_screenshot(
    session_id: str,
    payload: ScreenshotRequest,
    engine: BrowserEngine = Depends(_get_engine),
    owner_id: str = Depends(_get_owner),
) -> ScreenshotMetadata:
    """Capture a screenshot safely into storage/screenshots."""
    session = engine.session_manager.get_session(session_id, owner_id=owner_id)
    async with session.execution_lock:
        return await engine.screenshot_service.capture(
            session,
            screenshot_type=payload.screenshot_type,
            locator_spec=payload.locator,
        )


@router.get(
    "/sessions/{session_id}/screenshots/{screenshot_id}",
    summary="Retrieve a session-scoped screenshot image",
)
async def get_session_screenshot(
    session_id: str,
    screenshot_id: str,
    engine: BrowserEngine = Depends(_get_engine),
    owner_id: str = Depends(_get_owner),
) -> FileResponse:
    """Serve a screenshot only to the session owner via verified storage paths."""
    session = engine.session_manager.get_session(session_id, owner_id=owner_id)
    path, metadata = engine.screenshot_service.resolve_session_screenshot(session, screenshot_id)
    return FileResponse(path=path, media_type="image/png", filename=metadata.filename)


@router.delete(
    "/sessions/{session_id}",
    response_model=SessionInfo,
    summary="Close an isolated browser session",
)
async def close_browser_session(
    session_id: str,
    engine: BrowserEngine = Depends(_get_engine),
    owner_id: str = Depends(_get_owner),
) -> SessionInfo:
    """Close the browser session and release its BrowserContext."""
    return await engine.session_manager.close_session(session_id, owner_id=owner_id)
