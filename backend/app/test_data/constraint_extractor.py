"""Constraint extraction from Module 3 discovery maps and explicit user overrides."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.schemas.discovery import DiscoveredFormSchema
from app.schemas.test_data import (
    BusinessRuleSpec,
    ConstraintConflict,
    FieldConstraintSpec,
)
from app.test_data.semantic_detector import SemanticFieldDetector


def _safe_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None


def _parse_date(val: Any) -> date | None:
    if val is None or val == "":
        return None
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def _parse_datetime(val: Any) -> datetime | None:
    if val is None or val == "":
        return None
    try:
        return datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    except ValueError:
        return None


class ConstraintExtractor:
    """Extracts and merges constraints while preserving source provenance and detecting conflicts."""

    def __init__(self, detector: SemanticFieldDetector | None = None) -> None:
        self.detector = detector or SemanticFieldDetector()

    def extract(
        self,
        *,
        discovered_forms: list[DiscoveredFormSchema] | None = None,
        explicit_fields: list[FieldConstraintSpec] | None = None,
        business_rules: list[BusinessRuleSpec] | None = None,
    ) -> list[FieldConstraintSpec]:
        """Extract unified FieldConstraintSpec records from discovery forms, overrides, and rules."""
        by_key: dict[str, FieldConstraintSpec] = {}
        conflicts_by_key: dict[str, list[ConstraintConflict]] = {}

        # 1. Extract observed HTML constraints from Module 3 discovery forms
        for form in discovered_forms or []:
            for fld in form.fields:
                key = fld.name or fld.element_key
                obs = dict(fld.observed_constraints or {})
                cls = self.detector.classify(
                    field_key=key,
                    html_type=fld.field_type,
                    label=fld.label,
                    field_name=fld.name,
                    placeholder=fld.placeholder,
                    validation_rules=obs,
                    options=list(fld.options or []),
                    explicit_sensitive=True if fld.sensitive else None,
                )
                step_val = obs.get("step")
                dec_places: int | None = None
                if step_val is not None and "." in str(step_val):
                    dec_places = len(str(step_val).split(".", 1)[1].rstrip("0")) or 2
                elif cls.semantic_type in {"decimal", "currency_amount"}:
                    dec_places = 2

                min_date = str(obs["min"]) if cls.semantic_type in {"date", "datetime"} and "min" in obs else None
                max_date = str(obs["max"]) if cls.semantic_type in {"date", "datetime"} and "max" in obs else None
                min_val = None if min_date else obs.get("min")
                max_val = None if max_date else obs.get("max")

                min_len = int(obs["minlength"]) if "minlength" in obs and str(obs["minlength"]).isdigit() else None
                max_len = int(obs["maxlength"]) if "maxlength" in obs and str(obs["maxlength"]).isdigit() else None

                unknown_list: list[str] = []
                for inf in fld.inferred_constraints or []:
                    unknown_list.append(f"inferred_not_verified:{inf}")

                spec = FieldConstraintSpec(
                    field_key=key,
                    label=fld.label,
                    field_name=fld.name,
                    html_type=fld.field_type,
                    semantic_type=cls.semantic_type,
                    classification_confidence=cls.confidence,
                    classification_evidence=cls.evidence,
                    source="observed_html",
                    required=bool(fld.required),
                    is_sensitive=bool(fld.sensitive or cls.is_sensitive),
                    disabled=bool(fld.disabled),
                    min_value=min_val,
                    max_value=max_val,
                    step=step_val,
                    decimal_places=dec_places,
                    min_length=min_len,
                    max_length=max_len,
                    input_format="email" if cls.semantic_type == "email" else ("url" if cls.semantic_type == "url" else None),
                    pattern=str(obs["pattern"]) if "pattern" in obs else None,
                    options=list(fld.options or []),
                    min_date=min_date,
                    max_date=max_date,
                    unknown_constraints=unknown_list,
                )
                by_key[key] = spec

        # 2. Merge explicit user-defined constraints and detect conflicts against observed HTML
        for exp in explicit_fields or []:
            cls = self.detector.classify(
                field_key=exp.field_key,
                html_type=exp.html_type,
                label=exp.label,
                field_name=exp.field_name,
                validation_rules={"step": exp.step} if exp.step is not None else None,
                options=exp.options,
                explicit_type=exp.semantic_type if exp.semantic_type != "unknown" else None,
                explicit_sensitive=exp.is_sensitive if exp.is_sensitive else None,
            )
            if exp.field_key not in by_key:
                merged = exp.model_copy(
                    update={
                        "semantic_type": cls.semantic_type,
                        "classification_confidence": cls.confidence,
                        "classification_evidence": cls.evidence,
                        "source": exp.source if exp.source != "observed_html" else "explicit_requirement",
                    }
                )
                by_key[exp.field_key] = merged
            else:
                disc = by_key[exp.field_key]
                conflicts = conflicts_by_key.setdefault(exp.field_key, [])
                if disc.min_value is not None and exp.max_value is not None:
                    d_min = _safe_decimal(disc.min_value)
                    e_max = _safe_decimal(exp.max_value)
                    if d_min is not None and e_max is not None and d_min > e_max:
                        conflicts.append(
                            ConstraintConflict(
                                field_key=exp.field_key,
                                constraint_name="min_vs_max",
                                discovered_value=disc.min_value,
                                requirement_value=exp.max_value,
                                message=f"Discovered min ({disc.min_value}) exceeds requirement max ({exp.max_value}).",
                            )
                        )
                if disc.max_length is not None and exp.min_length is not None and exp.min_length > disc.max_length:
                    conflicts.append(
                        ConstraintConflict(
                            field_key=exp.field_key,
                            constraint_name="min_length_vs_max_length",
                            discovered_value=disc.max_length,
                            requirement_value=exp.min_length,
                            message=f"Requirement min_length ({exp.min_length}) exceeds discovered maxlength ({disc.max_length}).",
                        )
                    )
                if disc.min_length is not None and exp.min_length is not None and exp.min_length != disc.min_length:
                    conflicts.append(
                        ConstraintConflict(
                            field_key=exp.field_key,
                            constraint_name="min_length",
                            discovered_value=disc.min_length,
                            requirement_value=exp.min_length,
                            message=f"Discovered minlength ({disc.min_length}) differs from explicit requirement ({exp.min_length}).",
                        )
                    )
                merged = disc.model_copy(
                    update={
                        "semantic_type": cls.semantic_type,
                        "classification_confidence": cls.confidence,
                        "classification_evidence": cls.evidence,
                        "source": "explicit_requirement",
                        "required": exp.required or disc.required,
                        "min_value": exp.min_value if exp.min_value is not None else disc.min_value,
                        "max_value": exp.max_value if exp.max_value is not None else disc.max_value,
                        "min_inclusive": exp.min_inclusive,
                        "max_inclusive": exp.max_inclusive,
                        "step": exp.step if exp.step is not None else disc.step,
                        "decimal_places": exp.decimal_places if exp.decimal_places is not None else disc.decimal_places,
                        "min_length": exp.min_length if exp.min_length is not None else disc.min_length,
                        "max_length": exp.max_length if exp.max_length is not None else disc.max_length,
                        "input_format": exp.input_format or disc.input_format,
                        "pattern": exp.pattern or disc.pattern,
                        "options": exp.options or disc.options,
                        "min_date": exp.min_date or disc.min_date,
                        "max_date": exp.max_date or disc.max_date,
                        "allowed_values": exp.allowed_values or disc.allowed_values,
                        "disallowed_values": exp.disallowed_values or disc.disallowed_values,
                        "depends_on_fields": exp.depends_on_fields or disc.depends_on_fields,
                        "unique_required": exp.unique_required or disc.unique_required,
                        "notification_target": exp.notification_target or disc.notification_target,
                        "is_sensitive": exp.is_sensitive or disc.is_sensitive,
                    }
                )
                by_key[exp.field_key] = merged

        # 3. Record cross-field dependencies from approved rules and detect internal self-contradictions
        for rule in business_rules or []:
            if not rule.approved:
                continue
            if rule.source_field in by_key and rule.target_field:
                deps = list(by_key[rule.source_field].depends_on_fields)
                if rule.target_field not in deps:
                    deps.append(rule.target_field)
                    by_key[rule.source_field].depends_on_fields = deps
            if rule.rule_type == "unique_key" and rule.source_field in by_key:
                by_key[rule.source_field].unique_required = True

        # Check internal contradictory bounds on every extracted field
        for key, spec in by_key.items():
            conflicts = conflicts_by_key.get(key, [])
            if spec.min_value is not None and spec.max_value is not None:
                dmin = _safe_decimal(spec.min_value)
                dmax = _safe_decimal(spec.max_value)
                if dmin is not None and dmax is not None:
                    if dmin > dmax or (dmin == dmax and (not spec.min_inclusive or not spec.max_inclusive)):
                        conflicts.append(
                            ConstraintConflict(
                                field_key=key,
                                constraint_name="numeric_range_contradiction",
                                discovered_value=spec.min_value,
                                requirement_value=spec.max_value,
                                message=f"Contradictory numeric range: min={spec.min_value} (inc={spec.min_inclusive}) vs max={spec.max_value} (inc={spec.max_inclusive}).",
                            )
                        )
            if spec.min_length is not None and spec.max_length is not None and spec.min_length > spec.max_length:
                conflicts.append(
                    ConstraintConflict(
                        field_key=key,
                        constraint_name="length_range_contradiction",
                        discovered_value=spec.min_length,
                        requirement_value=spec.max_length,
                        message=f"Contradictory string length range: min_length={spec.min_length} > max_length={spec.max_length}.",
                    )
                )
            if spec.min_date and spec.max_date:
                if spec.semantic_type == "datetime":
                    dt_min = _parse_datetime(spec.min_date)
                    dt_max = _parse_datetime(spec.max_date)
                    if dt_min and dt_max and dt_min > dt_max:
                        conflicts.append(
                            ConstraintConflict(
                                field_key=key,
                                constraint_name="datetime_range_contradiction",
                                discovered_value=spec.min_date,
                                requirement_value=spec.max_date,
                                message=f"min_date ({spec.min_date}) exceeds max_date ({spec.max_date}).",
                            )
                        )
                else:
                    d_min = _parse_date(spec.min_date)
                    d_max = _parse_date(spec.max_date)
                    if d_min and d_max and d_min > d_max:
                        conflicts.append(
                            ConstraintConflict(
                                field_key=key,
                                constraint_name="date_range_contradiction",
                                discovered_value=spec.min_date,
                                requirement_value=spec.max_date,
                                message=f"min_date ({spec.min_date}) exceeds max_date ({spec.max_date}).",
                            )
                        )
            spec.conflicts = conflicts

        return list(by_key.values())
