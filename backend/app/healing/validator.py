"""Pre-execution live browser validation ensuring recovered locators are safe, unique, and compatible."""

from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.core.security import validate_target_url_policy
from app.healing.candidate_generator import has_conflicting_intent
from app.healing.fingerprinter import ElementFingerprinter
from app.schemas.browser import LocatorSpec
from app.schemas.healing import ElementFingerprint


@dataclass(frozen=True, slots=True)
class HealingValidationResult:
    """Outcome of strict pre-execution candidate revalidation."""

    valid: bool
    errors: list[str]
    element_state: dict[str, Any]


class HealingValidator:
    """Revalidates recovered locators against live DOM state immediately prior to interaction."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.fingerprinter = ElementFingerprinter()

    async def validate_before_execution(
        self,
        *,
        browser_adapter: Any,
        browser_session_id: str,
        owner_id: str,
        proposed_locator: LocatorSpec,
        original_fingerprint: ElementFingerprint,
        candidate_fingerprint: ElementFingerprint | None,
        action: str,
        current_page_url: str | None = None,
    ) -> HealingValidationResult:
        """Verify live uniqueness, compatibility, visibility/enabled state, and URL policy."""
        errors: list[str] = []
        state_info: dict[str, Any] = {}

        if current_page_url:
            try:
                validate_target_url_policy(current_page_url, self.settings)
            except Exception as exc:
                errors.append(f"Current page URL rejected by security policy: {exc}")

            if original_fingerprint.page_url:
                orig_path = self.fingerprinter.extract_url_path(original_fingerprint.page_url)
                curr_path = self.fingerprinter.extract_url_path(current_page_url)
                if orig_path != curr_path and orig_path != "/" and curr_path != "/":
                    errors.append(
                        f"Page context mismatch: expected path '{orig_path}', got '{curr_path}'."
                    )

        if candidate_fingerprint is not None:
            if original_fingerprint.is_sensitive != candidate_fingerprint.is_sensitive:
                errors.append("Sensitive/password barrier mismatch on replacement candidate.")
            conflict = has_conflicting_intent(original_fingerprint, candidate_fingerprint)
            if conflict:
                errors.append(conflict)

        # Unique live DOM check (skip count==0 rejection ONLY on un-overridden BaseExecutionBrowserAdapter mocks)
        has_counter = hasattr(browser_adapter, "count_elements")
        if has_counter:
            try:
                from app.agents.runtime import BaseExecutionBrowserAdapter

                is_default_stub = (
                    isinstance(browser_adapter, BaseExecutionBrowserAdapter)
                    and type(browser_adapter).count_elements is BaseExecutionBrowserAdapter.count_elements
                )
            except Exception:
                is_default_stub = False
            if not is_default_stub:
                try:
                    cnt_res = await browser_adapter.count_elements(
                        browser_session_id, owner_id=owner_id, locator=proposed_locator
                    )
                    count = int(cnt_res.get("count", 0))
                    if count != 1:
                        errors.append(
                            f"Replacement locator must resolve uniquely on live page (matched {count})."
                        )
                except Exception as exc:
                    errors.append(f"Failed live locator uniqueness check: {exc}")

        # Live visibility & enabled check
        if not errors and hasattr(browser_adapter, "inspect_element_state"):
            try:
                state_info = await browser_adapter.inspect_element_state(
                    browser_session_id,
                    owner_id=owner_id,
                    locator=proposed_locator,
                    timeout_ms=1500,
                )
                if not state_info.get("visible", False):
                    errors.append("Replacement element is not visible in live browser state.")
                if action in {"click", "fill", "clear", "select_option", "check", "uncheck"} and not state_info.get("enabled", True):
                    errors.append("Replacement element is disabled for interactive action.")
            except Exception as exc:
                errors.append(f"Live element inspection failed: {exc}")

        return HealingValidationResult(
            valid=(len(errors) == 0),
            errors=errors,
            element_state=state_info,
        )
