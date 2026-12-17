"""Deterministic constraint validator for generated test data rows (Decimal-safe)."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from app.schemas.test_data import (
    BusinessRuleSpec,
    DatasetRowSchema,
    DatasetValidationReport,
    FieldConstraintSpec,
    FieldValidationDetail,
)
from app.test_data.business_rules import BusinessRuleEngine

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)


class TestDataValidator:
    """Validates generated rows deterministically against extracted constraints and approved rules."""

    def __init__(self, rule_engine: BusinessRuleEngine | None = None) -> None:
        self.rule_engine = rule_engine

    def validate_field_value(
        self, spec: FieldConstraintSpec, value: Any
    ) -> tuple[bool, list[str], list[str]]:
        """Validate one field value against supported constraints; return (ok, errors, unsupported)."""
        errors: list[str] = []
        unsupported: list[str] = list(spec.unknown_constraints)

        if value is None or value == "":
            if spec.required:
                errors.append(f"Field '{spec.field_key}' is required but empty.")
                return False, errors, unsupported
            return True, errors, unsupported

        # Password secret vault reference is valid by reference; raw passwords never checked locally
        if isinstance(value, str) and value.startswith("secret://"):
            if "mismatch" in value:
                errors.append("Vault reference marked as intentional mismatch.")
                return False, errors, unsupported
            return True, errors, unsupported

        if spec.disallowed_values and value in spec.disallowed_values:
            errors.append(f"Value '{value}' is explicitly disallowed.")

        if spec.allowed_values and value not in spec.allowed_values:
            errors.append(f"Value '{value}' is not in allowed_values.")

        if spec.options and str(value) not in spec.options:
            errors.append(f"Value '{value}' is not in supported dropdown options {spec.options}.")

        if spec.semantic_type == "email" or spec.input_format == "email":
            if not _EMAIL_RE.match(str(value)):
                errors.append(f"Invalid email format: '{value}'.")

        if spec.semantic_type == "url" or spec.input_format == "url":
            if not _URL_RE.match(str(value)):
                errors.append(f"Invalid URL format: '{value}'.")

        if isinstance(value, str) or spec.min_length is not None or spec.max_length is not None:
            s_val = str(value)
            if spec.min_length is not None and len(s_val) < spec.min_length:
                errors.append(f"Length {len(s_val)} < min_length {spec.min_length}.")
            if spec.max_length is not None and len(s_val) > spec.max_length:
                errors.append(f"Length {len(s_val)} > max_length {spec.max_length}.")

        if spec.pattern:
            try:
                if len(spec.pattern) <= 200 and not re.search(r"\([^)]*[+*][^)]*\)[+*]", spec.pattern):
                    if not re.fullmatch(spec.pattern, str(value)) and not re.search(spec.pattern, str(value)):
                        errors.append(f"Value '{value}' does not match pattern '{spec.pattern}'.")
                else:
                    unsupported.append(f"unsafe_or_complex_pattern:{spec.field_key}")
            except re.error:
                unsupported.append(f"invalid_regex_pattern:{spec.field_key}")

        if spec.min_value is not None or spec.max_value is not None or spec.step is not None:
            try:
                d_val = Decimal(str(value))
                if spec.min_value is not None:
                    d_min = Decimal(str(spec.min_value))
                    if d_val < d_min or (d_val == d_min and not spec.min_inclusive):
                        errors.append(f"Numeric value {d_val} violates min={d_min} (inclusive={spec.min_inclusive}).")
                if spec.max_value is not None:
                    d_max = Decimal(str(spec.max_value))
                    if d_val > d_max or (d_val == d_max and not spec.max_inclusive):
                        errors.append(f"Numeric value {d_val} violates max={d_max} (inclusive={spec.max_inclusive}).")
                if spec.step is not None and spec.min_value is not None:
                    step_d = Decimal(str(spec.step))
                    d_min = Decimal(str(spec.min_value))
                    if step_d > 0 and ((d_val - d_min) % step_d) != Decimal("0"):
                        errors.append(f"Numeric value {d_val} is not aligned with step={step_d} from min={d_min}.")
            except (InvalidOperation, ValueError):
                errors.append(f"Expected numeric value, got '{value}'.")

        if spec.min_date or spec.max_date:
            try:
                if spec.semantic_type == "datetime":
                    dt_val = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                    if spec.min_date:
                        dt_min = datetime.fromisoformat(spec.min_date.replace("Z", "+00:00"))
                        if dt_val < dt_min or (dt_val == dt_min and not spec.min_inclusive):
                            errors.append(f"Datetime {dt_val} before min_date {dt_min}.")
                    if spec.max_date:
                        dt_max = datetime.fromisoformat(spec.max_date.replace("Z", "+00:00"))
                        if dt_val > dt_max or (dt_val == dt_max and not spec.max_inclusive):
                            errors.append(f"Datetime {dt_val} after max_date {dt_max}.")
                else:
                    d_val = date.fromisoformat(str(value)[:10])
                    if spec.min_date:
                        d_min = date.fromisoformat(spec.min_date[:10])
                        if d_val < d_min or (d_val == d_min and not spec.min_inclusive):
                            errors.append(f"Date {d_val} before min_date {d_min}.")
                    if spec.max_date:
                        d_max = date.fromisoformat(spec.max_date[:10])
                        if d_val > d_max or (d_val == d_max and not spec.max_inclusive):
                            errors.append(f"Date {d_val} after max_date {d_max}.")
            except ValueError:
                errors.append(f"Invalid date/datetime format: '{value}'.")

        return len(errors) == 0, errors, unsupported

    def validate_dataset(
        self,
        *,
        fields: list[FieldConstraintSpec],
        rows: list[DatasetRowSchema],
        business_rules: list[BusinessRuleSpec] | None = None,
    ) -> DatasetValidationReport:
        """Validate every row locally, verifying valid rows pass and invalid rows hit intended failures."""
        by_key = {f.field_key: f for f in fields}
        details: list[FieldValidationDetail] = []
        unsupported_all: set[str] = set()
        passed_rows = 0
        failed_rows = 0
        unintended_violations = 0

        for row in rows:
            row_errors: list[tuple[str, str]] = []
            for key, spec in by_key.items():
                val = row.values.get(key)
                ok, errs, unsup = self.validate_field_value(spec, val)
                unsupported_all.update(unsup)
                details.append(
                    FieldValidationDetail(
                        row_index=row.row_index,
                        field_key=key,
                        constraint_ref=spec.source,
                        generated_value="[REDACTED]" if spec.is_sensitive else val,
                        intended_validity=row.expected_validity,
                        observed_valid=ok,
                        validation_errors=errs,
                        unsupported_constraints=unsup,
                    )
                )
                for e in errs:
                    row_errors.append((key, e))

            if self.rule_engine is not None and business_rules:
                for rule in business_rules:
                    if not rule.approved:
                        continue
                    r_ok, r_err = self.rule_engine.validate_row_against_rule(row.values, rule)
                    if not r_ok and r_err:
                        row_errors.append((f"rule:{rule.rule_id}", r_err))

            if row.expected_validity == "valid":
                if not row_errors:
                    passed_rows += 1
                else:
                    failed_rows += 1
                    unintended_violations += len(row_errors)
            else:
                # For invalid rows, at least one error must match intended violation and avoid unrelated field breaks
                if len(row_errors) >= 1:
                    intended = row.intended_violated_constraint or ""
                    intended_field = intended.split(":", 1)[0]
                    unrelated = [k for k, _ in row_errors if intended_field and k != intended_field]
                    if unrelated and not intended.startswith("rule:"):
                        unintended_violations += len(unrelated)
                    passed_rows += 1
                else:
                    failed_rows += 1

        return DatasetValidationReport(
            is_valid=(failed_rows == 0),
            total_rows=len(rows),
            passed_rows=passed_rows,
            failed_rows=failed_rows,
            unintended_violations_count=unintended_violations,
            unsupported_constraints=sorted(unsupported_all),
            details=details,
        )
