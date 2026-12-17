"""Level 1 deterministic locator recovery (no LLM calls, unique element resolution required)."""

from typing import Any

from app.healing.fingerprinter import ElementFingerprinter
from app.schemas.browser import LocatorSpec
from app.schemas.healing import ElementFingerprint


def _safe_css_escape(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


class DeterministicLocatorRecovery:
    """
    Attempts non-LLM Level 1 locator recovery via:
    1. Existing alternative locator candidates from discovery/test plan
    2. Fresh observation & brief wait for delayed rendering on original semantic locators
    3. Deterministic semantic locator reconstruction from the original ElementFingerprint
    """

    def __init__(self, fingerprinter: ElementFingerprinter | None = None) -> None:
        self.fingerprinter = fingerprinter or ElementFingerprinter()

    @staticmethod
    def build_deterministic_locators(fingerprint: ElementFingerprint) -> list[tuple[str, LocatorSpec]]:
        """Derive ordered stable LocatorSpec candidates from ElementFingerprint without XPath."""
        candidates: list[tuple[str, LocatorSpec]] = []
        seen: set[str] = set()

        def _add(label: str, spec: LocatorSpec) -> None:
            key = f"{spec.strategy}|{spec.value}|{spec.role}|{spec.name}|{spec.exact}"
            if key not in seen:
                seen.add(key)
                candidates.append((label, spec))

        # Priority 1: explicit alternative locator candidates from discovery / plan
        for raw in fingerprint.locator_candidates:
            try:
                if raw.get("strategy") == "ref_id":
                    continue
                _add("alternative_locator", LocatorSpec(**raw))
            except Exception:
                continue

        # Priority 2: stable data-testid / test_id
        if fingerprint.test_id:
            _add("fingerprint_test_id", LocatorSpec(strategy="test_id", value=fingerprint.test_id))

        # Priority 3: accessible role + name
        if fingerprint.semantic_role and fingerprint.accessible_name:
            _add(
                "fingerprint_role_name",
                LocatorSpec(
                    strategy="role",
                    role=fingerprint.semantic_role,
                    name=fingerprint.accessible_name,
                    exact=True,
                ),
            )

        # Priority 4: associated input label
        if fingerprint.associated_label:
            _add(
                "fingerprint_label",
                LocatorSpec(strategy="label", value=fingerprint.associated_label, exact=True),
            )

        # Priority 5: placeholder
        if fingerprint.placeholder:
            _add(
                "fingerprint_placeholder",
                LocatorSpec(strategy="placeholder", value=fingerprint.placeholder, exact=True),
            )

        # Priority 6: exact visible text for buttons/links
        if fingerprint.visible_text and (
            fingerprint.semantic_role in {"button", "link", "tab"}
            or fingerprint.html_tag in {"button", "a"}
        ):
            _add(
                "fingerprint_exact_text",
                LocatorSpec(strategy="text", value=fingerprint.visible_text, exact=True),
            )

        # Priority 7: scoped form / stable attributes CSS
        name_attr = fingerprint.stable_attributes.get("name")
        if name_attr and fingerprint.html_tag:
            scope = ""
            if fingerprint.form_context and fingerprint.form_context != "form":
                esc_form = _safe_css_escape(fingerprint.form_context)
                scope = f'form[id="{esc_form}"], form[name="{esc_form}"], form[data-testid="{esc_form}"] '
                # Only use simple single-selector scope: form[id="..."] name
                scope = f'form[id="{esc_form}"] '
            if scope:
                _add(
                    "scoped_form_name",
                    LocatorSpec(
                        strategy="css",
                        value=f'{scope}{fingerprint.html_tag}[name="{_safe_css_escape(name_attr)}"]',
                    ),
                )
            _add(
                "fingerprint_name_attr",
                LocatorSpec(
                    strategy="css",
                    value=f'{fingerprint.html_tag}[name="{_safe_css_escape(name_attr)}"]',
                ),
            )

        if fingerprint.html_id:
            _add(
                "fingerprint_html_id",
                LocatorSpec(strategy="css", value=f'#{_safe_css_escape(fingerprint.html_id)}'),
            )

        return candidates

    async def attempt(
        self,
        *,
        browser_adapter: Any,
        browser_session_id: str,
        owner_id: str,
        step: dict[str, Any],
        fingerprint: ElementFingerprint,
        failure_category: str,
    ) -> dict[str, Any] | None:
        """
        Try Level 1 deterministic recovery on live browser session.

        Returns dict `{strategy_name, locator_dict, confidence, message}` if a unique
        compatible locator resolves cleanly without executing actions; otherwise None.
        """
        original_loc = dict(step.get("locator") or {})

        # A. Stale ref or delayed rendering with original non-ref_id locator -> observe & bounded wait
        if failure_category in {"stale_element_reference", "locator_not_found", "action_timeout"}:
            if original_loc and original_loc.get("strategy") != "ref_id":
                try:
                    spec = LocatorSpec(**original_loc)
                    if hasattr(browser_adapter, "count_elements"):
                        cnt_res = await browser_adapter.count_elements(
                            browser_session_id, owner_id=owner_id, locator=spec
                        )
                        if int(cnt_res.get("count", 0)) == 1:
                            return {
                                "strategy_name": "reobserve_unique_original",
                                "healing_level": "level1_deterministic",
                                "locator": original_loc,
                                "confidence": 0.99,
                                "message": "Element resolved uniquely after page re-observation.",
                            }
                    wait_res = await browser_adapter.execute_action(
                        session_id=browser_session_id,
                        owner_id=owner_id,
                        action="wait_for_element",
                        locator=spec,
                        timeout_ms=1500,
                    )
                    if wait_res.get("status") == "success":
                        return {
                            "strategy_name": "delayed_render_wait",
                            "healing_level": "level1_deterministic",
                            "locator": original_loc,
                            "confidence": 0.97,
                            "message": "Delayed element became visible within bounded wait.",
                        }
                except Exception:
                    pass

        # B. Try deterministic alternative / semantic locators derived from discovery & fingerprint
        candidates = self.build_deterministic_locators(fingerprint)
        orig_key = f"{original_loc.get('strategy')}|{original_loc.get('value')}|{original_loc.get('role')}|{original_loc.get('name')}"

        for label, spec in candidates:
            cand_key = f"{spec.strategy}|{spec.value}|{spec.role}|{spec.name}"
            if cand_key == orig_key:
                continue
            try:
                if hasattr(browser_adapter, "count_elements"):
                    cnt_res = await browser_adapter.count_elements(
                        browser_session_id, owner_id=owner_id, locator=spec
                    )
                    if int(cnt_res.get("count", 0)) != 1:
                        continue
                # Also verify visibility/enabled if inspect_element_state is available
                if hasattr(browser_adapter, "inspect_element_state"):
                    info = await browser_adapter.inspect_element_state(
                        browser_session_id, owner_id=owner_id, locator=spec, timeout_ms=1500
                    )
                    if not info.get("visible", True):
                        continue
                    action = str(step.get("action") or "")
                    if action in {"click", "fill", "clear", "select_option", "check", "uncheck"} and not info.get("enabled", True):
                        continue
                else:
                    w = await browser_adapter.execute_action(
                        session_id=browser_session_id,
                        owner_id=owner_id,
                        action="wait_for_element",
                        locator=spec,
                        timeout_ms=1200,
                    )
                    if w.get("status") != "success":
                        continue

                level = (
                    "level1_alternative_locator"
                    if label == "alternative_locator"
                    else "level1_deterministic"
                )
                return {
                    "strategy_name": label,
                    "healing_level": level,
                    "locator": spec.model_dump(exclude_none=True),
                    "confidence": 0.96 if level == "level1_alternative_locator" else 0.94,
                    "message": f"Resolved unique compatible replacement via '{label}'.",
                }
            except Exception:
                continue

        return None
