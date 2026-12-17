"""Deterministic equivalence partitioning generator mapping inputs to valid/invalid partitions."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.schemas.test_data import EquivalencePartitionCase, FieldConstraintSpec
from app.test_data.synthetic_generator import SyntheticDataGenerator


class EquivalencePartitionGenerator:
    """Generates non-redundant representative inputs across valid and invalid equivalence classes."""

    def generate(
        self,
        fields: list[FieldConstraintSpec],
        *,
        synthetic: SyntheticDataGenerator,
        approved_notification_targets: list[str] | None = None,
    ) -> list[EquivalencePartitionCase]:
        """Generate at most one clean representative per distinct equivalence partition per field."""
        results: list[EquivalencePartitionCase] = []
        for idx, fld in enumerate(fields):
            if fld.conflicts or fld.disabled:
                continue

            # Valid nominal representative
            valid_val = synthetic.generate_for_field(
                fld,
                row_offset=idx,
                approved_notification_targets=approved_notification_targets,
            )
            results.append(
                EquivalencePartitionCase(
                    field_key=fld.field_key,
                    partition_id=f"{fld.field_key}:valid_nominal",
                    partition_label="valid_nominal",
                    value=valid_val,
                    expected_valid=True,
                    constraint_ref=fld.source,
                )
            )

            # Required vs optional partition
            if fld.required:
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:required_empty",
                        partition_label="required_missing",
                        value="",
                        expected_valid=False,
                        constraint_ref="required=true",
                    )
                )
            else:
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:optional_empty",
                        partition_label="optional_omitted",
                        value="",
                        expected_valid=True,
                        constraint_ref="required=false",
                    )
                )

            # Category / Allowed vs Disallowed partitions
            if fld.options:
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:disallowed_option",
                        partition_label="disallowed_category",
                        value="__UNSUPPORTED_OPTION__",
                        expected_valid=False,
                        constraint_ref="options_allowlist",
                        delivery_channel="api_required",
                    )
                )
            elif fld.disallowed_values:
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:explicit_disallowed",
                        partition_label="disallowed_category",
                        value=fld.disallowed_values[0],
                        expected_valid=False,
                        constraint_ref="disallowed_values",
                    )
                )

            # Numeric equivalence partitions (< min and > max)
            if fld.min_value is not None:
                dmin = Decimal(str(fld.min_value))
                step = Decimal(str(fld.step)) if fld.step else Decimal("1")
                val: Any = str(dmin - step * 2) if fld.semantic_type in {"decimal", "currency_amount"} else int(dmin - step * 2)
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:below_range",
                        partition_label="below_numeric_range",
                        value=val,
                        expected_valid=False,
                        constraint_ref=f"min={fld.min_value}",
                    )
                )
            if fld.max_value is not None:
                dmax = Decimal(str(fld.max_value))
                step = Decimal(str(fld.step)) if fld.step else Decimal("1")
                val = str(dmax + step * 2) if fld.semantic_type in {"decimal", "currency_amount"} else int(dmax + step * 2)
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:above_range",
                        partition_label="above_numeric_range",
                        value=val,
                        expected_valid=False,
                        constraint_ref=f"max={fld.max_value}",
                    )
                )

            # Date equivalence partitions
            if fld.min_date:
                d_before = (date.fromisoformat(fld.min_date[:10]) - timedelta(days=10)).isoformat()
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:before_min_date",
                        partition_label="before_date_range",
                        value=d_before,
                        expected_valid=False,
                        constraint_ref=f"min_date={fld.min_date}",
                    )
                )
            if fld.max_date:
                d_after = (date.fromisoformat(fld.max_date[:10]) + timedelta(days=10)).isoformat()
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:after_max_date",
                        partition_label="after_date_range",
                        value=d_after,
                        expected_valid=False,
                        constraint_ref=f"max_date={fld.max_date}",
                    )
                )

            # Format partition
            if fld.semantic_type == "email" or fld.input_format == "email":
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:invalid_email",
                        partition_label="invalid_email_format",
                        value="invalid-email-format",
                        expected_valid=False,
                        constraint_ref="format:email",
                    )
                )
            elif fld.semantic_type == "url" or fld.input_format == "url":
                results.append(
                    EquivalencePartitionCase(
                        field_key=fld.field_key,
                        partition_id=f"{fld.field_key}:invalid_url",
                        partition_label="invalid_url_format",
                        value="not-a-valid-url",
                        expected_valid=False,
                        constraint_ref="format:url",
                    )
                )

        return results
