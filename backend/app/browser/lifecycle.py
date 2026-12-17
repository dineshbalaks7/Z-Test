"""Playwright and Chromium browser lifecycle management."""

import asyncio
import logging
from pathlib import Path
from typing import Literal

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from app.browser.base import BaseBrowserController, BrowserSessionConfig
from app.core.exceptions import BrowserUnavailableError

logger = logging.getLogger("ztest.browser.lifecycle")


class BrowserManager(BaseBrowserController):
    """Manages a shared Playwright Chromium instance with crash detection and safe restarts."""

    def __init__(self, config: BrowserSessionConfig) -> None:
        super().__init__(config)
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._crashed: bool = False
        self._started: bool = False

    async def startup(self) -> None:
        """Start Playwright and launch the shared Chromium browser instance."""
        async with self._lifecycle_lock:
            await self._start_unlocked()

    async def _start_unlocked(self) -> None:
        if self._browser is not None and self._browser.is_connected():
            return

        if self._playwright is None:
            self._playwright = await async_playwright().start()

        self._browser = await self._playwright.chromium.launch(
            headless=self.config.headless,
        )
        self._crashed = False
        self._started = True
        self._browser.on("disconnected", self._handle_browser_disconnected)

        logger.info(
            "Playwright Chromium browser started",
            extra={
                "headless": self.config.headless,
                "max_concurrent_sessions": self.config.max_concurrent_sessions,
            },
        )

    def _handle_browser_disconnected(self, _browser: Browser) -> None:
        """Mark unexpected Chromium disconnects as crashes for health reporting and recovery."""
        if self._started:
            self._crashed = True
            logger.error("Playwright Chromium browser disconnected unexpectedly")

    async def ensure_browser(self) -> Browser:
        """Return a healthy connected Chromium browser, restarting safely if crashed."""
        async with self._lifecycle_lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser

            if self._crashed:
                logger.warning("Restarting crashed Playwright Chromium browser")
            await self._cleanup_browser_only()
            await self._start_unlocked()
            if self._browser is None or not self._browser.is_connected():
                raise BrowserUnavailableError("Failed to start Playwright Chromium browser.")
            return self._browser

    async def new_isolated_context(
        self,
        *,
        viewport_width: int = 1280,
        viewport_height: int = 720,
        record_video_dir: Path | None = None,
        record_video_size: dict[str, int] | None = None,
    ) -> BrowserContext:
        """Create an isolated incognito-like BrowserContext from the shared Chromium instance."""
        browser = await self.ensure_browser()
        ctx_kwargs: dict[str, object] = {
            "viewport": {"width": viewport_width, "height": viewport_height},
            "accept_downloads": False,
            "ignore_https_errors": False,
        }
        if record_video_dir is not None:
            record_video_dir.mkdir(parents=True, exist_ok=True)
            ctx_kwargs["record_video_dir"] = str(record_video_dir)
            if record_video_size is not None:
                ctx_kwargs["record_video_size"] = record_video_size
        context = await browser.new_context(**ctx_kwargs)  # type: ignore[arg-type]
        context.set_default_navigation_timeout(self.config.navigation_timeout_ms)
        context.set_default_timeout(self.config.action_timeout_ms)
        return context

    async def restart(self) -> None:
        """Force a clean restart of the Chromium browser."""
        async with self._lifecycle_lock:
            logger.info("Restarting Playwright Chromium browser")
            await self._cleanup_browser_only()
            await self._start_unlocked()

    def is_healthy(self) -> bool:
        """Return True if Chromium is launched, connected, and not crashed."""
        return self._browser is not None and self._browser.is_connected() and not self._crashed

    def health_status(self) -> Literal["ok", "stopped", "error"]:
        """Return lifecycle health status for /api/v1/health."""
        if self._crashed:
            return "error"
        if self._browser is not None and self._browser.is_connected():
            return "ok"
        return "stopped"

    async def _cleanup_browser_only(self) -> None:
        self._started = False
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception as exc:
                logger.debug("Ignored error closing browser", extra={"error": str(exc)})
            self._browser = None

    async def close(self) -> None:
        """Gracefully close Chromium and stop the Playwright driver."""
        async with self._lifecycle_lock:
            await self._cleanup_browser_only()
            self._crashed = False
            if self._playwright is not None:
                try:
                    await self._playwright.stop()
                except Exception as exc:
                    logger.debug("Ignored error stopping Playwright", extra={"error": str(exc)})
                self._playwright = None
            logger.info("Playwright browser manager shut down cleanly")
