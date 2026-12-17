"""Faker-based seeded synthetic test data generator with en_IN default locale and safe domains."""

from datetime import date, datetime, timedelta
from decimal import Decimal
import re
from typing import Any

from faker import Faker

from app.core.exceptions import ValidationError
from app.schemas.test_data import FieldConstraintSpec

_RESERVED_EMAIL_DOMAINS = ("example.com", "example.org", "example.net")


class SyntheticDataGenerator:
    """
    Produces realistic, non-sensitive, seed-reproducible synthetic test inputs via Faker.

    Safeguards:
    - Defaults to `en_IN` locale while accepting explicit overrides.
    - Uses RFC 2606 reserved example domains for generated emails/URLs.
    - Never outputs raw secrets for sensitive/password fields (returns `secret://<key>` refs).
    - Blocks unapproved notification destinations.
    """

    def __init__(self, *, locale: str = "en_IN", seed: int = 42) -> None:
        self.locale = locale
        self.seed = seed
        self._faker = Faker(locale)
        self._faker.seed_instance(seed)

    def generate_for_field(
        self,
        spec: FieldConstraintSpec,
        *,
        row_offset: int = 0,
        approved_notification_targets: list[str] | None = None,
    ) -> Any:
        """Generate a valid synthetic value fitting the field's semantic category."""
        if spec.is_sensitive or spec.semantic_type == "password":
            return f"secret://{spec.field_key}"

        if spec.notification_target:
            allowed = list(approved_notification_targets or [])
            if not allowed:
                raise ValidationError(
                    f"Field '{spec.field_key}' is marked as a notification target; provide an explicit "
                    "approved_notification_targets test destination to avoid external messages."
                )
            return allowed[row_offset % len(allowed)]

        if spec.allowed_values:
            return spec.allowed_values[row_offset % len(spec.allowed_values)]

        if spec.options:
            return spec.options[row_offset % len(spec.options)]

        stype = spec.semantic_type

        if stype == "email":
            user = re.sub(r"[^a-z0-9]", "", self._faker.user_name().lower()) or "qauser"
            domain = _RESERVED_EMAIL_DOMAINS[row_offset % len(_RESERVED_EMAIL_DOMAINS)]
            candidate = f"{user}.{row_offset + 1}@{domain}"
            return self._fit_string_length(candidate, spec)

        if stype == "url":
            slug = re.sub(r"[^a-z0-9]", "", self._faker.user_name().lower()) or "test"
            candidate = f"https://app.example.com/{slug}/{row_offset + 1}"
            return self._fit_string_length(candidate, spec)

        if stype == "phone_number":
            # Synthetic test phone pattern (reserved fictional range +91-90000xxxxx)
            suffix = f"{(self.seed * 7919 + row_offset * 101) % 90000 + 10000}"
            candidate = f"+9190000{suffix}"
            return self._fit_string_length(candidate, spec)

        if stype == "name":
            return self._fit_string_length(self._faker.name(), spec)

        if stype == "username":
            base = re.sub(r"[^a-zA-Z0-9_]", "_", self._faker.user_name())
            return self._fit_string_length(f"{base}_{row_offset + 1}", spec)

        if stype == "address":
            raw = self._faker.street_address().replace("\n", ", ")
            return self._fit_string_length(raw, spec)

        if stype == "city":
            return self._fit_string_length(self._faker.city(), spec)

        if stype == "postal_code":
            # 6-digit Indian PIN shape fallback or locale postcode
            raw = re.sub(r"\s+", "", self._faker.postcode())
            if not raw:
                raw = f"{400001 + (row_offset % 80)}"
            return self._fit_string_length(raw, spec)

        if stype == "identifier":
            return self._fit_string_length(f"ID-{self.seed}-{row_offset + 1:04d}", spec)

        if stype == "boolean":
            return (row_offset % 2) == 0

        if stype == "integer":
            return int(self._pick_numeric_in_range(spec, is_decimal=False, row_offset=row_offset))

        if stype in {"decimal", "currency_amount"}:
            return str(self._pick_numeric_in_range(spec, is_decimal=True, row_offset=row_offset))

        if stype == "date":
            d_min = date.fromisoformat(spec.min_date[:10]) if spec.min_date else date(2025, 1, 1)
            d_max = date.fromisoformat(spec.max_date[:10]) if spec.max_date else date(2026, 12, 31)
            span = max(0, (d_max - d_min).days)
            chosen = d_min + timedelta(days=min(span, row_offset + (span // 2 if span > 1 else 0)))
            return chosen.isoformat()

        if stype == "datetime":
            dt_min = (
                datetime.fromisoformat(spec.min_date.replace("Z", "+00:00"))
                if spec.min_date
                else datetime(2025, 1, 1, 9, 0, 0)
            )
            dt_max = (
                datetime.fromisoformat(spec.max_date.replace("Z", "+00:00"))
                if spec.max_date
                else datetime(2026, 12, 31, 18, 0, 0)
            )
            span_secs = max(0, int((dt_max - dt_min).total_seconds()))
            chosen = dt_min + timedelta(seconds=min(span_secs, row_offset * 3600 + span_secs // 2))
            return chosen.replace(microsecond=0).isoformat()

        # free_text / unknown fallback
        raw_txt = self._faker.sentence(nb_words=4).rstrip(".")
        return self._fit_string_length(raw_txt, spec)

    def company_name(self) -> str:
        """Generate a synthetic company name in configured locale."""
        return self._faker.company()

    def _pick_numeric_in_range(
        self, spec: FieldConstraintSpec, *, is_decimal: bool, row_offset: int
    ) -> Decimal:
        step = Decimal(str(spec.step)) if spec.step is not None else (Decimal("0.01") if is_decimal else Decimal("1"))
        if step <= 0:
            step = Decimal("0.01") if is_decimal else Decimal("1")

        min_v = Decimal(str(spec.min_value)) if spec.min_value is not None else Decimal("1")
        max_v = Decimal(str(spec.max_value)) if spec.max_value is not None else Decimal("100")

        low = min_v if spec.min_inclusive else (min_v + step)
        high = max_v if spec.max_inclusive else (max_v - step)
        if low > high:
            return min_v

        mid = (low + high) / Decimal("2")
        # Snap safely to step increments from low
        steps_from_low = ((mid - low) / step).to_integral_value()
        candidate = low + (steps_from_low * step) + Decimal(row_offset % 3) * step
        if candidate > high:
            candidate = low
        if is_decimal:
            places = spec.decimal_places if spec.decimal_places is not None else 2
            q = Decimal("1").scaleb(-places)
            return candidate.quantize(q)
        return candidate.to_integral_value()

    @staticmethod
    def _fit_string_length(value: str, spec: FieldConstraintSpec) -> str:
        text = value
        if spec.min_length is not None and len(text) < spec.min_length:
            pad_char = "a" if "@" not in text else "x"
            if "@" in text:
                local, dom = text.split("@", 1)
                needed = spec.min_length - len(text)
                text = f"{local}{pad_char * needed}@{dom}"
            else:
                text = text + (" " + pad_char * (spec.min_length - len(text))).strip()
                if len(text) < spec.min_length:
                    text = text + (pad_char * (spec.min_length - len(text)))
        if spec.max_length is not None and len(text) > spec.max_length:
            if "@" in text:
                local, dom = text.split("@", 1)
                keep_local = max(1, spec.max_length - len(dom) - 1)
                text = f"{local[:keep_local]}@{dom}"[: spec.max_length]
            else:
                text = text[: spec.max_length]
        return text
