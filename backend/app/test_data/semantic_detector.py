"""Deterministic semantic field type classification with evidence and confidence."""

import re
from typing import Any

from app.schemas.test_data import SemanticClassificationResult, SemanticFieldType


class SemanticFieldDetector:
    """Classifies form and step fields deterministically using DOM metadata and explicit config."""

    def classify(
        self,
        *,
        field_key: str,
        html_type: str | None = None,
        label: str | None = None,
        field_name: str | None = None,
        placeholder: str | None = None,
        accessible_name: str | None = None,
        validation_rules: dict[str, Any] | None = None,
        options: list[str] | None = None,
        explicit_type: SemanticFieldType | None = None,
        explicit_sensitive: bool | None = None,
    ) -> SemanticClassificationResult:
        """Return deterministic field classification, confidence (0..1), and supporting evidence."""
        evidence: list[str] = []

        if explicit_type and explicit_type != "unknown":
            evidence.append(f"explicit_config:{explicit_type}")
            is_sens = (
                bool(explicit_sensitive)
                if explicit_sensitive is not None
                else explicit_type == "password"
            )
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type=explicit_type,
                confidence=1.0,
                evidence=evidence,
                is_sensitive=is_sens,
            )

        t = (html_type or "").strip().lower()
        text_haystack = " ".join(
            part.strip().lower()
            for part in (label, field_name, placeholder, accessible_name, field_key)
            if part
        )
        rules = validation_rules or {}

        # 1. Strong HTML input types / dropdown options
        if options:
            evidence.append(f"dropdown_options:{len(options)}")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="dropdown",
                confidence=0.95,
                evidence=evidence,
                is_sensitive=False,
            )

        if t == "select":
            evidence.append("html_type:select")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="dropdown",
                confidence=0.95,
                evidence=evidence,
                is_sensitive=False,
            )

        if t == "password":
            evidence.append("html_type:password")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="password",
                confidence=0.99,
                evidence=evidence,
                is_sensitive=True,
            )

        if t == "email":
            evidence.append("html_type:email")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="email",
                confidence=0.98,
                evidence=evidence,
                is_sensitive=False,
            )

        if t == "url":
            evidence.append("html_type:url")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="url",
                confidence=0.98,
                evidence=evidence,
                is_sensitive=False,
            )

        if t == "tel":
            evidence.append("html_type:tel")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="phone_number",
                confidence=0.95,
                evidence=evidence,
                is_sensitive=False,
            )

        if t == "date":
            evidence.append("html_type:date")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="date",
                confidence=0.98,
                evidence=evidence,
                is_sensitive=False,
            )

        if t in {"datetime-local", "datetime"}:
            evidence.append(f"html_type:{t}")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="datetime",
                confidence=0.98,
                evidence=evidence,
                is_sensitive=False,
            )

        if t in {"checkbox", "radio"}:
            evidence.append(f"html_type:{t}")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="boolean",
                confidence=0.95,
                evidence=evidence,
                is_sensitive=False,
            )

        if t == "number":
            step_str = str(rules.get("step", "")).strip()
            if any(k in text_haystack for k in ("price", "amount", "cost", "total", "discount", "salary", "fee", "inr", "usd")):
                evidence.extend(["html_type:number", "keyword:currency"])
                return SemanticClassificationResult(
                    field_key=field_key,
                    semantic_type="currency_amount",
                    confidence=0.9,
                    evidence=evidence,
                    is_sensitive=False,
                )
            if "." in step_str and step_str != "1":
                evidence.extend(["html_type:number", f"step:{step_str}"])
                return SemanticClassificationResult(
                    field_key=field_key,
                    semantic_type="decimal",
                    confidence=0.92,
                    evidence=evidence,
                    is_sensitive=False,
                )
            evidence.append("html_type:number")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="integer",
                confidence=0.9,
                evidence=evidence,
                is_sensitive=False,
            )

        # 2. Keyword & pattern heuristics on label/name/placeholder
        keyword_rules: list[tuple[re.Pattern[str], SemanticFieldType, float, bool]] = [
            (re.compile(r"\b(password|passwd|pwd|passcode)\b"), "password", 0.9, True),
            (re.compile(r"\b(e-?mail|email_address)\b"), "email", 0.88, False),
            (re.compile(r"\b(phone|mobile|tel|contact_no|telephone)\b"), "phone_number", 0.85, False),
            (re.compile(r"\b(username|user_name|login_id|handle)\b"), "username", 0.85, False),
            (re.compile(r"\b(postal|zip|zipcode|pincode|pin_code)\b"), "postal_code", 0.88, False),
            (re.compile(r"\b(city|town)\b"), "city", 0.82, False),
            (re.compile(r"\b(address|street|line1|line2)\b"), "address", 0.82, False),
            (re.compile(r"\b(website|homepage|url|link)\b"), "url", 0.82, False),
            (re.compile(r"\b(price|amount|currency|total|discount|cost|fee)\b"), "currency_amount", 0.82, False),
            (re.compile(r"\b(datetime|timestamp)\b"), "datetime", 0.8, False),
            (re.compile(r"\b(date|dob|birth|start_date|end_date)\b"), "date", 0.8, False),
            (re.compile(r"\b(qty|quantity|count|age|years|limit|max_items)\b"), "integer", 0.8, False),
            (re.compile(r"\b(rate|ratio|weight|percentage|score|decimal)\b"), "decimal", 0.78, False),
            (re.compile(r"\b(customer_id|employee_id|order_id|record_id|code|sku|uuid|identifier)\b"), "identifier", 0.8, False),
            (re.compile(r"\b(first_name|last_name|full_name|customer_name|name|item_name|title)\b"), "name", 0.78, False),
            (re.compile(r"\b(bio|notes|description|comment|comments|summary|message)\b"), "free_text", 0.75, False),
        ]

        for pattern, stype, conf, sens in keyword_rules:
            if pattern.search(text_haystack):
                evidence.append(f"keyword_match:{stype}")
                final_sens = bool(explicit_sensitive) if explicit_sensitive is not None else sens
                return SemanticClassificationResult(
                    field_key=field_key,
                    semantic_type=stype,
                    confidence=conf,
                    evidence=evidence,
                    is_sensitive=final_sens,
                )

        if t in {"text", "textarea", "search"}:
            evidence.append(f"html_type:{t}")
            return SemanticClassificationResult(
                field_key=field_key,
                semantic_type="free_text",
                confidence=0.6,
                evidence=evidence,
                is_sensitive=bool(explicit_sensitive) if explicit_sensitive is not None else False,
            )

        evidence.append("no_clear_signal")
        return SemanticClassificationResult(
            field_key=field_key,
            semantic_type="unknown",
            confidence=0.25,
            evidence=evidence,
            is_sensitive=False,  # Never mark ambiguous unknown fields as sensitive automatically
        )
