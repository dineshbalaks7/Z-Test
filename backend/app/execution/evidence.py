"""Minimal evidence capture interface reusing Module 2 screenshots and bounded monitors."""

from typing import Any

from app.core.config import Settings
from app.core.security import sanitise_url
from app.execution.schemas import AssertionEvaluationDetail, EvidenceBundleSchema
from app.utils.datetime import utc_now


class EvidenceCaptureService:
    """Captures sanitised execution evidence before browser cleanup (interface reserved for Module 9)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def capture_case_evidence(
        self,
        *,
        browser_adapter: Any,
        session_id: str | None,
        owner_id: str,
        execution_id: str,
        test_case_id: str,
        outcome: str,
        assertions: list[AssertionEvaluationDetail],
        net_since_seq: int = 0,
        console_since_seq: int = 0,
    ) -> EvidenceBundleSchema:
        """Capture configured failure/success screenshots plus correlated network/console references."""
        screenshots: list[dict[str, Any]] = []
        network_refs: list[dict[str, Any]] = []
        console_refs: list[dict[str, Any]] = []
        observed_elements: list[dict[str, Any]] = []
        current_url: str | None = None

        if session_id:
            try:
                url_res = await browser_adapter.execute_action(
                    session_id=session_id, owner_id=owner_id, action="get_url"
                )
                if url_res.get("status") == "success":
                    raw_u = str((url_res.get("data") or {}).get("url") or "")
                    current_url = sanitise_url(raw_u) if raw_u and raw_u != "about:blank" else raw_u
            except Exception:
                pass

            want_failure_shot = (
                self.settings.EXECUTION_CAPTURE_FAILURE_SCREENSHOT
                and outcome in {"failed", "automation_error", "blocked", "inconclusive"}
            )
            want_success_shot = self.settings.EXECUTION_CAPTURE_SUCCESS_SCREENSHOT and outcome == "passed"

            if want_failure_shot or want_success_shot:
                try:
                    shot = await browser_adapter.capture_screenshot_evidence(
                        session_id, owner_id=owner_id, screenshot_type="viewport"
                    )
                    if shot and shot.get("screenshot_id"):
                        screenshots.append(shot)
                except Exception:
                    pass

            if hasattr(browser_adapter, "get_network_events"):
                try:
                    events = await browser_adapter.get_network_events(
                        session_id, owner_id=owner_id, since_seq=net_since_seq
                    )
                    network_refs = [
                        e for e in events
                        if e.get("event_type") in {"http_error", "request_failed"}
                        or e.get("status_code", 0) >= 400
                    ][:20]
                except Exception:
                    pass

            if hasattr(browser_adapter, "get_console_events"):
                try:
                    cevents = await browser_adapter.get_console_events(
                        session_id, owner_id=owner_id, since_seq=console_since_seq
                    )
                    console_refs = [
                        e for e in cevents if e.get("event_type") in {"pageerror", "console_error"}
                    ][:20]
                except Exception:
                    pass

        for a in assertions:
            for ref in a.evidence_refs:
                if ref.get("kind") == "element":
                    observed_elements.append(ref)

        return EvidenceBundleSchema(
            execution_id=execution_id,
            test_case_id=test_case_id,
            captured_at=utc_now(),
            current_url=current_url,
            screenshots=screenshots,
            network_event_refs=network_refs,
            console_error_refs=console_refs,
            observed_elements=observed_elements,
            assertion_timestamps=[utc_now().isoformat()] if assertions else [],
        )
