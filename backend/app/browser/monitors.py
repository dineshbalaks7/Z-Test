"""Bounded per-session network and console event monitors with sequence correlation and clean detach."""

import asyncio
from collections import deque
from datetime import datetime
import logging
import time
from urllib.parse import urlparse
import uuid

from playwright.async_api import ConsoleMessage, Error as PlaywrightError, Page, Request, Response

from app.core.security import redact_sensitive_text, sanitise_url
from app.schemas.browser import ConsoleEvent, NetworkEvent
from app.utils.datetime import utc_now

logger = logging.getLogger("ztest.browser.monitors")

_CANCELLED_REASONS = ("err_aborted", "aborted", "cancelled", "canceled", "blockedbyclient")


class NetworkMonitor:
    """Captures network failures, HTTP responses, redirects, and incomplete requests cleanly."""

    def __init__(
        self,
        max_events: int = 200,
        *,
        capture_bodies: bool = False,
        max_body_bytes: int = 2048,
    ) -> None:
        self._error_events: deque[NetworkEvent] = deque(maxlen=max_events)
        self._all_events: deque[NetworkEvent] = deque(maxlen=max(max_events, 500))
        self._body_previews: dict[int, str] = {}
        self._capture_bodies = bool(capture_bodies)
        self._max_body_bytes = max(128, int(max_body_bytes))
        self._seq: int = 0
        self._attached_page_ids: set[int] = set()
        self._in_flight: dict[int, dict[str, object]] = {}

    def attach(self, page: Page) -> None:
        """Attach Playwright request/response listeners idempotently to prevent duplicates."""
        pid = id(page)
        if pid in self._attached_page_ids:
            return
        page.on("request", self._on_request)
        page.on("requestfailed", self._on_request_failed)
        page.on("response", self._on_response)
        self._attached_page_ids.add(pid)

    def detach(self, page: Page) -> None:
        """Detach listeners cleanly during session cleanup to avoid memory leaks."""
        pid = id(page)
        if pid not in self._attached_page_ids:
            return
        for ev_name, handler in (
            ("request", self._on_request),
            ("requestfailed", self._on_request_failed),
            ("response", self._on_response),
        ):
            try:
                page.remove_listener(ev_name, handler)
            except Exception:
                pass
        self._attached_page_ids.discard(pid)

    def current_sequence(self) -> int:
        """Return monotonic event sequence cursor for step/test boundary correlation."""
        return self._seq

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    @staticmethod
    def _endpoint_path(raw_url: str) -> str:
        try:
            return urlparse(raw_url).path or "/"
        except Exception:
            return "/"

    def _on_request(self, request: Request) -> None:
        if request.url == "about:blank":
            return
        req_obj_id = id(request)
        redirect_from: str | None = None
        try:
            if request.redirected_from is not None:
                redirect_from = sanitise_url(request.redirected_from.url)
        except Exception:
            redirect_from = None
        page_url: str | None = None
        try:
            page_url = sanitise_url(request.frame.page.url) if request.frame else None
        except Exception:
            page_url = None
        self._in_flight[req_obj_id] = {
            "request_id": uuid.uuid4().hex,
            "method": request.method.upper(),
            "url": sanitise_url(request.url),
            "endpoint_path": self._endpoint_path(request.url),
            "resource_type": request.resource_type,
            "started_perf": time.perf_counter(),
            "started_at": utc_now(),
            "redirect_from_url": redirect_from,
            "page_url": page_url,
        }

    def _pop_in_flight(self, request: Request) -> dict[str, object]:
        meta = self._in_flight.pop(id(request), None)
        if meta is not None:
            return meta
        return {
            "request_id": uuid.uuid4().hex,
            "method": request.method.upper(),
            "url": sanitise_url(request.url),
            "endpoint_path": self._endpoint_path(request.url),
            "resource_type": request.resource_type,
            "started_perf": None,
            "started_at": utc_now(),
            "redirect_from_url": None,
            "page_url": None,
        }

    def _on_request_failed(self, request: Request) -> None:
        seq = self._next_seq()
        meta = self._pop_in_flight(request)
        now = utc_now()
        reason_raw = request.failure or "Request failed"
        reason_lower = reason_raw.lower()
        is_cancelled = any(tok in reason_lower for tok in _CANCELLED_REASONS)
        duration_ms = self._extract_duration_ms(request)
        if duration_ms is None and meta.get("started_perf") is not None:
            duration_ms = round(max(0.0, (time.perf_counter() - float(meta["started_perf"])) * 1000.0), 2)

        event = NetworkEvent(
            event_type="request_cancelled" if is_cancelled else "request_failed",
            request_id=str(meta["request_id"]),
            method=str(meta["method"]),
            url=sanitise_url(request.url),
            endpoint_path=str(meta["endpoint_path"]),
            status_code=None,
            status_category="cancelled" if is_cancelled else "transport_failure",
            resource_type=request.resource_type,
            failure_reason=redact_sensitive_text(reason_raw),
            redirect_from_url=meta.get("redirect_from_url"),  # type: ignore[arg-type]
            page_url=meta.get("page_url"),  # type: ignore[arg-type]
            duration_ms=duration_ms,
            started_at=meta.get("started_at"),  # type: ignore[arg-type]
            completed_at=now,
            incomplete=False,
            sequence_id=seq,
            timestamp=now,
        )
        if event.event_type == "request_failed":
            self._error_events.append(event)
        else:
            # Cancelled/aborted requests are tracked separately unless inspected via list_all_events
            self._error_events.append(event)
        self._all_events.append(event)

    def _on_response(self, response: Response) -> None:
        seq = self._next_seq()
        request = response.request
        meta = self._pop_in_flight(request)
        now = utc_now()
        duration_ms = self._extract_duration_ms(request)
        if duration_ms is None and meta.get("started_perf") is not None:
            duration_ms = round(max(0.0, (time.perf_counter() - float(meta["started_perf"])) * 1000.0), 2)
        is_error = response.status >= 400
        redirect_to: str | None = None
        if 300 <= response.status < 400:
            try:
                loc = (response.headers or {}).get("location")
                if loc:
                    redirect_to = sanitise_url(loc)
            except Exception:
                redirect_to = None

        status_cat = (
            "http_error"
            if is_error
            else ("redirect" if 300 <= response.status < 400 else "success")
        )
        event = NetworkEvent(
            event_type="http_error" if is_error else "http_response",
            request_id=str(meta["request_id"]),
            method=request.method.upper(),
            url=sanitise_url(response.url),
            endpoint_path=self._endpoint_path(response.url),
            status_code=response.status,
            status_category=status_cat,
            resource_type=request.resource_type,
            failure_reason=None,
            redirect_from_url=meta.get("redirect_from_url"),  # type: ignore[arg-type]
            redirect_to_url=redirect_to,
            page_url=meta.get("page_url"),  # type: ignore[arg-type]
            duration_ms=duration_ms,
            started_at=meta.get("started_at"),  # type: ignore[arg-type]
            completed_at=now,
            incomplete=False,
            sequence_id=seq,
            timestamp=now,
        )
        if is_error:
            self._error_events.append(event)
        self._all_events.append(event)

        # Disabled by default; only captures redacted text/JSON previews when explicitly enabled.
        if self._capture_bodies and request.resource_type in {"xhr", "fetch"}:
            try:
                content_type = (response.headers or {}).get("content-type", "").lower()
            except Exception:
                content_type = ""
            if any(t in content_type for t in ("application/json", "text/plain")):
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(self._capture_bounded_body_preview(seq, response))
                except RuntimeError:
                    pass

    def finalize_incomplete_requests(self) -> list[NetworkEvent]:
        """Record any remaining in-flight requests when browser context closes."""
        recorded: list[NetworkEvent] = []
        now = utc_now()
        while self._in_flight:
            _, meta = self._in_flight.popitem()
            seq = self._next_seq()
            dur = (
                round(max(0.0, (time.perf_counter() - float(meta["started_perf"])) * 1000.0), 2)
                if meta.get("started_perf") is not None
                else None
            )
            ev = NetworkEvent(
                event_type="request_incomplete",
                request_id=str(meta["request_id"]),
                method=str(meta["method"]),
                url=str(meta["url"]),
                endpoint_path=str(meta["endpoint_path"]),
                status_code=None,
                status_category="incomplete",
                resource_type=str(meta["resource_type"]),
                failure_reason="Request did not complete before browser session closed.",
                redirect_from_url=meta.get("redirect_from_url"),  # type: ignore[arg-type]
                page_url=meta.get("page_url"),  # type: ignore[arg-type]
                duration_ms=dur,
                started_at=meta.get("started_at"),  # type: ignore[arg-type]
                completed_at=now,
                incomplete=True,
                sequence_id=seq,
                timestamp=now,
            )
            self._all_events.append(ev)
            recorded.append(ev)
        return recorded

    async def _capture_bounded_body_preview(self, seq: int, response: Response) -> None:
        try:
            raw = await response.text()
        except Exception:
            return
        if not raw:
            return
        redacted = redact_sensitive_text(raw[: self._max_body_bytes])
        self._body_previews[seq] = redacted
        if len(self._body_previews) > 100:
            oldest = next(iter(self._body_previews))
            self._body_previews.pop(oldest, None)

    @staticmethod
    def _extract_duration_ms(request: Request) -> float | None:
        try:
            timing = request.timing
            if not isinstance(timing, dict):
                return None
            response_end = timing.get("responseEnd", -1)
            if isinstance(response_end, (int, float)) and response_end >= 0:
                return round(float(response_end), 2)
        except Exception:
            return None
        return None

    def list_events(self) -> list[NetworkEvent]:
        """Return captured HTTP 4xx/5xx, cancelled, and request_failed events (Module 2 contract)."""
        return list(self._error_events)

    def list_all_events(self, *, since_seq: int = 0) -> list[NetworkEvent]:
        """Return all captured HTTP responses, redirects, failures, and incomplete requests."""
        if since_seq <= 0:
            return list(self._all_events)
        return [e for e in self._all_events if (e.sequence_id or 0) > since_seq]

    def get_redacted_body_preview(self, sequence_id: int | None) -> str | None:
        """Return strictly redacted, size-capped in-memory response preview if explicitly enabled."""
        if not self._capture_bodies or sequence_id is None:
            return None
        return self._body_previews.get(sequence_id)

    def clear(self) -> None:
        """Clear captured events."""
        self._error_events.clear()
        self._all_events.clear()
        self._body_previews.clear()
        self._in_flight.clear()


