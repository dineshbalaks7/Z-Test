"""In-memory active EvidenceSessionManager coordinating step boundaries and timelines."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.evidence.redaction import RedactionService
from app.evidence.timeline import TimelineBuilder
from app.schemas.evidence import EvidenceSessionPolicy


@dataclass
class ActiveEvidenceSession:
    """In-memory runtime state for an open execution evidence capture session."""

    evidence_session_id: str
    execution_id: str
    application_id: str
    owner_id: str
    policy: EvidenceSessionPolicy
    timeline: TimelineBuilder
    browser_session_id: str | None = None
    trace_output_path: Path | None = None
    last_net_seq: int = 0
    last_console_seq: int = 0
    current_storage_bytes: int = 0
    quota_breached: bool = False
    step_windows_by_case: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    pending_timeline_events: list[dict[str, Any]] = field(default_factory=list)


class EvidenceSessionManager:
    """Tracks active execution evidence sessions cleanly across test runs."""

    def __init__(self, settings: Settings, redactor: RedactionService) -> None:
        self.settings = settings
        self.redactor = redactor
        self._sessions: dict[str, ActiveEvidenceSession] = {}

    def resolve_policy(self, overrides: dict[str, Any] | None = None) -> EvidenceSessionPolicy:
        raw = {
            "enabled": self.settings.EVIDENCE_ENABLED,
            "screenshot_mode": self.settings.EVIDENCE_SCREENSHOT_MODE,
            "screenshot_format": self.settings.EVIDENCE_SCREENSHOT_FORMAT,
            "full_page_on_failure": self.settings.EVIDENCE_SCREENSHOT_FULL_PAGE_ON_FAILURE,
            "mask_sensitive_elements": self.settings.EVIDENCE_SCREENSHOT_MASK_SENSITIVE,
            "video_enabled": self.settings.EVIDENCE_VIDEO_ENABLED,
            "video_retain_on_pass": self.settings.EVIDENCE_VIDEO_RETAIN_ON_PASS,
            "video_width": self.settings.EVIDENCE_VIDEO_WIDTH,
            "video_height": self.settings.EVIDENCE_VIDEO_HEIGHT,
            "trace_enabled": self.settings.EVIDENCE_TRACE_ENABLED,
            "trace_screenshots": self.settings.EVIDENCE_TRACE_SCREENSHOTS,
            "trace_snapshots": self.settings.EVIDENCE_TRACE_SNAPSHOTS,
            "trace_sources": self.settings.EVIDENCE_TRACE_SOURCES,
            "capture_network_bodies": self.settings.EVIDENCE_NETWORK_CAPTURE_BODIES,
            "capture_console_info": self.settings.EVIDENCE_CONSOLE_CAPTURE_INFO_LOGS,
            "include_raw_html": self.settings.EVIDENCE_DOM_SNAPSHOT_INCLUDE_RAW_HTML,
        }
        if overrides:
            for k, v in overrides.items():
                if v is not None and k in raw:
                    raw[k] = v
        return EvidenceSessionPolicy(**raw)

    def register(self, active: ActiveEvidenceSession) -> None:
        self._sessions[active.execution_id] = active

    def get(self, execution_id: str) -> ActiveEvidenceSession | None:
        return self._sessions.get(execution_id)

    def unregister(self, execution_id: str) -> ActiveEvidenceSession | None:
        return self._sessions.pop(execution_id, None)

    def active_execution_ids(self) -> set[str]:
        return set(self._sessions.keys())
