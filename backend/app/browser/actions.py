"""Reusable asynchronous browser action tools with structured responses and timeouts."""

import logging
import time
from typing import Any, Literal

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.browser.locators import LocatorResolver, ResolvedTarget
from app.browser.screenshots import ScreenshotService
from app.browser.session import BrowserSession
from app.core.config import Settings
from app.core.exceptions import (
    ActionTimeoutError,
    TargetNotAuthorisedError,
    ValidationError,
    ZTestException,
)
from app.core.security import redact_sensitive_text, sanitise_url, validate_target_url_async
from app.schemas.browser import BrowserActionResult, LocatorSpec, ScreenshotType

logger = logging.getLogger("ztest.browser.actions")


class BrowserActionService:
    """Executes bounded, isolated browser actions returning structured BrowserActionResult objects."""

    def __init__(
        self,
        settings: Settings,
        locator_resolver: LocatorResolver,
        screenshot_service: ScreenshotService,
    ) -> None:
        self.settings = settings
        self.locator_resolver = locator_resolver
        self.screenshot_service = screenshot_service

    async def _run_action(
        self,
        session: BrowserSession,
        action_name: str,
        fn: Any,
    ) -> BrowserActionResult:
        start = time.perf_counter()
        async with session.execution_lock:
            session.touch()
            try:
                data = await fn()
                duration_ms = round((time.perf_counter() - start) * 1000, 2)
                return BrowserActionResult(
                    action=action_name,
                    status="success",
                    session_id=session.session_id,
                    duration_ms=duration_ms,
                    data=data or {},
                )
            except PlaywrightTimeoutError as exc:
                duration_ms = round((time.perf_counter() - start) * 1000, 2)
                return BrowserActionResult(
                    action=action_name,
                    status="error",
                    session_id=session.session_id,
                    duration_ms=duration_ms,
                    error_code="ACTION_TIMEOUT",
                    error_message=redact_sensitive_text(str(exc)),
                )
            except ZTestException as exc:
                duration_ms = round((time.perf_counter() - start) * 1000, 2)
                return BrowserActionResult(
                    action=action_name,
                    status="error",
                    session_id=session.session_id,
                    duration_ms=duration_ms,
                    data=exc.details if isinstance(exc.details, dict) else {},
                    error_code=exc.error_code,
                    error_message=redact_sensitive_text(exc.message),
                )
            except Exception as exc:
                duration_ms = round((time.perf_counter() - start) * 1000, 2)
                logger.warning(
                    "Browser action failed",
                    extra={"action": action_name, "session_id": session.session_id, "error": str(exc)},
                )
                return BrowserActionResult(
                    action=action_name,
                    status="error",
                    session_id=session.session_id,
                    duration_ms=duration_ms,
                    error_code="BROWSER_ACTION_FAILED",
                    error_message=redact_sensitive_text(str(exc)),
                )

    def _timeout(self, timeout_ms: int | None, *, navigation: bool = False) -> int:
        if timeout_ms is not None:
            return timeout_ms
        if navigation:
            return self.settings.BROWSER_NAVIGATION_TIMEOUT_MS
        return self.settings.BROWSER_ACTION_TIMEOUT_MS

    async def navigate(
        self,
        session: BrowserSession,
        url: str,
        *,
        wait_until: Literal["load", "domcontentloaded", "networkidle"] = "load",
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Validate target URL and navigate the session's active page."""

        async def _impl() -> dict[str, Any]:
            validated_url = await validate_target_url_async(url, self.settings)
            session.last_security_violation = None
            session.invalidate_observation(bump_generation=True)

            effective_timeout = self._timeout(timeout_ms, navigation=True)
            try:
                response = await session.page.goto(
                    validated_url,
                    wait_until=wait_until,
                    timeout=effective_timeout,
                )
            except Exception as exc:
                if session.last_security_violation:
                    raise TargetNotAuthorisedError(session.last_security_violation) from exc
                raise

            if session.last_security_violation:
                raise TargetNotAuthorisedError(session.last_security_violation)

            final_url = session.page.url
            if final_url != "about:blank":
                await validate_target_url_async(final_url, self.settings)

            return {
                "url": sanitise_url(final_url),
                "title": await session.page.title(),
                "status_code": response.status if response else None,
                "navigation_generation": session.navigation_generation,
            }

        return await self._run_action(session, "navigate", _impl)

    async def click(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Click a unique element resolved by LocatorSpec."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            t = self._timeout(timeout_ms)
            if resolved.element_handle is not None:
                await resolved.element_handle.click(timeout=t)
            else:
                assert resolved.locator is not None
                await resolved.locator.click(timeout=t)
            return {
                "strategy": resolved.strategy_used,
                "url": sanitise_url(session.page.url),
            }

        return await self._run_action(session, "click", _impl)

    async def fill(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        value: str,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Fill an input or textarea resolved by LocatorSpec."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            t = self._timeout(timeout_ms)
            if resolved.element_handle is not None:
                await resolved.element_handle.fill(value, timeout=t)
            else:
                assert resolved.locator is not None
                await resolved.locator.fill(value, timeout=t)
            return {"strategy": resolved.strategy_used, "length": len(value)}

        return await self._run_action(session, "fill", _impl)

    async def clear(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Clear an input field resolved by LocatorSpec."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            t = self._timeout(timeout_ms)
            if resolved.element_handle is not None:
                await resolved.element_handle.fill("", timeout=t)
            else:
                assert resolved.locator is not None
                await resolved.locator.clear(timeout=t)
            return {"strategy": resolved.strategy_used}

        return await self._run_action(session, "clear", _impl)

    async def select_option(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        value: str,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Select a dropdown option by value or label."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            t = self._timeout(timeout_ms)
            if resolved.element_handle is not None:
                selected = await resolved.element_handle.select_option(value, timeout=t)
            else:
                assert resolved.locator is not None
                selected = await resolved.locator.select_option(value, timeout=t)
            return {"strategy": resolved.strategy_used, "selected": selected}

        return await self._run_action(session, "select_option", _impl)

    async def check(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Check a checkbox or radio control."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            t = self._timeout(timeout_ms)
            if resolved.element_handle is not None:
                await resolved.element_handle.check(timeout=t)
            else:
                assert resolved.locator is not None
                await resolved.locator.check(timeout=t)
            return {"strategy": resolved.strategy_used, "checked": True}

        return await self._run_action(session, "check", _impl)

    async def uncheck(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Uncheck a checkbox control."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            t = self._timeout(timeout_ms)
            if resolved.element_handle is not None:
                await resolved.element_handle.uncheck(timeout=t)
            else:
                assert resolved.locator is not None
                await resolved.locator.uncheck(timeout=t)
            return {"strategy": resolved.strategy_used, "checked": False}

        return await self._run_action(session, "uncheck", _impl)

    async def press_key(
        self,
        session: BrowserSession,
        key: str,
        *,
        locator: LocatorSpec | None = None,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Press a keyboard key on the page or on a specific element."""

        async def _impl() -> dict[str, Any]:
            if not key.strip():
                raise ValidationError("key must not be empty.")
            t = self._timeout(timeout_ms)
            if locator is not None:
                resolved = await self.locator_resolver.resolve(session, locator)
                if resolved.element_handle is not None:
                    await resolved.element_handle.press(key, timeout=t)
                else:
                    assert resolved.locator is not None
                    await resolved.locator.press(key, timeout=t)
                return {"key": key, "strategy": resolved.strategy_used}

            await session.page.keyboard.press(key)
            return {"key": key}

        return await self._run_action(session, "press_key", _impl)

    async def read_text(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Read visible text content from a unique element."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            t = self._timeout(timeout_ms)
            if resolved.element_handle is not None:
                text = await resolved.element_handle.inner_text()
            else:
                assert resolved.locator is not None
                text = await resolved.locator.inner_text(timeout=t)
            return {"strategy": resolved.strategy_used, "text": redact_sensitive_text(text)}

        return await self._run_action(session, "read_text", _impl)

    async def read_attribute(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        attribute: str,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Read an attribute from a unique element, redacting sensitive input values."""

        async def _impl() -> dict[str, Any]:
            if not attribute.strip():
                raise ValidationError("attribute name must not be empty.")
            resolved = await self.locator_resolver.resolve(session, locator)
            t = self._timeout(timeout_ms)

            is_sensitive = await self._is_sensitive_target(resolved)
            if resolved.element_handle is not None:
                val = await resolved.element_handle.get_attribute(attribute)
            else:
                assert resolved.locator is not None
                val = await resolved.locator.get_attribute(attribute, timeout=t)

            if is_sensitive and attribute.lower() == "value":
                val = "[REDACTED]"
            elif val is not None:
                val = redact_sensitive_text(val)

            return {"strategy": resolved.strategy_used, "attribute": attribute, "value": val}

        return await self._run_action(session, "read_attribute", _impl)

    @staticmethod
    async def _is_sensitive_target(resolved: ResolvedTarget) -> bool:
        script = """el => {
            const tag = el.tagName.toLowerCase();
            const t = (el.getAttribute('type') || '').toLowerCase();
            if (tag === 'input' && (t === 'password' || t === 'hidden')) return true;
            const hint = [el.name || '', el.id || '', el.getAttribute('aria-label') || ''].join(' ').toLowerCase();
            return /\\b(password|passwd|pwd|secret|token|api_key|apikey|auth)\\b/.test(hint);
        }"""
        try:
            if resolved.element_handle is not None:
                return bool(await resolved.element_handle.evaluate(script))
            if resolved.locator is not None:
                return bool(await resolved.locator.evaluate(script))
        except Exception:
            return False
        return False

    async def is_visible(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Check whether a unique element is currently visible."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            if resolved.element_handle is not None:
                visible = await resolved.element_handle.is_visible()
            else:
                assert resolved.locator is not None
                visible = await resolved.locator.is_visible(timeout=self._timeout(timeout_ms))
            return {"strategy": resolved.strategy_used, "visible": visible}

        return await self._run_action(session, "is_visible", _impl)

    async def is_enabled(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Check whether a unique element is enabled."""

        async def _impl() -> dict[str, Any]:
            resolved = await self.locator_resolver.resolve(session, locator)
            if resolved.element_handle is not None:
                enabled = await resolved.element_handle.is_enabled()
            else:
                assert resolved.locator is not None
                enabled = await resolved.locator.is_enabled(timeout=self._timeout(timeout_ms))
            return {"strategy": resolved.strategy_used, "enabled": enabled}

        return await self._run_action(session, "is_enabled", _impl)

    async def wait_for_element(
        self,
        session: BrowserSession,
        locator: LocatorSpec,
        *,
        state: Literal["visible", "attached", "hidden"] = "visible",
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Wait for an element matching LocatorSpec to enter the requested DOM state."""

        async def _impl() -> dict[str, Any]:
            strategy = await self.locator_resolver.wait_for(
                session,
                locator,
                state=state,
                timeout_ms=self._timeout(timeout_ms),
            )
            return {"strategy": strategy, "state": state}

        return await self._run_action(session, "wait_for_element", _impl)

    async def scroll(
        self,
        session: BrowserSession,
        *,
        scroll_x: int = 0,
        scroll_y: int = 500,
        locator: LocatorSpec | None = None,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Scroll an element into view or scroll the viewport by pixel offsets."""

        async def _impl() -> dict[str, Any]:
            if locator is not None:
                resolved = await self.locator_resolver.resolve(session, locator)
                t = self._timeout(timeout_ms)
                if resolved.element_handle is not None:
                    await resolved.element_handle.scroll_into_view_if_needed(timeout=t)
                else:
                    assert resolved.locator is not None
                    await resolved.locator.scroll_into_view_if_needed(timeout=t)
                return {"strategy": resolved.strategy_used, "scrolled_into_view": True}

            position: dict[str, int] = await session.page.evaluate(
                "([dx, dy]) => { window.scrollBy(dx, dy); return { x: Math.round(window.scrollX), y: Math.round(window.scrollY) }; }",
                [scroll_x, scroll_y],
            )
            return {"scroll_x": position["x"], "scroll_y": position["y"]}

        return await self._run_action(session, "scroll", _impl)

    async def reload(
        self,
        session: BrowserSession,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Reload the current page and invalidate stale element references."""

        async def _impl() -> dict[str, Any]:
            session.invalidate_observation(bump_generation=True)
            response = await session.page.reload(
                wait_until="load",
                timeout=self._timeout(timeout_ms, navigation=True),
            )
            return {
                "url": sanitise_url(session.page.url),
                "title": await session.page.title(),
                "status_code": response.status if response else None,
                "navigation_generation": session.navigation_generation,
            }

        return await self._run_action(session, "reload", _impl)

    async def go_back(
        self,
        session: BrowserSession,
        *,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Navigate backwards in session history and validate destination URL."""

        async def _impl() -> dict[str, Any]:
            session.last_security_violation = None
            session.invalidate_observation(bump_generation=True)
            response = await session.page.go_back(
                wait_until="load",
                timeout=self._timeout(timeout_ms, navigation=True),
            )
            if session.last_security_violation:
                raise TargetNotAuthorisedError(session.last_security_violation)
            final_url = session.page.url
            if final_url != "about:blank":
                await validate_target_url_async(final_url, self.settings)
            return {
                "navigated": response is not None,
                "url": sanitise_url(final_url) if final_url != "about:blank" else "about:blank",
                "title": await session.page.title(),
                "navigation_generation": session.navigation_generation,
            }

        return await self._run_action(session, "go_back", _impl)

    async def get_title(self, session: BrowserSession) -> BrowserActionResult:
        """Retrieve the current page title."""

        async def _impl() -> dict[str, Any]:
            return {"title": await session.page.title()}

        return await self._run_action(session, "get_title", _impl)

    async def get_url(self, session: BrowserSession) -> BrowserActionResult:
        """Retrieve the sanitised current page URL."""

        async def _impl() -> dict[str, Any]:
            raw = session.page.url
            return {"url": sanitise_url(raw) if raw != "about:blank" else "about:blank"}

        return await self._run_action(session, "get_url", _impl)

    async def capture_screenshot(
        self,
        session: BrowserSession,
        *,
        screenshot_type: ScreenshotType = "viewport",
        locator: LocatorSpec | None = None,
        timeout_ms: int | None = None,
    ) -> BrowserActionResult:
        """Capture a screenshot via ScreenshotService."""

        async def _impl() -> dict[str, Any]:
            metadata = await self.screenshot_service.capture(
                session,
                screenshot_type=screenshot_type,
                locator_spec=locator,
                timeout_ms=timeout_ms,
            )
            return metadata.model_dump(mode="json")

        return await self._run_action(session, "capture_screenshot", _impl)
