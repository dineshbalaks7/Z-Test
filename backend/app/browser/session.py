"""Isolated Playwright browser session management, security guards, and idle cleanup."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urljoin
import uuid

from playwright.async_api import BrowserContext, Page, Response, Route

from app.browser.lifecycle import BrowserManager
from app.browser.monitors import ConsoleMonitor, NetworkMonitor
from app.core.config import Settings
from app.core.exceptions import (
    BrowserUnavailableError,
    SessionAccessDeniedError,
    SessionLimitExceededError,
    SessionNotFoundError,
    TargetNotAuthorisedError,
)
from app.core.security import sanitise_url, validate_target_url_async
from app.schemas.browser import ScreenshotMetadata, SessionInfo, SessionStatus
from app.utils.datetime import utc_now

if TYPE_CHECKING:
    from app.browser.observation import CachedObservation

logger = logging.getLogger("ztest.browser.session")


@dataclass
class BrowserSession:
    """Represents a single isolated Playwright BrowserContext and primary Page."""

    session_id: str
    owner_id: str
    context: BrowserContext
    page: Page
    network_monitor: NetworkMonitor
    console_monitor: ConsoleMonitor
    created_at: datetime = field(default_factory=utc_now)
    last_activity_at: datetime = field(default_factory=utc_now)
    status: SessionStatus = "active"
    navigation_generation: int = 0
    execution_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    current_observation: "CachedObservation | None" = None
    screenshots: dict[str, ScreenshotMetadata] = field(default_factory=dict)
    screenshot_paths: dict[str, Path] = field(default_factory=dict)
    last_security_violation: str | None = None
    trace_active: bool = False
    trace_output_path: Path | None = None
    video_enabled: bool = False
    finalized_video_path: Path | None = None
    evidence_errors: list[str] = field(default_factory=list)
    _listener_cleanups: list[Callable[[], None]] = field(default_factory=list, repr=False)

    def touch(self) -> None:
        """Update last activity timestamp."""
        self.last_activity_at = utc_now()

    def invalidate_observation(self, *, bump_generation: bool = False) -> None:
        """Invalidate cached element references after navigation or DOM transitions."""
        if bump_generation:
            self.navigation_generation += 1
        old_obs = self.current_observation
        self.current_observation = None
        if old_obs is not None and old_obs.refs:
            handles = [entry.element_handle for entry in old_obs.refs.values()]
            old_obs.refs.clear()
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._dispose_handles(handles))
            except RuntimeError:
                pass

    @staticmethod
    async def _dispose_handles(handles: list[object]) -> None:
        for handle in handles:
            dispose = getattr(handle, "dispose", None)
            if callable(dispose):
                try:
                    await dispose()
                except Exception:
                    pass

    def to_info(self) -> SessionInfo:
        """Convert session state into a public SessionInfo schema."""
        raw_url = "about:blank"
        try:
            if not self.page.is_closed():
                raw_url = self.page.url
        except Exception:
            raw_url = "about:blank"

        return SessionInfo(
            session_id=self.session_id,
            owner_id=self.owner_id,
            status=self.status,
            current_url=sanitise_url(raw_url) if raw_url != "about:blank" else "about:blank",
            created_at=self.created_at,
            last_activity_at=self.last_activity_at,
            navigation_generation=self.navigation_generation,
        )


class BrowserSessionManager:
    """Manages isolated browser sessions, concurrency limits, security routing, and idle cleanup."""

    def __init__(self, browser_manager: BrowserManager, settings: Settings) -> None:
        self.browser_manager = browser_manager
        self.settings = settings
        self._sessions: dict[str, BrowserSession] = {}
        self._manager_lock = asyncio.Lock()
        self._cleanup_task: asyncio.Task[None] | None = None

    def start_cleanup_loop(self) -> None:
        """Start background periodic cleanup for idle/abandoned browser sessions."""
        if self._cleanup_task is not None and not self._cleanup_task.done():
            return
        self._cleanup_task = asyncio.create_task(self._cleanup_loop(), name="ztest-session-cleanup")

    async def _cleanup_loop(self) -> None:
        interval = max(5, min(30, self.settings.BROWSER_SESSION_IDLE_TIMEOUT_SECONDS // 2))
        try:
            while True:
                await asyncio.sleep(interval)
                await self.cleanup_expired_sessions()
        except asyncio.CancelledError:
            return

    async def create_session(
        self,
        *,
        owner_id: str = "dev",
        viewport_width: int = 1280,
        viewport_height: int = 720,
        record_video: bool = False,
        video_dir: Path | None = None,
        video_size: dict[str, int] | None = None,
        enable_tracing: bool = False,
        trace_screenshots: bool = True,
        trace_snapshots: bool = True,
        trace_sources: bool = False,
        trace_output_path: Path | None = None,
        capture_network_bodies: bool | None = None,
        capture_console_info: bool | None = None,
    ) -> BrowserSession:
        """Create an isolated browser session within configured concurrency limits."""
        await self.cleanup_expired_sessions()

        async with self._manager_lock:
            active_count = sum(1 for s in self._sessions.values() if s.status == "active")
            max_sessions = self.settings.BROWSER_MAX_CONCURRENT_SESSIONS
            if active_count >= max_sessions:
                raise SessionLimitExceededError(max_sessions)

            effective_video_dir: Path | None = None
            effective_video_size: dict[str, int] | None = None
            if record_video:
                effective_video_dir = video_dir or (self.settings.storage_subdirs["recordings"])
                effective_video_size = video_size or {
                    "width": self.settings.EVIDENCE_VIDEO_WIDTH,
                    "height": self.settings.EVIDENCE_VIDEO_HEIGHT,
                }

            context = await self.browser_manager.new_isolated_context(
                viewport_width=viewport_width,
                viewport_height=viewport_height,
                record_video_dir=effective_video_dir,
                record_video_size=effective_video_size,
            )

            try:
                trace_started = False
                if enable_tracing:
                    try:
                        await context.tracing.start(
                            screenshots=trace_screenshots,
                            snapshots=trace_snapshots,
                            sources=trace_sources,
                        )
                        trace_started = True
                    except Exception as exc:
                        logger.warning("Failed to start Playwright tracing", extra={"error": str(exc)})

                page = await context.new_page()
                session_id = uuid.uuid4().hex
                net_bodies = (
                    self.settings.EVIDENCE_NETWORK_CAPTURE_BODIES
                    if capture_network_bodies is None
                    else bool(capture_network_bodies)
                )
                con_info = (
                    self.settings.EVIDENCE_CONSOLE_CAPTURE_INFO_LOGS
                    if capture_console_info is None
                    else bool(capture_console_info)
                )
                network_monitor = NetworkMonitor(
                    max_events=max(
                        self.settings.BROWSER_MAX_NETWORK_EVENTS,
                        self.settings.EVIDENCE_NETWORK_MAX_EVENTS,
                    ),
                    capture_bodies=net_bodies,
                    max_body_bytes=self.settings.EVIDENCE_NETWORK_MAX_BODY_BYTES,
                )
                console_monitor = ConsoleMonitor(
                    max_events=max(
                        self.settings.BROWSER_MAX_CONSOLE_EVENTS,
                        self.settings.EVIDENCE_CONSOLE_MAX_EVENTS,
                    ),
                    capture_info_logs=con_info,
                )
                network_monitor.attach(page)
                console_monitor.attach(page)

                session = BrowserSession(
                    session_id=session_id,
                    owner_id=owner_id,
                    context=context,
                    page=page,
                    network_monitor=network_monitor,
                    console_monitor=console_monitor,
                    trace_active=trace_started,
                    trace_output_path=trace_output_path,
                    video_enabled=bool(record_video),
                )

                await self._attach_security_guards(session)
                self._sessions[session_id] = session
                logger.info(
                    "Browser session created",
                    extra={
                        "session_id": session_id,
                        "owner_id": owner_id,
                        "video_enabled": session.video_enabled,
                        "trace_active": session.trace_active,
                    },
                )
                return session
            except Exception:
                await context.close()
                raise

    async def _attach_security_guards(self, session: BrowserSession) -> None:
        """Attach route interception, redirect validation, popup blocking, and frame listeners."""

        async def _route_interceptor(route: Route) -> None:
            request = route.request
            url = request.url

            if url == "about:blank":
                await route.continue_()
                return

            try:
                if request.is_navigation_request():
                    await validate_target_url_async(url, self.settings)
                else:
                    # Subresources still enforce scheme + SSRF private/metadata IP restrictions.
                    sub_settings = self.settings.model_copy(
                        update={"BROWSER_ALLOWED_ORIGINS": [], "ALLOWED_TARGET_DOMAINS": []}
                    )
                    await validate_target_url_async(url, sub_settings)
            except TargetNotAuthorisedError as exc:
                # Only fail the enclosing navigation when a navigation request itself violates policy.
                # Unauthorised or unresolvable third-party subresources (e.g. dead analytics scripts)
                # are still aborted/blocked without aborting an authorised parent page load.
                if request.is_navigation_request():
                    session.last_security_violation = exc.message
                logger.warning(
                    "Blocked unauthorised browser request",
                    extra={
                        "session_id": session.session_id,
                        "url": sanitise_url(url),
                        "is_navigation": request.is_navigation_request(),
                        "reason": exc.message,
                    },
                )
                await route.abort("blockedbyclient")
                return

            await route.continue_()

        await session.context.route("**/*", _route_interceptor)

        def _on_popup(popup_page: Page) -> None:
            if popup_page is session.page:
                return
            logger.warning(
                "Blocked unexpected popup/new-tab page",
                extra={"session_id": session.session_id, "url": sanitise_url(popup_page.url)},
            )
            asyncio.create_task(self._safe_close_page(popup_page))

        session.context.on("page", _on_popup)
        session._listener_cleanups.append(
            lambda: session.context.remove_listener("page", _on_popup)
        )

        def _on_download(download: object) -> None:
            logger.warning(
                "Blocked unexpected browser download",
                extra={"session_id": session.session_id},
            )
            cancel = getattr(download, "cancel", None)
            if callable(cancel):
                asyncio.create_task(cancel())

        session.page.on("download", _on_download)
        session._listener_cleanups.append(
            lambda: session.page.remove_listener("download", _on_download)
        )

        def _on_response(response: Response) -> None:
            if 300 <= response.status < 400 and response.request.is_navigation_request():
                location = response.headers.get("location")
                if location:
                    redirect_target = urljoin(response.url, location)
                    asyncio.create_task(self._validate_redirect_target(session, redirect_target))

        session.page.on("response", _on_response)
        session._listener_cleanups.append(
            lambda: session.page.remove_listener("response", _on_response)
        )

        def _on_frame_navigated(frame: object) -> None:
            if frame is session.page.main_frame:
                session.invalidate_observation(bump_generation=True)
                frame_url = getattr(frame, "url", "")
                if frame_url:
                    session.console_monitor.set_page_url(str(frame_url))
                if frame_url and frame_url != "about:blank":
                    asyncio.create_task(self._validate_redirect_target(session, str(frame_url)))

        session.page.on("framenavigated", _on_frame_navigated)
        session._listener_cleanups.append(
            lambda: session.page.remove_listener("framenavigated", _on_frame_navigated)
        )

    async def _validate_redirect_target(self, session: BrowserSession, target_url: str) -> None:
        try:
            await validate_target_url_async(target_url, self.settings)
        except TargetNotAuthorisedError as exc:
            session.last_security_violation = exc.message
            logger.warning(
                "Blocked unauthorised navigation/redirect destination",
                extra={
                    "session_id": session.session_id,
                    "url": sanitise_url(target_url),
                    "reason": exc.message,
                },
            )
            try:
                if not session.page.is_closed():
                    await session.page.goto("about:blank")
            except Exception:
                pass

    @staticmethod
    async def _safe_close_page(page: Page) -> None:
        try:
            if not page.is_closed():
                await page.close()
        except Exception:
            pass

    def get_session(self, session_id: str, *, owner_id: str = "dev") -> BrowserSession:
        """Retrieve an active session after validating existence, health, and ownership."""
        session = self._sessions.get(session_id)
        if session is None or session.status != "active":
            raise SessionNotFoundError(session_id)

        if session.owner_id != owner_id:
            raise SessionAccessDeniedError(session_id)

        if self._is_expired(session):
            asyncio.create_task(self.close_session(session_id, owner_id=owner_id, status="idle_expired"))
            raise SessionNotFoundError(session_id)

        if not self.browser_manager.is_healthy() or session.page.is_closed():
            session.status = "crashed"
            raise BrowserUnavailableError("Browser session is no longer active.")

        return session

    def _is_expired(self, session: BrowserSession) -> bool:
        elapsed = (utc_now() - session.last_activity_at).total_seconds()
        return elapsed >= self.settings.BROWSER_SESSION_IDLE_TIMEOUT_SECONDS

    async def cleanup_expired_sessions(self) -> int:
        """Close and remove any sessions that exceeded the configured idle timeout."""
        expired_ids: list[str] = []
        async with self._manager_lock:
            for sid, session in self._sessions.items():
                if session.status == "active" and self._is_expired(session):
                    expired_ids.append(sid)

        closed_count = 0
        for sid in expired_ids:
            session = self._sessions.get(sid)
            if session is not None:
                await self._terminate_session(session, status="idle_expired")
                closed_count += 1
        return closed_count

    async def close_session(
        self,
        session_id: str,
        *,
        owner_id: str = "dev",
        status: SessionStatus = "closed",
    ) -> SessionInfo:
        """Terminate an isolated browser session and release its BrowserContext."""
        session = self._sessions.get(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        if session.owner_id != owner_id:
            raise SessionAccessDeniedError(session_id)

        await self._terminate_session(session, status=status)
        return session.to_info()

    async def finalize_trace(
        self,
        session: BrowserSession,
        output_path: Path,
    ) -> Path | None:
        """Stop active Playwright tracing before browser context closes."""
        if not session.trace_active:
            return session.trace_output_path if session.trace_output_path and session.trace_output_path.is_file() else None
        resolved_out = output_path.resolve()
        if not resolved_out.is_relative_to(self.settings.storage_root.resolve()):
            raise SessionNotFoundError(session.session_id)
        resolved_out.parent.mkdir(parents=True, exist_ok=True)
        try:
            await session.context.tracing.stop(path=str(resolved_out))
            session.trace_output_path = resolved_out
            session.trace_active = False
            return resolved_out
        except Exception as exc:
            session.trace_active = False
            session.evidence_errors.append(f"Trace finalisation failed: {exc}")
            logger.warning(
                "Trace finalisation failed",
                extra={"session_id": session.session_id, "error": str(exc)},
            )
            return None

    async def _terminate_session(self, session: BrowserSession, *, status: SessionStatus) -> None:
        async with self._manager_lock:
            if session.status != "active":
                return
            session.status = status
            session.invalidate_observation(bump_generation=True)
            self._sessions.pop(session.session_id, None)

        # Record any in-flight requests as incomplete and remove listeners cleanly
        try:
            session.network_monitor.finalize_incomplete_requests()
        except Exception:
            pass
        try:
            session.network_monitor.detach(session.page)
            session.console_monitor.detach(session.page)
        except Exception:
            pass
        for cleanup_cb in list(session._listener_cleanups):
            try:
                cleanup_cb()
            except Exception:
                pass
        session._listener_cleanups.clear()

        # Finalise Playwright trace BEFORE context closure if still active
        if session.trace_active and session.trace_output_path is not None:
            try:
                session.trace_output_path.parent.mkdir(parents=True, exist_ok=True)
                await session.context.tracing.stop(path=str(session.trace_output_path))
                session.trace_active = False
            except Exception as exc:
                session.trace_active = False
                session.evidence_errors.append(f"Trace stop during session close failed: {exc}")

        video_obj = None
        if session.video_enabled:
            try:
                video_obj = session.page.video
            except Exception:
                video_obj = None

        try:
            await session.context.close()
        except Exception as exc:
            logger.debug(
                "Ignored error closing browser context",
                extra={"session_id": session.session_id, "error": str(exc)},
            )

        if video_obj is not None:
            try:
                raw_path = await video_obj.path()
                if raw_path:
                    vpath = Path(raw_path).resolve()
                    if vpath.is_file():
                        session.finalized_video_path = vpath
            except Exception as exc:
                session.evidence_errors.append(f"Video path resolution failed: {exc}")

        logger.info(
            "Browser session closed",
            extra={"session_id": session.session_id, "status": status},
        )

    async def shutdown(self) -> None:
        """Cancel cleanup loop and terminate all active sessions cleanly."""
        if self._cleanup_task is not None and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None

        active_sessions = list(self._sessions.values())
        for session in active_sessions:
            await self._terminate_session(session, status="closed")
        self._sessions.clear()

    def active_session_count(self) -> int:
        """Return count of currently active browser sessions."""
        return sum(1 for s in self._sessions.values() if s.status == "active")
