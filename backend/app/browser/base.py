"""Foundational browser session configuration and controller contract."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class BrowserSessionConfig:
    """Configuration snapshot for Playwright browser lifecycle and sessions."""

    headless: bool
    navigation_timeout_ms: int
    action_timeout_ms: int
    max_concurrent_sessions: int
    session_idle_timeout_seconds: int
    max_console_events: int
    max_network_events: int
    observation_max_text_length: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "BrowserSessionConfig":
        """Build browser configuration from runtime settings."""
        nav_timeout = settings.BROWSER_NAVIGATION_TIMEOUT_MS or settings.BROWSER_TIMEOUT_MS
        return cls(
            headless=settings.BROWSER_HEADLESS,
            navigation_timeout_ms=nav_timeout,
            action_timeout_ms=settings.BROWSER_ACTION_TIMEOUT_MS,
            max_concurrent_sessions=settings.BROWSER_MAX_CONCURRENT_SESSIONS,
            session_idle_timeout_seconds=settings.BROWSER_SESSION_IDLE_TIMEOUT_SECONDS,
            max_console_events=settings.BROWSER_MAX_CONSOLE_EVENTS,
            max_network_events=settings.BROWSER_MAX_NETWORK_EVENTS,
            observation_max_text_length=settings.BROWSER_OBSERVATION_MAX_TEXT_LENGTH,
        )


class BaseBrowserController(ABC):
    """Abstract interface for Playwright browser lifecycle management."""

    def __init__(self, config: BrowserSessionConfig) -> None:
        self.config = config

    @abstractmethod
    async def close(self) -> None:
        """Release browser resources cleanly."""
