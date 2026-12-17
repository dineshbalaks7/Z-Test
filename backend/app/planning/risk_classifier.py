"""Deterministic safety risk classification and credential-embedding protection."""

import re

from app.core.config import Settings
from app.core.security import redact_sensitive_text
from app.planning.context_builder import ElementLookupIndex
from app.schemas.planning import RiskLevel, TestCaseSchema, TestDataReferenceSchema

_RESTRICTED_RE = re.compile(
    r"\b(pay|payment|checkout|billing|purchase|credit\s*card|charge|refund|"
    r"delete\s+account|drop\s+database|purge|destroy|permission|role\s+change|admin\s+privilege)\b",
    re.IGNORECASE,
)
_HIGH_RE = re.compile(
    r"\b(delete|remove\s+record|deactivate|revoke|send\s+email|notification|webhook|external\s+api|password\s+reset|change\s+password)\b",
    re.IGNORECASE,
)
_MEDIUM_RE = re.compile(
    r"\b(create|register|sign\s*up|submit|save|edit|update|modify|login|sign\s*in|authenticate|settings)\b",
    re.IGNORECASE,
)


class RiskClassifier:
    """Applies deterministic risk levels, approval gates, and credential redaction."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def classify_and_harden(
        self,
        case: TestCaseSchema,
        lookup: ElementLookupIndex,
    ) -> TestCaseSchema:
        """Classify risk deterministically and strip any accidentally embedded credentials."""
        hardened_steps = []
        extra_data_refs = list(case.test_data_refs)
        existing_ref_keys = {r.ref_key for r in extra_data_refs}

        for step in case.steps:
            updated_step = step
            is_sensitive_target = False
            if step.target_page_id and step.target_element_id:
                el = lookup.elements_by_page_and_key.get(
                    (step.target_page_id, step.target_element_id)
                )
                if el and el.sensitive:
                    is_sensitive_target = True

            if step.input_value is not None and (
                is_sensitive_target
                or redact_sensitive_text(step.input_value) != step.input_value
            ):
                ref_key = step.test_data_ref or f"secret://test_{step.target_element_id or 'credential'}"
                updated_step = step.model_copy(
                    update={"input_value": None, "test_data_ref": ref_key}
                )
                if ref_key not in existing_ref_keys:
                    existing_ref_keys.add(ref_key)
                    extra_data_refs.append(
                        TestDataReferenceSchema(
                            ref_key=ref_key,
                            data_type="secret",
                            source="test_account_vault",
                            description="Protected credential reference (raw password never stored in test plan).",
                            is_sensitive=True,
                        )
                    )
            hardened_steps.append(updated_step)

        # Deterministic risk evaluation (LLM cannot override)
        text_corpus = " ".join(
            [
                case.title,
                case.description,
                " ".join(s.description for s in hardened_steps),
                " ".join(s.url or "" for s in hardened_steps),
                " ".join(r.label or "" for r in case.element_references),
            ]
        )

        has_destructive_el = any(
            (
                lookup.elements_by_page_and_key.get((s.target_page_id, s.target_element_id))
                is not None
                and lookup.elements_by_page_and_key[
                    (s.target_page_id, s.target_element_id)
                ].is_destructive_candidate
            )
            for s in hardened_steps
            if s.target_page_id and s.target_element_id
        )

        reasons: list[str] = []
        risk_level: RiskLevel = "low"

        if _RESTRICTED_RE.search(text_corpus):
            risk_level = "restricted"
            reasons.append("Involves payment, account deletion, or permission/admin state changes.")
        elif has_destructive_el or _HIGH_RE.search(text_corpus):
            risk_level = "high"
            reasons.append("Involves deletion, external notifications, or sensitive account modifications.")
        elif case.category in {"negative", "required_field", "boundary", "format_validation", "navigation"} and not any(
            s.action == "click" and "submit" in s.description.lower() and "login" in text_corpus.lower()
            for s in hardened_steps
        ):
            # Read-only or client-side rejected validation unless submitting state mutation
            if _MEDIUM_RE.search(text_corpus) and case.category not in {"navigation"}:
                risk_level = "medium"
                reasons.append("Interacts with a state-mutating or authentication form.")
            else:
                risk_level = "low"
                reasons.append("Read-only or client-side validation check.")
        elif _MEDIUM_RE.search(text_corpus) or case.category in {"workflow", "functional", "positive"}:
            risk_level = "medium"
            reasons.append("Exercises record creation, update, or authenticated workflow.")
        else:
            risk_level = "low"
            reasons.append("Non-mutating UI or navigation check.")

        requires_approval = bool(
            self.settings.PLANNING_REQUIRE_APPROVAL
            or risk_level in {"medium", "high", "restricted"}
        )

        return case.model_copy(
            update={
                "steps": hardened_steps,
                "test_data_refs": extra_data_refs,
                "risk_level": risk_level,
                "risk_reasons": reasons,
                "requires_approval": requires_approval,
            }
        )
