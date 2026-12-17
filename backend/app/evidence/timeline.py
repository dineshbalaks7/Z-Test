"""Chronological execution timeline builder with UTC timestamps and monotonic sequence IDs."""

from datetime import datetime
import time
from typing import Any

from app.core.config import Settings
from app.evidence.redaction import RedactionService
from app.utils.datetime import utc_now


class TimelineBuilder:
    """Maintains an ordered execution timeline using monotonic sequence IDs to break timestamp ties."""

    def __init__(self, settings: Settings, redactor: RedactionService) -> None:
        self.settings = settings
        self.redactor = redactor
        self._seq: int = 0

    def next_sequence(self) -> int:
        self._seq += 1
        return self._seq

    def build_entry(
        self,
        *,
        event_type: str,
        summary: str,
        severity: str = "info",
        association_type: str = "direct",
        test_case_id: str | None = None,
        step_order: int | None = None,
        assertion_id: str | None = None,
        healing_attempt_id: str | None = None,
        timestamp_utc: datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Construct a redacted timeline entry ordered by UTC time + monotonic sequence_id."""
        clean_summary, _ = self.redactor.redact_text(summary)
        clean_meta, _ = self.redactor.redact_payload(metadata or {})
        return {
            "event_type": event_type,
            "severity": severity,
            "summary": clean_summary[:1000],
            "association_type": association_type,
            "test_case_id": test_case_id,
            "step_order": step_order,
            "assertion_id": assertion_id,
            "healing_attempt_id": healing_attempt_id,
            "timestamp_utc": timestamp_utc or utc_now(),
            "monotonic_ns": time.monotonic_ns(),
            "sequence_id": self.next_sequence(),
            "metadata_json": clean_meta,
        }
