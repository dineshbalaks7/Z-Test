"""Bounded candidate generation and semantic/safety filtering from live page observations."""

from typing import Any

from app.healing.fingerprinter import ElementFingerprinter
from app.schemas.browser import LocatorSpec
from app.schemas.healing import ElementFingerprint

_ACTION_COMPATIBLE_CATEGORIES: dict[str, set[str]] = {
    "click": {"button", "link", "checkbox", "interactive"},
    "fill": {"input"},
    "clear": {"input"},
    "select_option": {"dropdown"},
    "check": {"checkbox"},
    "uncheck": {"checkbox"},
    "press_key": {"input", "button", "link", "dropdown", "checkbox", "interactive"},
    "read_text": {"button", "link", "input", "dropdown", "checkbox", "interactive"},
    "read_attribute": {"button", "link", "input", "dropdown", "checkbox", "interactive"},
    "is_visible": {"button", "link", "input", "dropdown", "checkbox", "interactive"},
    "is_enabled": {"button", "link", "input", "dropdown", "checkbox", "interactive"},
    "wait_for_element": {"button", "link", "input", "dropdown", "checkbox", "interactive"},
}

# Opposite action-intent pairs that must NEVER be substituted for one another
_OPPOSITE_INTENT_GROUPS: list[tuple[set[str], set[str]]] = [
    ({"enable", "activate", "turn on"}, {"disable", "deactivate", "turn off"}),
    ({"save", "submit", "create", "confirm", "apply", "update"}, {"delete", "remove", "discard", "destroy", "cancel", "reset"}),
    ({"approve", "accept", "allow"}, {"reject", "deny", "decline", "block"}),
    ({"login", "sign in", "log in"}, {"logout", "sign out", "log out"}),
    ({"next", "continue", "proceed", "forward"}, {"back", "previous", "return"}),
    ({"add", "attach", "create", "new"}, {"delete", "remove", "clear", "purge"}),
    ({"subscribe", "opt in"}, {"unsubscribe", "opt out"}),
    ({"open", "expand", "show"}, {"close", "collapse", "hide"}),
    ({"check", "agree"}, {"uncheck", "disagree"}),
    ({"checkout", "pay", "purchase", "buy"}, {"cancel", "refund", "void"}),
]

_HIGH_RISK_WORDS = frozenset({"delete", "destroy", "purge", "remove all", "pay", "checkout", "purchase", "transfer", "wire"})


def _text_bag(fp: ElementFingerprint) -> str:
    return " ".join(
        str(x).lower()
        for x in (
            fp.accessible_name,
            fp.visible_text,
            fp.associated_label,
            fp.placeholder,
            fp.original_action_intent,
            fp.test_id,
            fp.html_id,
            fp.stable_attributes.get("name"),
        )
        if x
    )


def has_conflicting_intent(orig: ElementFingerprint, cand: ElementFingerprint) -> str | None:
    """Return a clear conflict reason if candidate expresses an opposite or unsafe action intent."""
    orig_txt = _text_bag(orig)
    cand_txt = _text_bag(cand)
    if not orig_txt or not cand_txt:
        return None

    for side_a, side_b in _OPPOSITE_INTENT_GROUPS:
        a_in_orig = any(kw in orig_txt for kw in side_a)
        b_in_orig = any(kw in orig_txt for kw in side_b)
        a_in_cand = any(kw in cand_txt for kw in side_a)
        b_in_cand = any(kw in cand_txt for kw in side_b)

        if (a_in_orig and b_in_cand) or (b_in_orig and a_in_cand):
            return "Candidate action intent directly opposes original element intent."

    # Never upgrade a non-destructive original target into a high-risk delete/payment button
    orig_high_risk = any(w in orig_txt for w in _HIGH_RISK_WORDS)
    cand_high_risk = any(w in cand_txt for w in _HIGH_RISK_WORDS)
    if cand_high_risk and not orig_high_risk:
        return "Candidate introduces destructive or payment semantics not present on original target."

    return None


