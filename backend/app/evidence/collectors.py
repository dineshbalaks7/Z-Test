"""Modular collectors for screenshots, video, Playwright traces, console, network, and DOM snapshots."""

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any
import uuid

from app.core.config import Settings
from app.core.security import sanitise_url
from app.evidence.redaction import RedactionService
from app.evidence.storage_manager import ArtifactStorageManager
from app.schemas.browser import ConsoleEvent, NetworkEvent

_POLLING_KEYWORDS = ("/health", "/heartbeat", "/poll", "/metrics", "/ping", "/keepalive")


@dataclass(slots=True)
class CollectedArtifactDescriptor:
    """In-memory descriptor returned by artifact collectors before DB commit."""

    artifact_type: str
    trigger_reason: str
    relative_path: str
    filename: str
    mime_type: str
    size_bytes: int
    sha256_checksum: str
    redacted: bool
    masked: bool
    sensitivity_level: str
    test_case_id: str | None = None
    step_order: int | None = None
    assertion_id: str | None = None
    healing_attempt_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class ScreenshotCollector:
    """Policy-driven screenshot collector delegating safely to BrowserAdapter / ScreenshotService."""

    def __init__(
        self,
        settings: Settings,
        storage: ArtifactStorageManager,
        redactor: RedactionService,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.redactor = redactor

    def should_capture(self, trigger_reason: str) -> bool:
        if not self.settings.EVIDENCE_ENABLED:
            return False
        mode = self.settings.EVIDENCE_SCREENSHOT_MODE
        if mode == "none":
            return False
        if mode == "all_steps":
            return True
        if mode == "failures_only":
            return trigger_reason in {"action_failure", "assertion_failure", "final_state_failure"}
        return trigger_reason in {
            "action_failure",
            "assertion_failure",
            "healing_before",
            "healing_after",
            "final_state",
            "final_state_failure",
            "element",
        }

    async def capture(
        self,
        *,
        browser_adapter: Any,
        browser_session_id: str,
        owner_id: str,
        application_id: str,
        execution_id: str,
        trigger_reason: str,
        screenshot_type: str = "viewport",
        locator: dict[str, Any] | None = None,
        test_case_id: str | None = None,
        step_order: int | None = None,
        assertion_id: str | None = None,
        healing_attempt_id: str | None = None,
        current_execution_bytes: int = 0,
    ) -> CollectedArtifactDescriptor:
        """Capture and store a screenshot artifact inside execution-scoped evidence storage."""
        shot_meta: dict[str, Any] | None = None
        if hasattr(browser_adapter, "capture_evidence_screenshot"):
            shot_meta = await browser_adapter.capture_evidence_screenshot(
                browser_session_id,
                owner_id=owner_id,
                screenshot_type=screenshot_type,
                locator_dict=locator,
                mask_sensitive=self.settings.EVIDENCE_SCREENSHOT_MASK_SENSITIVE,
                image_format=self.settings.EVIDENCE_SCREENSHOT_FORMAT,
            )
        elif hasattr(browser_adapter, "capture_screenshot"):
            shot_meta = await browser_adapter.capture_screenshot(
                browser_session_id,
                owner_id=owner_id,
                screenshot_type=screenshot_type,
            )
        if not shot_meta:
            raise RuntimeError("Browser adapter did not return screenshot metadata.")

        filename = str(shot_meta.get("filename") or "")
        mime_type = str(shot_meta.get("mime_type") or "image/png")
        masked = bool(shot_meta.get("masked", self.settings.EVIDENCE_SCREENSHOT_MASK_SENSITIVE))
        page_url, _ = self.redactor.redact_url(str(shot_meta.get("page_url") or ""))

        src_candidate = (
            Path(shot_meta["full_path"])
            if shot_meta.get("full_path")
            else (self.settings.storage_subdirs["screenshots"] / filename)
        )
        if src_candidate.is_file():
            _, rel_path, size_bytes, checksum = self.storage.adopt_existing_file(
                source_path=src_candidate,
                application_id=application_id,
                execution_id=execution_id,
                subdir="screenshots",
                filename=filename,
                move=False,
                current_execution_bytes=current_execution_bytes,
            )
        else:
            # Adapter unit-mock path without physical disk screenshot file
            payload = json.dumps(shot_meta, sort_keys=True, default=str).encode("utf-8")
            _, rel_path, size_bytes, checksum = self.storage.write_bytes_atomic(
                application_id=application_id,
                execution_id=execution_id,
                subdir="screenshots",
                filename=filename or f"mock_{uuid.uuid4().hex}.json",
                data=payload,
                current_execution_bytes=current_execution_bytes,
            )

        return CollectedArtifactDescriptor(
            artifact_type="screenshot",
            trigger_reason=trigger_reason,
            relative_path=rel_path,
            filename=Path(rel_path).name,
            mime_type=mime_type,
            size_bytes=size_bytes,
            sha256_checksum=checksum,
            redacted=True,
            masked=masked,
            sensitivity_level="sensitive",
            test_case_id=test_case_id,
            step_order=step_order,
            assertion_id=assertion_id,
            healing_attempt_id=healing_attempt_id,
            metadata={
                "screenshot_id": shot_meta.get("screenshot_id"),
                "screenshot_type": screenshot_type,
                "sensitive_mask_policy_enabled": self.settings.EVIDENCE_SCREENSHOT_MASK_SENSITIVE,
                "page_url": page_url,
            },
        )


class VideoCollector:
    """Manages finalized Playwright video recordings and fail-only retention cleanup."""

    def __init__(self, settings: Settings, storage: ArtifactStorageManager) -> None:
        self.settings = settings
        self.storage = storage

    def handle_finalized_video(
        self,
        *,
        video_path: Path | None,
        application_id: str,
        execution_id: str,
        has_failures: bool,
        current_execution_bytes: int = 0,
    ) -> tuple[CollectedArtifactDescriptor | None, int]:
        """Store video artifact or purge passed-execution recording if fail-only policy applies."""
        if video_path is None or not video_path.is_file():
            return None, 0

        retain_on_pass = self.settings.EVIDENCE_VIDEO_RETAIN_ON_PASS
        if not has_failures and not retain_on_pass:
            reclaimed = video_path.stat().st_size
            video_path.unlink(missing_ok=True)
            return None, reclaimed

        _, rel_path, size_bytes, checksum = self.storage.adopt_existing_file(
            source_path=video_path,
            application_id=application_id,
            execution_id=execution_id,
            subdir="video",
            filename=f"exec_{execution_id}_{video_path.name}",
            move=True,
            current_execution_bytes=current_execution_bytes,
        )
        return (
            CollectedArtifactDescriptor(
                artifact_type="video",
                trigger_reason="execution_video",
                relative_path=rel_path,
                filename=Path(rel_path).name,
                mime_type="video/webm",
                size_bytes=size_bytes,
                sha256_checksum=checksum,
                redacted=False,
                masked=False,
                sensitivity_level="restricted",
                metadata={
                    "warning": (
                        "Video recordings may capture unmasked on-screen secrets or PII; "
                        "restricted from standard bundles by default."
                    ),
                    "retained_due_to_failure": has_failures,
                },
            ),
            0,
        )


class TraceCollector:
    """Manages finalized Playwright trace ZIPs stored safely for local Trace Viewer inspection."""

    def __init__(self, settings: Settings, storage: ArtifactStorageManager) -> None:
        self.settings = settings
        self.storage = storage

    def handle_finalized_trace(
        self,
        *,
        trace_path: Path | None,
        application_id: str,
        execution_id: str,
        current_execution_bytes: int = 0,
    ) -> CollectedArtifactDescriptor | None:
        if trace_path is None or not trace_path.is_file():
            return None

        _, rel_path, size_bytes, checksum = self.storage.adopt_existing_file(
            source_path=trace_path,
            application_id=application_id,
            execution_id=execution_id,
            subdir="traces",
            filename=f"trace_{execution_id}.zip",
            move=True,
            current_execution_bytes=current_execution_bytes,
        )
        return CollectedArtifactDescriptor(
            artifact_type="trace",
            trigger_reason="execution_trace",
            relative_path=rel_path,
            filename=Path(rel_path).name,
            mime_type="application/zip",
            size_bytes=size_bytes,
            sha256_checksum=checksum,
            redacted=False,
            masked=False,
            sensitivity_level="restricted",
            metadata={
                "sources_included": self.settings.EVIDENCE_TRACE_SOURCES,
                "screenshots_included": self.settings.EVIDENCE_TRACE_SCREENSHOTS,
                "snapshots_included": self.settings.EVIDENCE_TRACE_SNAPSHOTS,
                "warning": "Playwright traces may contain sensitive DOM/network contents.",
            },
        )


class ConsoleCollector:
    """Collects, redacts, and normalizes deduplicated browser console and pageerror events."""

    def __init__(self, settings: Settings, redactor: RedactionService) -> None:
        self.settings = settings
        self.redactor = redactor

    def collect_since(
        self,
        raw_events: list[ConsoleEvent | dict[str, Any]],
        *,
        since_seq: int = 0,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        cap = self.settings.EVIDENCE_CONSOLE_MAX_EVENTS
        for item in raw_events:
            ev = item.model_dump(mode="json") if isinstance(item, ConsoleEvent) else dict(item)
            seq = int(ev.get("sequence_id") or 0)
            if since_seq > 0 and seq <= since_seq:
                continue
            msg, _ = self.redactor.redact_text(str(ev.get("message") or ""))
            src, _ = self.redactor.redact_url(ev.get("source"))
            purl, _ = self.redactor.redact_url(ev.get("page_url"))
            collected.append(
                {
                    "event_type": str(ev.get("event_type") or "console_error"),
                    "message": msg[:2000],
                    "source": src or None,
                    "line_number": ev.get("line_number"),
                    "page_url": purl or None,
                    "occurrence_count": int(ev.get("occurrence_count") or 1),
                    "first_seen_at": ev.get("first_seen_at") or ev.get("timestamp"),
                    "last_seen_at": ev.get("last_seen_at") or ev.get("timestamp"),
                    "sequence_id": seq,
                }
            )
            if len(collected) >= cap:
                break
        return collected


class NetworkCollector:
    """Collects, categorizes (expected vs unexpected errors), and redacts network telemetry."""

    def __init__(self, settings: Settings, redactor: RedactionService) -> None:
        self.settings = settings
        self.redactor = redactor

    @staticmethod
    def is_polling_request(endpoint_path: str, method: str) -> bool:
        low = (endpoint_path or "").lower()
        return method.upper() == "GET" and any(kw in low for kw in _POLLING_KEYWORDS)

    def collect_since(
        self,
        raw_events: list[NetworkEvent | dict[str, Any]],
        *,
        since_seq: int = 0,
        expected_error_endpoints: set[tuple[str, int]] | None = None,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        cap = self.settings.EVIDENCE_NETWORK_MAX_EVENTS
        exp_set = expected_error_endpoints or set()
        for item in raw_events:
            ev = item.model_dump(mode="json") if isinstance(item, NetworkEvent) else dict(item)
            seq = int(ev.get("sequence_id") or 0)
            if since_seq > 0 and seq <= since_seq:
                continue
            method = str(ev.get("method") or "GET").upper()
            raw_url = str(ev.get("url") or "")
            san_url, _ = self.redactor.redact_url(raw_url)
            ep = str(ev.get("endpoint_path") or "/")
            status = ev.get("status_code")
            ev_type = str(ev.get("event_type") or "http_response")

            expected_err = False
            if isinstance(status, int) and status >= 400:
                expected_err = any(
                    (exp_ep in ep or exp_ep in san_url) and status == exp_st
                    for exp_ep, exp_st in exp_set
                )
                status_category = "expected_http_error" if expected_err else "unexpected_http_error"
            elif ev_type == "request_cancelled":
                status_category = "cancelled"
            elif ev_type == "request_incomplete" or ev.get("incomplete"):
                status_category = "incomplete"
            elif ev_type == "request_failed":
                status_category = "transport_failure"
            elif isinstance(status, int) and 300 <= status < 400:
                status_category = "redirect"
            else:
                status_category = "success"

            fail_reason, _ = self.redactor.redact_text(ev.get("failure_reason"))
            redir_from, _ = self.redactor.redact_url(ev.get("redirect_from_url"))
            redir_to, _ = self.redactor.redact_url(ev.get("redirect_to_url"))
            page_url, _ = self.redactor.redact_url(ev.get("page_url"))

            collected.append(
                {
                    "request_id": ev.get("request_id"),
                    "method": method,
                    "sanitised_url": san_url or sanitise_url(raw_url),
                    "endpoint_path": ep[:512],
                    "resource_type": str(ev.get("resource_type") or "other"),
                    "status_code": status,
                    "status_category": status_category,
                    "expected_error": expected_err,
                    "is_background_polling": self.is_polling_request(ep, method),
                    "redirect_from_url": redir_from or None,
                    "redirect_to_url": redir_to or None,
                    "page_url": page_url or None,
                    "duration_ms": ev.get("duration_ms"),
                    "failure_reason": fail_reason or None,
                    "response_body_preview": None,  # Disabled by default; explicitly attached only if permitted
                    "started_at": ev.get("started_at"),
                    "completed_at": ev.get("completed_at"),
                    "sequence_id": seq,
                    "timestamp": ev.get("timestamp"),
                }
            )
            if len(collected) >= cap:
                break
        return collected


class DomSnapshotCollector:
    """Builds compact, strictly redacted DOM snapshots within configured byte limits."""

    def __init__(
        self,
        settings: Settings,
        storage: ArtifactStorageManager,
        redactor: RedactionService,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.redactor = redactor

    async def capture_snapshot(
        self,
        *,
        browser_adapter: Any,
        browser_session_id: str,
        owner_id: str,
        application_id: str,
        execution_id: str,
        test_case_id: str | None = None,
        step_order: int | None = None,
        page_fingerprint: str | None = None,
        trigger_reason: str = "dom_failure",
        current_execution_bytes: int = 0,
    ) -> tuple[dict[str, Any], CollectedArtifactDescriptor | None]:
        """Extract compact DOM observation, redact sensitive fields, and enforce max byte cap."""
        obs = await browser_adapter.observe(browser_session_id, owner_id=owner_id)
        max_bytes = self.settings.EVIDENCE_DOM_SNAPSHOT_MAX_BYTES

        raw_elements = list(obs.get("elements") or [])[:80]
        compact_elements: list[dict[str, Any]] = []
        for el in raw_elements:
            is_sens = bool(el.get("value_redacted", False) or el.get("input_type") == "password")
            compact_elements.append(
                {
                    "ref_id": el.get("ref_id"),
                    "tag": el.get("tag"),
                    "role": el.get("role"),
                    "category": el.get("category"),
                    "accessible_name": el.get("accessible_name"),
                    "label": el.get("label"),
                    "visible_text": "[REDACTED]" if is_sens else el.get("text"),
                    "input_type": el.get("input_type"),
                    "required": bool(el.get("required", False)),
                    "disabled": bool(el.get("disabled", False)),
                    "value_redacted": is_sens,
                    "form_context": el.get("form_context"),
                    "nearby_headings": list(el.get("nearby_headings") or [])[:2],
                }
            )

        snapshot_payload: dict[str, Any] = {
            "url": obs.get("url"),
            "title": obs.get("title"),
            "page_fingerprint": page_fingerprint,
            "headings": list(obs.get("headings") or [])[:20],
            "element_count": int(obs.get("element_count") or len(compact_elements)),
            "elements": compact_elements,
            "raw_html_included": False,
        }
        redacted_snapshot, redaction_summary = self.redactor.redact_payload(snapshot_payload)
        encoded = json.dumps(redacted_snapshot, sort_keys=True, default=str).encode("utf-8")
        truncated = False
        if len(encoded) > max_bytes:
            truncated = True
            # Shrink elements iteratively to respect max_bytes cleanly
            elems = list(redacted_snapshot.get("elements") or [])
            while len(encoded) > max_bytes and elems:
                elems.pop()
                redacted_snapshot["elements"] = elems
                redacted_snapshot["truncated"] = True
                encoded = json.dumps(redacted_snapshot, sort_keys=True, default=str).encode("utf-8")

        redacted_snapshot["truncated"] = truncated
        redacted_snapshot["redaction_summary"] = redaction_summary.model_dump(mode="json")

        _, rel_path, size_bytes, checksum = self.storage.write_bytes_atomic(
            application_id=application_id,
            execution_id=execution_id,
            subdir="dom_snapshots",
            filename=f"dom_{test_case_id or 'exec'}_step{step_order or 0}_{uuid.uuid4().hex[:8]}.json",
            data=encoded,
            current_execution_bytes=current_execution_bytes,
        )
        art = CollectedArtifactDescriptor(
            artifact_type="dom_snapshot",
            trigger_reason=trigger_reason,
            relative_path=rel_path,
            filename=Path(rel_path).name,
            mime_type="application/json",
            size_bytes=size_bytes,
            sha256_checksum=checksum,
            redacted=True,
            masked=False,
            sensitivity_level="standard",
            test_case_id=test_case_id,
            step_order=step_order,
            metadata={"truncated": truncated, "page_url": redacted_snapshot.get("url")},
        )
        return redacted_snapshot, art
