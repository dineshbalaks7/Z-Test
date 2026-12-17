"""Browser automation engine package."""

from app.browser.actions import BrowserActionService
from app.browser.base import BaseBrowserController, BrowserSessionConfig
from app.browser.engine import BrowserEngine
from app.browser.lifecycle import BrowserManager
from app.browser.locators import LocatorResolver
from app.browser.monitors import ConsoleMonitor, NetworkMonitor
from app.browser.observation import PageObserver
from app.browser.screenshots import ScreenshotService
from app.browser.session import BrowserSession, BrowserSessionManager

__all__ = [
    "BaseBrowserController",
    "BrowserActionService",
    "BrowserEngine",
    "BrowserManager",
    "BrowserSession",
    "BrowserSessionConfig",
    "BrowserSessionManager",
    "ConsoleMonitor",
    "LocatorResolver",
    "NetworkMonitor",
    "PageObserver",
    "ScreenshotService",
]