class CandidateGenerator:
    """Generates bounded, role-compatible, security-filtered replacement candidates from PageObservation."""

    def __init__(self, fingerprinter: ElementFingerprinter | None = None) -> None:
        self.fingerprinter = fingerprinter or ElementFingerprinter()

    @staticmethod
    def choose_locator_for_element(el: dict[str, Any]) -> LocatorSpec | None:
        """Select the strongest deterministic locator for an observed element (never XPath/coordinates)."""
        if el.get("test_id"):
            return LocatorSpec(strategy="test_id", value=str(el["test_id"]))
        for cand in el.get("locator_candidates") or []:
            try:
                if cand.get("strategy") == "ref_id":
                    continue
                return LocatorSpec(**cand)
            except Exception:
                continue
        role = el.get("role")
        name = el.get("accessible_name")
        if role and name:
            return LocatorSpec(strategy="role", role=str(role), name=str(name), exact=True)
        if el.get("label"):
            return LocatorSpec(strategy="label", value=str(el["label"]), exact=True)
        if el.get("placeholder"):
            return LocatorSpec(strategy="placeholder", value=str(el["placeholder"]), exact=True)
        if el.get("text"):
            return LocatorSpec(strategy="text", value=str(el["text"]), exact=True)
        if el.get("html_id"):
            return LocatorSpec(strategy="css", value=f"#{el['html_id']}")
        return None

    async def generate_candidates(
        self,
        *,
        browser_adapter: Any,
        browser_session_id: str,
        owner_id: str,
        observation: dict[str, Any],
        original_fingerprint: ElementFingerprint,
        action: str,
        max_candidates: int = 10,
    ) -> list[dict[str, Any]]:
        """
        Produce bounded compatible candidate elements alongside live uniqueness check.

        Returns list of `{candidate_id, fingerprint, proposed_locator, unique_on_page, rejection_reasons}`.
        """
        raw_elements = list(observation.get("elements") or [])
        page_url = observation.get("url")
        allowed_cats = _ACTION_COMPATIBLE_CATEGORIES.get(
            action, {"button", "link", "input", "dropdown", "checkbox", "interactive"}
        )
        needs_enabled = action in {"click", "fill", "clear", "select_option", "check", "uncheck"}

        # Enforce compatible URL path / page context when known
        orig_path = self.fingerprinter.extract_url_path(original_fingerprint.page_url)
        curr_path = self.fingerprinter.extract_url_path(page_url)
        page_mismatch = bool(
            original_fingerprint.page_url
            and page_url
            and orig_path != curr_path
            and orig_path != "/"
            and curr_path != "/"
        )

        results: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []

        for idx, el in enumerate(raw_elements):
            cat = str(el.get("category") or "")
            rej: list[str] = []

            if cat not in allowed_cats:
                continue  # Incompatible role/category hard filter

            if needs_enabled and bool(el.get("disabled")):
                rej.append("Candidate element is disabled for an interactive action.")

            fp = self.fingerprinter.from_observed_element(
                el,
                page_url=page_url,
                page_id=original_fingerprint.page_id,
                action_intent=action,
            )

            # Password / sensitive safety barrier: never swap non-sensitive -> sensitive password or vice versa
            if original_fingerprint.is_sensitive != fp.is_sensitive:
                rej.append("Sensitivity mismatch between original field and candidate.")

            # Input type compatibility check (e.g. checkbox vs email/number/text)
            if (
                action in {"fill", "clear"}
                and original_fingerprint.input_type
                and fp.input_type
                and original_fingerprint.input_type != fp.input_type
            ):
                # Allow text <-> email/search/tel/url relaxations only with explicit tracking; block checkbox/file/submit
                if {original_fingerprint.input_type, fp.input_type} & {"checkbox", "radio", "file", "submit", "password"}:
                    rej.append(f"Incompatible input type '{fp.input_type}' vs '{original_fingerprint.input_type}'.")

            if page_mismatch:
                rej.append(f"Page path mismatch: expected '{orig_path}', current '{curr_path}'.")

            intent_conflict = has_conflicting_intent(original_fingerprint, fp)
            if intent_conflict:
                rej.append(intent_conflict)

            spec = self.choose_locator_for_element(el)
            if spec is None:
                continue

            unique_ok = True
            if not rej and hasattr(browser_adapter, "count_elements"):
                try:
                    from app.agents.runtime import BaseExecutionBrowserAdapter

                    is_stub = (
                        isinstance(browser_adapter, BaseExecutionBrowserAdapter)
                        and type(browser_adapter).count_elements is BaseExecutionBrowserAdapter.count_elements
                    )
                    if not is_stub:
                        cnt = await browser_adapter.count_elements(
                            browser_session_id, owner_id=owner_id, locator=spec
                        )
                        unique_ok = int(cnt.get("count", 0)) == 1
                        if not unique_ok:
                            rej.append(f"Proposed locator matched {cnt.get('count', 0)} elements (not unique).")
                except Exception as exc:
                    unique_ok = False
                    rej.append(f"Locator verification error: {exc}")

            entry = {
                "candidate_id": f"cand_{idx + 1}",
                "fingerprint": fp,
                "proposed_locator": spec,
                "unique_on_page": unique_ok,
                "rejection_reasons": rej,
            }
            if rej:
                rejected.append(entry)
            else:
                results.append(entry)
                if len(results) >= max_candidates:
                    break

        # Keep up to max_candidates valid + a bounded tail of rejected candidates for auditability
        remaining_slots = max(0, max_candidates - len(results))
        return results + rejected[:remaining_slots]
