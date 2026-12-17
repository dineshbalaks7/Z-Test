"""Valid and invalid constrained test data generators enforcing single-constraint negative isolation."""

from typing import Any

from app.core.config import Settings
from app.core.exceptions import ValidationError
from app.schemas.test_data import (
    BusinessRuleSpec,
    DatasetRowSchema,
    FieldConstraintSpec,
)
from app.test_data.boundary_generator import BoundaryValueGenerator
from app.test_data.business_rules import BusinessRuleEngine
from app.test_data.equivalence_generator import EquivalencePartitionGenerator
from app.test_data.synthetic_generator import SyntheticDataGenerator
from app.test_data.validator import TestDataValidator


class ValidDataGenerator:
    """Generates and validates constraint-compliant test rows without fabricating contradictory data."""

    def __init__(
        self,
        settings: Settings,
        synthetic: SyntheticDataGenerator,
        rule_engine: BusinessRuleEngine,
        validator: TestDataValidator,
    ) -> None:
        self.settings = settings
        self.synthetic = synthetic
        self.rule_engine = rule_engine
        self.validator = validator

    def generate_valid_row(
        self,
        *,
        fields: list[FieldConstraintSpec],
        business_rules: list[BusinessRuleSpec],
        row_index: int,
        approved_notification_targets: list[str] | None = None,
    ) -> DatasetRowSchema:
        """Build one valid row satisfying all fields and approved rules or raise ValidationError."""
        for f in fields:
            if f.conflicts:
                raise ValidationError(
                    f"Cannot generate valid data for '{f.field_key}' due to contradictory constraints: "
                    f"{f.conflicts[0].message}",
                    details={"field_key": f.field_key, "conflicts": [c.model_dump() for c in f.conflicts]},
                )

        values: dict[str, Any] = {}
        for f in fields:
            if f.disabled:
                continue
            values[f.field_key] = self.synthetic.generate_for_field(
                f,
                row_offset=row_index,
                approved_notification_targets=approved_notification_targets,
            )

        values, applied_rules = self.rule_engine.apply_rules_to_valid_row(values, business_rules)
        row = DatasetRowSchema(
            row_index=row_index,
            expected_validity="valid",
            strategy_tag="valid_baseline",
            values=values,
            partition_label="valid_nominal",
            delivery_channel="ui",
            expected_outcomes=(
                [f"Satisfies all constraints and rules: {applied_rules}"]
                if applied_rules
                else ["Satisfies all field constraints."]
            ),
        )
        report = self.validator.validate_dataset(
            fields=fields,
            rows=[row],
            business_rules=business_rules,
        )
        if not report.is_valid:
            err_msgs = [
                "; ".join(d.validation_errors)
                for d in report.details
                if d.validation_errors
            ]
            raise ValidationError(
                "Generated baseline valid row failed local constraint validation.",
                details={"errors": err_msgs},
            )
        return row


class InvalidDataGenerator:
    """Generates isolated single-constraint violation rows alongside UI vs API delivery metadata."""

    def __init__(
        self,
        settings: Settings,
        boundary_gen: BoundaryValueGenerator,
        equiv_gen: EquivalencePartitionGenerator,
        rule_engine: BusinessRuleEngine,
    ) -> None:
        self.settings = settings
        self.boundary_gen = boundary_gen
        self.equiv_gen = equiv_gen
        self.rule_engine = rule_engine

    def generate_invalid_rows(
        self,
        *,
        fields: list[FieldConstraintSpec],
        baseline_valid_values: dict[str, Any],
        business_rules: list[BusinessRuleSpec],
        synthetic: SyntheticDataGenerator,
        start_row_index: int = 0,
        max_rows: int = 20,
        approved_notification_targets: list[str] | None = None,
    ) -> list[DatasetRowSchema]:
        """Generate single-constraint invalid rows keeping all unrelated fields strictly valid."""
        rows: list[DatasetRowSchema] = []
        seen_sigs: set[tuple[str, str]] = set()
        idx = start_row_index

        def _append_invalid(
            *,
            field_key: str,
            invalid_value: Any,
            violated_ref: str,
            strategy_tag: str,
            partition_label: str,
            delivery_channel: str,
        ) -> None:
            nonlocal idx
            if len(rows) >= max_rows:
                return
            sig = (violated_ref, str(invalid_value))
            if sig in seen_sigs:
                return
            seen_sigs.add(sig)
            row_vals = dict(baseline_valid_values)
            row_vals[field_key] = invalid_value
            rows.append(
                DatasetRowSchema(
                    row_index=idx,
                    expected_validity="invalid",
                    strategy_tag=strategy_tag,
                    values=row_vals,
                    intended_violated_constraint=violated_ref,
                    partition_label=partition_label,
                    delivery_channel=delivery_channel,  # type: ignore[arg-type]
                    expected_outcomes=[f"Expect validation rejection on '{violated_ref}'."],
                )
            )
            idx += 1

        # 1. Invalid equivalence partitions (required empty, format, options, date/numeric out-of-range)
        eq_cases = self.equiv_gen.generate(
            fields,
            synthetic=synthetic,
            approved_notification_targets=approved_notification_targets,
        )
        for eq in eq_cases:
            if not eq.expected_valid:
                _append_invalid(
                    field_key=eq.field_key,
                    invalid_value=eq.value,
                    violated_ref=f"{eq.field_key}:{eq.constraint_ref}",
                    strategy_tag="equivalence_invalid",
                    partition_label=eq.partition_label,
                    delivery_channel=eq.delivery_channel,
                )

        # 2. Invalid BVA values (below_min, above_max, exclusive boundaries)
        bva_cases, _ = self.boundary_gen.generate_for_fields(fields)
        for bc in bva_cases:
            if not bc.expected_valid:
                _append_invalid(
                    field_key=bc.field_key,
                    invalid_value=bc.value,
                    violated_ref=f"{bc.field_key}:{bc.constraint_ref}:{bc.boundary_position}",
                    strategy_tag="boundary_invalid",
                    partition_label=f"bva_{bc.boundary_position}",
                    delivery_channel=bc.delivery_channel,
                )

        # 3. Cross-field approved business rule violations
        for rule in business_rules:
            if len(rows) >= max_rows:
                break
            violated_row = self.rule_engine.build_rule_violation_row(baseline_valid_values, rule)
            if violated_row is not None:
                rows.append(
                    DatasetRowSchema(
                        row_index=idx,
                        expected_validity="invalid",
                        strategy_tag="business_rule_violation",
                        values=violated_row,
                        intended_violated_constraint=f"rule:{rule.rule_id}",
                        partition_label=f"rule_{rule.rule_type}_violated",
                        delivery_channel="ui",
                        expected_outcomes=[f"Expect cross-field rule '{rule.description}' rejection."],
                    )
                )
                idx += 1

        return rows
