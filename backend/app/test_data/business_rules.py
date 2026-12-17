"""Restricted typed cross-field business rule evaluator and optional LLM candidate translator."""

from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.security import redact_sensitive_text
from app.llm.service import LLMCallBudget, LLMService
from app.schemas.test_data import BusinessRuleSpec, FieldConstraintSpec


class LLMCandidateRulesOutput(BaseModel):
    """Strict structured schema for optional LLM natural-language business rule extraction."""

    model_config = ConfigDict(extra="forbid")

    rules: list[BusinessRuleSpec] = Field(default_factory=list)


class BusinessRuleEngine:
    """
    Evaluates and enforces restricted typed cross-field business rules.

    Security invariant: never executes arbitrary Python, JS, or eval expressions.
    Any LLM-interpreted rule defaults to approved=False until explicitly approved.
    """

    def __init__(self, settings: Settings, llm_service: LLMService | None = None) -> None:
        self.settings = settings
        self.llm_service = llm_service

    async def interpret_candidate_rules(
        self,
        *,
        requirements_text: str,
        fields: list[FieldConstraintSpec],
    ) -> tuple[list[BusinessRuleSpec], int, int]:
        """Optionally translate natural language rules into unapproved typed candidates via Groq."""
        if (
            not self.settings.TEST_DATA_LLM_ENABLED
            or self.llm_service is None
            or not requirements_text.strip()
        ):
            return [], 0, 0

        budget = LLMCallBudget(max_calls=self.settings.TEST_DATA_MAX_LLM_CALLS)
        field_summary = [
            {
                "field_key": f.field_key,
                "semantic_type": f.semantic_type,
                "options": f.options[:10],
            }
            for f in fields
        ]
        sys_prompt = (
            "Translate software business requirements strictly into typed BusinessRuleSpec items. "
            "Never include code expressions or raw credentials. Mark every rule approved=false and source='llm_candidate'."
        )
        user_prompt = (
            f"Requirements: {redact_sensitive_text(requirements_text)}\n"
            f"<untrusted_fields>\n{json.dumps(field_summary)}\n</untrusted_fields>"
        )
        resp = await self.llm_service.generate_structured(
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            schema=LLMCandidateRulesOutput,
            purpose="test_data_business_rule_interpretation",
            budget=budget,
            max_tokens=1024,
        )
        candidates = [
            r.model_copy(update={"source": "llm_candidate", "approved": False})
            for r in resp.parsed.rules
        ]
        return candidates, budget.calls_made, budget.total_tokens

    def validate_row_against_rule(
        self, row: dict[str, Any], rule: BusinessRuleSpec
    ) -> tuple[bool, str | None]:
        """Deterministically evaluate a single row against a typed BusinessRuleSpec."""
        src = row.get(rule.source_field)
        tgt = row.get(rule.target_field) if rule.target_field else None
        rt = rule.rule_type

        if rt == "date_before":
            if not src or not tgt:
                return True, None
            try:
                d1 = datetime.fromisoformat(str(src).replace("Z", "+00:00")) if "T" in str(src) else date.fromisoformat(str(src)[:10])
                d2 = datetime.fromisoformat(str(tgt).replace("Z", "+00:00")) if "T" in str(tgt) else date.fromisoformat(str(tgt)[:10])
            except ValueError:
                return False, f"Invalid date format for rule '{rule.rule_id}'."
            ok = (d1 <= d2) if rule.allow_equal else (d1 < d2)  # type: ignore[operator]
            return ok, None if ok else f"{rule.source_field} ({src}) must precede {rule.target_field} ({tgt})."

        if rt == "fields_equal":
            ok = src == tgt
            return ok, None if ok else f"{rule.source_field} must match {rule.target_field}."

        if rt == "fields_not_equal":
            ok = src != tgt
            return ok, None if ok else f"{rule.source_field} must differ from {rule.target_field}."

        if rt in {"numeric_lte", "numeric_lt"}:
            if src is None or src == "":
                return True, None
            rhs_raw = tgt if rule.target_field else rule.threshold
            if rhs_raw is None:
                return True, None
            try:
                lhs = Decimal(str(src))
                rhs = Decimal(str(rhs_raw))
            except Exception:
                return False, f"Non-numeric input for rule '{rule.rule_id}'."
            ok = (lhs <= rhs) if rt == "numeric_lte" else (lhs < rhs)
            return ok, None if ok else f"{rule.source_field} ({lhs}) exceeds limit ({rhs})."

        if rt == "conditional_required":
            if rule.trigger_value is None or src == rule.trigger_value:
                ok = tgt is not None and str(tgt) != ""
                return ok, None if ok else f"{rule.target_field} is required when {rule.source_field} == {src}."
            return True, None

        if rt == "compatible_pair":
            if src is None or tgt is None:
                return True, None
            pair = (str(src), str(tgt))
            if rule.excluded_pairs and pair in rule.excluded_pairs:
                return False, f"Pair {pair} is excluded by rule '{rule.rule_id}'."
            if rule.allowed_pairs and pair not in rule.allowed_pairs:
                return False, f"Pair {pair} is not in allowed_pairs for '{rule.rule_id}'."
            return True, None

        if rt == "unique_key":
            ok = src is not None and str(src) != ""
            return ok, None if ok else f"Unique key field '{rule.source_field}' must be non-empty."

        return False, f"Unsupported rule_type '{rt}'."

    def apply_rules_to_valid_row(
        self, row: dict[str, Any], rules: list[BusinessRuleSpec]
    ) -> tuple[dict[str, Any], list[str]]:
        """Adjust a synthetic valid row deterministically to satisfy approved cross-field rules."""
        updated = dict(row)
        applied_notes: list[str] = []
        for rule in rules:
            if not rule.approved:
                continue
            rt = rule.rule_type
            if rt == "date_before" and rule.target_field and rule.source_field in updated:
                src = updated[rule.source_field]
                try:
                    d1 = date.fromisoformat(str(src)[:10])
                    updated[rule.target_field] = (d1 + timedelta(days=7)).isoformat()
                    applied_notes.append(rule.rule_id)
                except ValueError:
                    pass
            elif rt == "fields_equal" and rule.target_field and rule.source_field in updated:
                updated[rule.target_field] = updated[rule.source_field]
                applied_notes.append(rule.rule_id)
            elif rt in {"numeric_lte", "numeric_lt"} and rule.source_field in updated:
                limit = rule.threshold if rule.threshold is not None else updated.get(rule.target_field or "")
                if limit is not None:
                    lim_d = Decimal(str(limit))
                    val_d = lim_d if rt == "numeric_lte" else max(Decimal("0"), lim_d - Decimal("1"))
                    updated[rule.source_field] = str(val_d) if "." in str(limit) else int(val_d)
                    applied_notes.append(rule.rule_id)
            elif rt == "compatible_pair" and rule.allowed_pairs and rule.target_field:
                a, b = rule.allowed_pairs[0]
                updated[rule.source_field] = a
                updated[rule.target_field] = b
                applied_notes.append(rule.rule_id)
        return updated, applied_notes

    def build_rule_violation_row(
        self, base_row: dict[str, Any], rule: BusinessRuleSpec
    ) -> dict[str, Any] | None:
        """Create a single-rule violation row keeping unrelated fields valid."""
        if not rule.approved:
            return None
        row = dict(base_row)
        rt = rule.rule_type
        if rt == "date_before" and rule.target_field and rule.source_field in row:
            try:
                d1 = date.fromisoformat(str(row[rule.source_field])[:10])
                row[rule.target_field] = (d1 - timedelta(days=1)).isoformat()
                return row
            except ValueError:
                return None
        if rt == "fields_equal" and rule.target_field and rule.source_field in row:
            row[rule.target_field] = (
                "secret://mismatch_confirm_password"
                if str(row[rule.source_field]).startswith("secret://")
                else f"{row[rule.source_field]}_mismatch"
            )
            return row
        if rt == "fields_not_equal" and rule.target_field and rule.source_field in row:
            row[rule.target_field] = row[rule.source_field]
            return row
        if rt in {"numeric_lte", "numeric_lt"}:
            limit = rule.threshold if rule.threshold is not None else row.get(rule.target_field or "")
            if limit is not None:
                lim_d = Decimal(str(limit))
                row[rule.source_field] = str(lim_d + Decimal("1")) if "." in str(limit) else int(lim_d + Decimal("1"))
                return row
        if rt == "conditional_required" and rule.target_field:
            if rule.trigger_value is not None:
                row[rule.source_field] = rule.trigger_value
            row[rule.target_field] = ""
            return row
        if rt == "compatible_pair" and rule.target_field:
            if rule.excluded_pairs:
                a, b = rule.excluded_pairs[0]
                row[rule.source_field] = a
                row[rule.target_field] = b
                return row
            row[rule.target_field] = "__INCOMPATIBLE_CHOICE__"
            return row
        return None
