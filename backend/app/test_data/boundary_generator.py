"""Deterministic Boundary Value Analysis using exact Decimal, integer, string length, and date arithmetic."""

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.config import Settings
from app.schemas.test_data import BoundaryValueCase, FieldConstraintSpec


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None


def _fmt_decimal(d: Decimal, places: int) -> str:
    q = Decimal("1").scaleb(-places)
    return str(d.quantize(q))


class BoundaryValueGenerator:
    """Shared deterministic BVA generator reused across Module 4 and Module 7."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()

    def generate_for_fields(
        self,
        fields: list[FieldConstraintSpec],
        *,
        max_values_per_field: int | None = None,
    ) -> tuple[list[BoundaryValueCase], dict[str, str]]:
        """Generate deduplicated BVA cases and record any contradictory/missing-boundary skips."""
        limit = max_values_per_field or self.settings.TEST_DATA_MAX_VALUES_PER_FIELD
        all_cases: list[BoundaryValueCase] = []
        skipped: dict[str, str] = {}

        for fld in fields:
            if fld.conflicts:
                skipped[fld.field_key] = fld.conflicts[0].message
                continue
            contradiction = self._detect_contradiction(fld)
            if contradiction is not None:
                skipped[fld.field_key] = contradiction
                continue
            cases = self._generate_for_single_field(fld)
            if not cases:
                skipped[fld.field_key] = "No numeric, length, or date boundaries present."
                continue
            all_cases.extend(cases[:limit])

        return all_cases, skipped

    @staticmethod
    def _detect_contradiction(fld: FieldConstraintSpec) -> str | None:
        d_min = _to_decimal(fld.min_value)
        d_max = _to_decimal(fld.max_value)
        if d_min is not None and d_max is not None:
            if d_min > d_max:
                return f"Contradictory bounds: min_value ({d_min}) exceeds max_value ({d_max})."
            if d_min == d_max and not (fld.min_inclusive and fld.max_inclusive):
                return "Contradictory bounds: min_value == max_value with exclusive boundary."
        if fld.min_length is not None and fld.max_length is not None and fld.min_length > fld.max_length:
            return f"Contradictory length bounds: min_length ({fld.min_length}) > max_length ({fld.max_length})."
        if fld.min_date and fld.max_date and str(fld.min_date) > str(fld.max_date):
            return f"Contradictory date bounds: min_date ({fld.min_date}) > max_date ({fld.max_date})."
        return None

    def _generate_for_single_field(self, fld: FieldConstraintSpec) -> list[BoundaryValueCase]:
        cases: list[BoundaryValueCase] = []
        seen_vals: set[tuple[str, str]] = set()

        def _add(c: BoundaryValueCase) -> None:
            sig = (c.data_type, str(c.value))
            if sig not in seen_vals:
                seen_vals.add(sig)
                cases.append(c)

        # 1. Numeric boundaries (Integer vs Decimal / Currency)
        if fld.min_value is not None or fld.max_value is not None:
            d_min = _to_decimal(fld.min_value)
            d_max = _to_decimal(fld.max_value)
            is_decimal = (
                fld.semantic_type in {"decimal", "currency_amount"}
                or (fld.step is not None and "." in str(fld.step))
                or (fld.min_value is not None and "." in str(fld.min_value))
                or (fld.max_value is not None and "." in str(fld.max_value))
            )
            places = fld.decimal_places if fld.decimal_places is not None else (2 if is_decimal else 0)
            step = _to_decimal(fld.step)
            if step is None or step <= 0:
                step = Decimal("1").scaleb(-places) if is_decimal else Decimal("1")

            if d_min is not None and d_max is not None and d_min == d_max:
                val = _fmt_decimal(d_min, places) if is_decimal else int(d_min)
                _add(
                    BoundaryValueCase(
                        field_key=fld.field_key,
                        boundary_position="single_point",
                        data_type="decimal" if is_decimal else "integer",
                        value=val,
                        expected_valid=fld.min_inclusive and fld.max_inclusive,
                        inclusive_boundary=fld.min_inclusive and fld.max_inclusive,
                        constraint_ref=f"min==max=={val}",
                    )
                )
                for pos, raw_d in (("below_min", d_min - step), ("above_max", d_max + step)):
                    _add(
                        BoundaryValueCase(
                            field_key=fld.field_key,
                            boundary_position=pos,  # type: ignore[arg-type]
                            data_type="decimal" if is_decimal else "integer",
                            value=_fmt_decimal(raw_d, places) if is_decimal else int(raw_d),
                            expected_valid=False,
                            inclusive_boundary=False,
                            constraint_ref=f"single_point:{pos}",
                            delivery_channel="api_required" if pos in {"below_min", "above_max"} else "ui",
                        )
                    )
            else:
                if d_min is not None:
                    pts: list[tuple[str, Decimal, bool]] = [
                        ("below_min", d_min - step, False),
                        ("at_min", d_min, fld.min_inclusive),
                        ("above_min", d_min + step, True if d_max is None or (d_min + step) < d_max or ((d_min + step) == d_max and fld.max_inclusive) else False),
                    ]
                    for pos, raw_d, valid in pts:
                        _add(
                            BoundaryValueCase(
                                field_key=fld.field_key,
                                boundary_position=pos,  # type: ignore[arg-type]
                                data_type="decimal" if is_decimal else "integer",
                                value=_fmt_decimal(raw_d, places) if is_decimal else int(raw_d),
                                expected_valid=valid,
                                inclusive_boundary=fld.min_inclusive,
                                constraint_ref=f"min={fld.min_value}",
                                delivery_channel="ui" if valid else "ui",
                            )
                        )
                if d_max is not None:
                    pts_max: list[tuple[str, Decimal, bool]] = [
                        ("below_max", d_max - step, True if d_min is None or (d_max - step) > d_min or ((d_max - step) == d_min and fld.min_inclusive) else False),
                        ("at_max", d_max, fld.max_inclusive),
                        ("above_max", d_max + step, False),
                    ]
                    for pos, raw_d, valid in pts_max:
                        _add(
                            BoundaryValueCase(
                                field_key=fld.field_key,
                                boundary_position=pos,  # type: ignore[arg-type]
                                data_type="decimal" if is_decimal else "integer",
                                value=_fmt_decimal(raw_d, places) if is_decimal else int(raw_d),
                                expected_valid=valid,
                                inclusive_boundary=fld.max_inclusive,
                                constraint_ref=f"max={fld.max_value}",
                            )
                        )

        # 2. String length boundaries
        if fld.min_length is not None or fld.max_length is not None:
            cap = self.settings.TEST_DATA_MAX_STRING_LENGTH
            if fld.min_length is not None:
                mn = fld.min_length
                if mn > 0:
                    _add(
                        BoundaryValueCase(
                            field_key=fld.field_key,
                            boundary_position="below_min",
                            data_type="length",
                            value="a" * min(mn - 1, cap),
                            expected_valid=False,
                            constraint_ref=f"min_length={mn}",
                        )
                    )
                _add(
                    BoundaryValueCase(
                        field_key=fld.field_key,
                        boundary_position="at_min",
                        data_type="length",
                        value="a" * min(mn, cap),
                        expected_valid=True,
                        constraint_ref=f"min_length={mn}",
                    )
                )
                if fld.max_length is None or mn + 1 <= fld.max_length:
                    _add(
                        BoundaryValueCase(
                            field_key=fld.field_key,
                            boundary_position="above_min",
                            data_type="length",
                            value="a" * min(mn + 1, cap),
                            expected_valid=True,
                            constraint_ref=f"min_length={mn}",
                        )
                    )

            if fld.max_length is not None:
                mx = min(fld.max_length, cap - 1)
                if mx > 0 and (fld.min_length is None or mx - 1 >= fld.min_length):
                    _add(
                        BoundaryValueCase(
                            field_key=fld.field_key,
                            boundary_position="below_max",
                            data_type="length",
                            value="a" * (mx - 1),
                            expected_valid=True,
                            constraint_ref=f"max_length={fld.max_length}",
                        )
                    )
                _add(
                    BoundaryValueCase(
                        field_key=fld.field_key,
                        boundary_position="at_max",
                        data_type="length",
                        value="a" * mx,
                        expected_valid=True,
                        constraint_ref=f"max_length={fld.max_length}",
                    )
                )
                above_mx = min(mx + 1, cap)
                _add(
                    BoundaryValueCase(
                        field_key=fld.field_key,
                        boundary_position="above_max",
                        data_type="length",
                        value="a" * above_mx,
                        expected_valid=False if above_mx > fld.max_length else True,
                        constraint_ref=f"max_length={fld.max_length}",
                        # Native HTML maxlength truncates typing in UI; over-length typically requires API or truncation check
                        delivery_channel="api_required" if fld.source == "observed_html" else "ui",
                    )
                )

        # 3. Date and Date-Time boundaries
        if fld.min_date or fld.max_date:
            is_dt = fld.semantic_type == "datetime"
            if is_dt:
                dt_delta = timedelta(seconds=60)
                if fld.min_date:
                    d_min = datetime.fromisoformat(fld.min_date.replace("Z", "+00:00"))
                    for pos, val, valid in (
                        ("below_min", (d_min - dt_delta).isoformat(), False),
                        ("at_min", d_min.isoformat(), fld.min_inclusive),
                        ("above_min", (d_min + dt_delta).isoformat(), True),
                    ):
                        _add(
                            BoundaryValueCase(
                                field_key=fld.field_key,
                                boundary_position=pos,  # type: ignore[arg-type]
                                data_type="datetime",
                                value=val,
                                expected_valid=valid,
                                inclusive_boundary=fld.min_inclusive,
                                constraint_ref=f"min_date={fld.min_date}",
                            )
                        )
                if fld.max_date:
                    d_max = datetime.fromisoformat(fld.max_date.replace("Z", "+00:00"))
                    for pos, val, valid in (
                        ("below_max", (d_max - dt_delta).isoformat(), True),
                        ("at_max", d_max.isoformat(), fld.max_inclusive),
                        ("above_max", (d_max + dt_delta).isoformat(), False),
                    ):
                        _add(
                            BoundaryValueCase(
                                field_key=fld.field_key,
                                boundary_position=pos,  # type: ignore[arg-type]
                                data_type="datetime",
                                value=val,
                                expected_valid=valid,
                                inclusive_boundary=fld.max_inclusive,
                                constraint_ref=f"max_date={fld.max_date}",
                            )
                        )
            else:
                d_delta = timedelta(days=1)
                if fld.min_date:
                    d_min_d = date.fromisoformat(fld.min_date[:10])
                    for pos, val, valid in (
                        ("below_min", (d_min_d - d_delta).isoformat(), False),
                        ("at_min", d_min_d.isoformat(), fld.min_inclusive),
                        ("above_min", (d_min_d + d_delta).isoformat(), True),
                    ):
                        _add(
                            BoundaryValueCase(
                                field_key=fld.field_key,
                                boundary_position=pos,  # type: ignore[arg-type]
                                data_type="date",
                                value=val,
                                expected_valid=valid,
                                inclusive_boundary=fld.min_inclusive,
                                constraint_ref=f"min_date={fld.min_date}",
                            )
                        )
                if fld.max_date:
                    d_max_d = date.fromisoformat(fld.max_date[:10])
                    for pos, val, valid in (
                        ("below_max", (d_max_d - d_delta).isoformat(), True),
                        ("at_max", d_max_d.isoformat(), fld.max_inclusive),
                        ("above_max", (d_max_d + d_delta).isoformat(), False),
                    ):
                        _add(
                            BoundaryValueCase(
                                field_key=fld.field_key,
                                boundary_position=pos,  # type: ignore[arg-type]
                                data_type="date",
                                value=val,
                                expected_valid=valid,
                                inclusive_boundary=fld.max_inclusive,
                                constraint_ref=f"max_date={fld.max_date}",
                            )
                        )

        return cases