class ConsoleMonitor:
    """Captures JavaScript page errors and console messages in a bounded, deduplicated buffer."""

    def __init__(self, max_events: int = 200, *, capture_info_logs: bool = False) -> None:
        self._events: deque[ConsoleEvent] = deque(maxlen=max_events)
        self._capture_info_logs = bool(capture_info_logs)
        self._seq: int = 0
        self._attached_page_ids: set[int] = set()
        self._current_page_url: str | None = None

    def attach(self, page: Page) -> None:
        """Attach Playwright pageerror and console listeners idempotently."""
        pid = id(page)
        if pid in self._attached_page_ids:
            return
        try:
            self._current_page_url = sanitise_url(page.url) if page.url != "about:blank" else None
        except Exception:
            self._current_page_url = None
        page.on("pageerror", self._on_page_error)
        page.on("console", self._on_console)
        self._attached_page_ids.add(pid)

    def detach(self, page: Page) -> None:
        """Detach console listeners cleanly during session cleanup."""
        pid = id(page)
        if pid not in self._attached_page_ids:
            return
        for ev_name, handler in (("pageerror", self._on_page_error), ("console", self._on_console)):
            try:
                page.remove_listener(ev_name, handler)
            except Exception:
                pass
        self._attached_page_ids.discard(pid)

    def set_page_url(self, page_url: str | None) -> None:
        """Update tracked sanitised page URL on navigation transitions."""
        self._current_page_url = sanitise_url(page_url) if page_url and page_url != "about:blank" else None

    def current_sequence(self) -> int:
        """Return monotonic console event cursor."""
        return self._seq

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _append_or_deduplicate(
        self,
        *,
        event_type: str,
        message: str,
        source: str | None,
        line_number: int | None,
    ) -> None:
        seq = self._next_seq()
        now = utc_now()
        page_url = self._current_page_url
        for idx, existing in enumerate(self._events):
            if (
                existing.event_type == event_type
                and existing.message == message
                and existing.source == source
                and existing.page_url == page_url
            ):
                updated = existing.model_copy(
                    update={
                        "occurrence_count": existing.occurrence_count + 1,
                        "last_seen_at": now,
                        "sequence_id": seq,
                    }
                )
                self._events[idx] = updated
                return

        self._events.append(
            ConsoleEvent(
                event_type=event_type,  # type: ignore[arg-type]
                message=message,
                source=source,
                line_number=line_number,
                page_url=page_url,
                occurrence_count=1,
                first_seen_at=now,
                last_seen_at=now,
                sequence_id=seq,
                timestamp=now,
            )
        )

    def _on_page_error(self, error: PlaywrightError) -> None:
        message = redact_sensitive_text(str(error))
        self._append_or_deduplicate(
            event_type="pageerror",
            message=message,
            source="pageerror",
            line_number=None,
        )

    def _on_console(self, message: ConsoleMessage) -> None:
        msg_type = message.type.lower()
        if msg_type == "error":
            event_type = "console_error"
        elif msg_type == "warning":
            event_type = "console_warning"
        elif self._capture_info_logs and msg_type in {"log", "info"}:
            event_type = "console_log" if msg_type == "log" else "console_info"
        else:
            return

        location = message.location or {}
        source_url = sanitise_url(str(location.get("url", ""))) if location.get("url") else None
        line_num = (
            int(location["lineNumber"])
            if isinstance(location.get("lineNumber"), int)
            else None
        )
        if source_url and source_url != "about:blank":
            self._current_page_url = self._current_page_url or source_url

        self._append_or_deduplicate(
            event_type=event_type,
            message=redact_sensitive_text(message.text),
            source=source_url,
            line_number=line_num,
        )

    def list_events(self, *, since_seq: int = 0, include_info: bool = False) -> list[ConsoleEvent]:
        """Return captured console events, optionally including log/info levels."""
        items = list(self._events)
        if not include_info:
            items = [e for e in items if e.event_type in {"pageerror", "console_error", "console_warning"}]
        if since_seq <= 0:
            return items
        return [e for e in items if (e.sequence_id or 0) > since_seq]

    def clear(self) -> None:
        """Clear captured events."""
        self._events.clear()
