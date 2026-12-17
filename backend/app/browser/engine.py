"""Unified BrowserEngine facade coordinating lifecycle, sessions, observation, actions, and screenshots."""

from app.browser.actions import BrowserActionService
from app.browser.base import BrowserSessionConfig
from app.browser.inspection import BrowserInspectionService
from app.browser.lifecycle import BrowserManager
from app.browser.locators import LocatorResolver
from app.browser.observation import PageObserver
from app.browser.screenshots import ScreenshotService
from app.browser.session import BrowserSessionManager
from app.core.config import Settings


class BrowserEngine:
    """High-level coordinator for Z-Test browser automation components."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.config = BrowserSessionConfig.from_settings(settings)
        self.browser_manager = BrowserManager(self.config)
        self.session_manager = BrowserSessionManager(self.browser_manager, settings)
        self.locator_resolver = LocatorResolver()
        self.observer = PageObserver(settings)
        self.screenshot_service = ScreenshotService(settings, self.locator_resolver)
        self.inspector = BrowserInspectionService(settings, self.locator_resolver)
        self.actions = BrowserActionService(
            settings,
            self.locator_resolver,
            self.screenshot_service,
        )

    async def startup(self) -> None:
        """Start Chromium browser lifecycle and background idle session cleanup."""
        await self.browser_manager.startup()
        self.session_manager.start_cleanup_loop()

    async def shutdown(self) -> None:
        """Terminate all browser sessions and shut down Playwright cleanly."""
        await self.session_manager.shutdown()
        await self.browser_manager.close()
