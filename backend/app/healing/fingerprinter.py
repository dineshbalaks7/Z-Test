"""Element fingerprinting from Module 2 observations, Module 3 discovery, and test plan steps."""

from typing import Any
from urllib.parse import urlparse

from app.core.security import redact_sensitive_text, sanitise_url
from app.schemas.healing import ElementFingerprint


def locator_key(locator: dict[str, Any] | None) -> str:
    """Canonical deterministic key representing a LocatorSpec for memory lookup & audit."""
    if not locator:
        return "none"
    strat = str(locator.get("strategy") or "auto")
    parts = [strat]
    for k in ("value", "role", "name", "ref_id", "exact"):
        v = locator.get(k)
        if v is not None and v != "":
            parts.append(f"{k}={v}")
    return "|".join(parts)[:256]


class ElementFingerprinter:
    """Builds normalised, redacted ElementFingerprint objects excluding XPath and screen coordinates."""

    def from_observed_element(
        self,
        el: dict[str, Any],
        *,
        page_url: str | None = None,
        page_id: str | None = None,
        action_intent: str | None = None,
    ) -> ElementFingerprint:
        """Build a fingerprint directly from a compact PageObserver element dictionary."""
        is_sens = bool(el.get("value_redacted", False))
        stable_raw = dict(el.get("stable_attributes") or {})
        stable_clean = {
            str(k): (
                "[REDACTED]"
                if (is_sens and str(k).lower() in {"value", "defaultvalue"})
                else redact_sensitive_text(str(v))[:160]
            )
            for k, v in stable_raw.items()
            if k and v is not None
        }
        return ElementFingerprint(
            element_id=el.get("element_id") or el.get("test_id") or el.get("html_id"),
            html_tag=el.get("tag"),
            semantic_role=el.get("role"),
            accessible_name=(
                redact_sensitive_text(str(el["accessible_name"]))[:160]
                if el.get("accessible_name")
                else None
            ),
            visible_text=(
                None
                if (is_sens and el.get("tag") == "input")
                else (redact_sensitive_text(str(el["text"]))[:160] if el.get("text") else None)
            ),
            associated_label=(
                redact_sensitive_text(str(el["label"]))[:160] if el.get("label") else None
            ),
            placeholder=(
                redact_sensitive_text(str(el["placeholder"]))[:160] if el.get("placeholder") else None
            ),
            html_id=el.get("html_id"),
            test_id=el.get("test_id"),
            input_type=el.get("input_type"),
            stable_attributes=stable_clean,
            form_context=el.get("form_context"),
            parent_container=el.get("parent_container"),
            nearby_headings=[redact_sensitive_text(str(h))[:120] for h in (el.get("nearby_headings") or [])[:3]],
            page_id=page_id,
            page_url=sanitise_url(page_url) if page_url else None,
            frame_context=el.get("frame_context") or "main",
            original_action_intent=action_intent,
            locator_candidates=list(el.get("locator_candidates") or []),
            is_sensitive=is_sens,
        )

    def from_step_and_context(
        self,
        *,
        step: dict[str, Any],
        discovered_elements: dict[str, dict[str, Any]] | None = None,
        prior_observation: dict[str, Any] | None = None,
        page_id: str | None = None,
        page_url: str | None = None,
    ) -> ElementFingerprint:
        """
        Reconstruct the best available ElementFingerprint for a failed step using
        step metadata, Module 3 discovered element evidence, and prior page observation.
        """
        embedded = step.get("element_fingerprint")
        if isinstance(embedded, dict) and embedded:
            return ElementFingerprint.model_validate(embedded)

        locator = dict(step.get("locator") or {})
        action = str(step.get("action") or "")
        strategy = str(locator.get("strategy") or "auto")
        val = str(locator.get("value") or "").strip() or None
        role = str(locator.get("role") or "").strip() or None
        name = str(locator.get("name") or "").strip() or None

        # Lookup Module 3 discovered element if referenced by element_id / element_key
        disc_el: dict[str, Any] = {}
        ref_key = step.get("element_id") or step.get("element_key") or step.get("target_element_id")
        if discovered_elements and ref_key and str(ref_key) in discovered_elements:
            disc_el = dict(discovered_elements[str(ref_key)])

        obs_el: dict[str, Any] = {}
        if prior_observation and isinstance(prior_observation.get("elements"), list):
            for el in prior_observation["elements"]:
                if locator.get("ref_id") and el.get("ref_id") == locator.get("ref_id"):
                    obs_el = el
                    break
                if strategy == "test_id" and val and el.get("test_id") == val:
                    obs_el = el
                    break

        merged_tag = disc_el.get("tag") or obs_el.get("tag")
        merged_role = role or disc_el.get("role") or obs_el.get("role")
        merged_name = name or disc_el.get("accessible_name") or obs_el.get("accessible_name")
        merged_label = disc_el.get("label") or obs_el.get("label") or (val if strategy == "label" else None)
        merged_text = disc_el.get("text") or obs_el.get("text") or (val if strategy == "text" else None)
        merged_placeholder = disc_el.get("placeholder") or obs_el.get("placeholder") or (
            val if strategy == "placeholder" else None
        )
        merged_test_id = disc_el.get("test_id") or obs_el.get("test_id") or (
            val if strategy == "test_id" else None
        )
        merged_html_id = disc_el.get("html_id") or obs_el.get("html_id")
        if not merged_html_id and strategy == "css" and val and val.startswith("#") and " " not in val:
            merged_html_id = val[1:]

        # Infer accessible name/text from role+name or description safely if absent
        if not merged_name and merged_label:
            merged_name = merged_label
        if not merged_name and merged_text:
            merged_name = merged_text
        if not merged_role:
            if action in {"fill", "clear"}:
                merged_role = "textbox"
            elif action in {"select_option"}:
                merged_role = "combobox"
            elif action in {"check", "uncheck"}:
                merged_role = "checkbox"

        cands: list[dict[str, Any]] = []
        for src_cands in (step.get("alternative_locators"), disc_el.get("locator_candidates"), obs_el.get("locator_candidates")):
            if isinstance(src_cands, list):
                for c in src_cands:
                    if isinstance(c, dict) and c not in cands:
                        cands.append(c)

        headings: list[str] = list(obs_el.get("nearby_headings") or [])
        if not headings and prior_observation and isinstance(prior_observation.get("headings"), list):
            headings = [str(h.get("text")) for h in prior_observation["headings"][:2] if h.get("text")]

        is_sens = bool(
            disc_el.get("sensitive")
            or obs_el.get("value_redacted")
            or "secret://" in str(step.get("test_data_ref") or "")
            or any(tok in str(merged_label or merged_name or merged_html_id or val or "").lower() for tok in ("password", "passwd", "secret", "token"))
        )

        stable_attrs = dict(obs_el.get("stable_attributes") or {})
        if merged_test_id and "data-testid" not in stable_attrs:
            stable_attrs["data-testid"] = merged_test_id

        clean_url = sanitise_url(page_url or (prior_observation or {}).get("url") or "") or None

        return ElementFingerprint(
            element_id=str(ref_key) if ref_key else (merged_test_id or merged_html_id),
            html_tag=merged_tag,
            semantic_role=merged_role,
            accessible_name=redact_sensitive_text(merged_name)[:160] if merged_name else None,
            visible_text=redact_sensitive_text(merged_text)[:160] if (merged_text and not (is_sens and merged_tag == "input")) else None,
            associated_label=redact_sensitive_text(merged_label)[:160] if merged_label else None,
            placeholder=redact_sensitive_text(merged_placeholder)[:160] if merged_placeholder else None,
            html_id=merged_html_id,
            test_id=merged_test_id,
            input_type=disc_el.get("field_type") or obs_el.get("input_type") or ("password" if is_sens else None),
            stable_attributes=stable_attrs,
            form_context=disc_el.get("form_context") or obs_el.get("form_context"),
            parent_container=obs_el.get("parent_container"),
            nearby_headings=headings[:3],
            page_id=page_id or disc_el.get("page_id"),
            page_url=clean_url,
            frame_context=obs_el.get("frame_context") or "main",
            original_action_intent=step.get("action_intent") or step.get("description") or action,
            locator_candidates=cands,
            is_sensitive=is_sens,
        )

    @staticmethod
    def extract_url_path(url: str | None) -> str:
        if not url:
            return "/"
        parsed = urlparse(url)
        return parsed.path or "/"
