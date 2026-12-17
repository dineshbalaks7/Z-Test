"""Form discovery and constraint extraction for native HTML and JS-driven forms."""

import re
from typing import Any

from app.core.security import redact_sensitive_text
from app.discovery.dom_extractor import ExtractedPageSnapshot, build_locator_candidates
from app.schemas.discovery import DiscoveredFormSchema, FormFieldSchema

_CANCEL_RE = re.compile(r"\b(cancel|close|reset|back|dismiss|clear)\b", re.IGNORECASE)
_SEARCH_RE = re.compile(r"\b(search|find|query|lookup|filter)\b", re.IGNORECASE)
_LOGIN_RE = re.compile(r"\b(log\s*in|sign\s*in|authenticate)\b", re.IGNORECASE)
_REGISTER_RE = re.compile(r"\b(register|sign\s*up|create\s+account|join)\b", re.IGNORECASE)
_SETTINGS_RE = re.compile(r"\b(settings|preferences|profile|notifications|account)\b", re.IGNORECASE)


class FormAnalyzer:
    """Extracts structured form schemas distinguishing observed vs inferred constraints."""

    def analyze(self, snapshot: ExtractedPageSnapshot) -> list[DiscoveredFormSchema]:
        """Analyze raw form structures without ever submitting forms."""
        forms: list[DiscoveredFormSchema] = []

        for raw_form in snapshot.raw_forms:
            fields: list[FormFieldSchema] = []
            for raw_field in raw_form.get("fields", []):
                fields.append(self._analyze_field(raw_field))

            submit_controls: list[dict[str, Any]] = []
            cancel_controls: list[dict[str, Any]] = []
            for raw_btn in raw_form.get("buttons", []):
                btn_label = (
                    redact_sensitive_text(
                        raw_btn.get("accessible_name") or raw_btn.get("text") or ""
                    )
                    or "Button"
                )
                btn_info = {
                    "element_key": raw_btn.get("element_key"),
                    "label": btn_label,
                    "input_type": raw_btn.get("input_type"),
                    "disabled": bool(raw_btn.get("disabled", False)),
                    "locator_candidates": [
                        c.model_dump() for c in build_locator_candidates(raw_btn)
                    ],
                }
                if _CANCEL_RE.search(btn_label) or raw_btn.get("input_type") == "reset":
                    cancel_controls.append(btn_info)
                else:
                    submit_controls.append(btn_info)

            purpose = self._infer_purpose(raw_form, fields, submit_controls, snapshot.url)
            forms.append(
                DiscoveredFormSchema(
                    form_identifier=str(raw_form.get("form_identifier", "form")),
                    name=redact_sensitive_text(raw_form.get("name")) or None,
                    inferred_purpose=purpose,
                    is_native_form=bool(raw_form.get("is_native_form", True)),
                    fields=fields,
                    submit_controls=submit_controls,
                    cancel_controls=cancel_controls,
                    validation_messages=[
                        redact_sensitive_text(m)
                        for m in raw_form.get("validation_messages", [])
                        if m
                    ],
                )
            )

        return forms

    def _analyze_field(self, raw_field: dict[str, Any]) -> FormFieldSchema:
        tag = str(raw_field.get("tag", "input"))
        input_type = raw_field.get("input_type")
        field_type = str(input_type or tag)
        required = bool(raw_field.get("required", False))
        validation_rules = dict(raw_field.get("validation_rules") or {})

        observed: dict[str, Any] = {}
        if required:
            observed["required"] = True
        if input_type and input_type != "text":
            observed["input_type"] = input_type
        for key in ("min", "max", "minlength", "maxlength", "pattern", "step", "aria_invalid"):
            if key in validation_rules:
                observed[key] = validation_rules[key]

        label = redact_sensitive_text(raw_field.get("label")) or None
        placeholder = redact_sensitive_text(raw_field.get("placeholder")) or None
        name_attr = redact_sensitive_text(raw_field.get("name_attr")) or None
        hint = " ".join(p for p in (label, placeholder, name_attr) if p).lower()

        inferred: list[str] = []
        if "email" in hint and input_type != "email":
            inferred.append("email_format_inferred_from_label")
        if ("phone" in hint or "tel" in hint) and input_type != "tel":
            inferred.append("phone_format_inferred_from_label")
        if ("url" in hint or "website" in hint) and input_type != "url":
            inferred.append("url_format_inferred_from_label")
        if ("confirm" in hint and "password" in hint) or "repeat password" in hint:
            inferred.append("must_match_password_field")
        if "required" in hint and not required:
            inferred.append("possibly_required_from_label_text")

        return FormFieldSchema(
            element_key=str(raw_field.get("element_key", "")),
            name=name_attr,
            label=label,
            placeholder=placeholder,
            field_type=field_type,
            required=required,
            disabled=bool(raw_field.get("disabled", False)),
            sensitive=bool(raw_field.get("sensitive", False)),
            observed_constraints=observed,
            inferred_constraints=inferred,
            options=[str(opt) for opt in raw_field.get("options", [])],
            locator_candidates=build_locator_candidates(raw_field),
        )

    @staticmethod
    def _infer_purpose(
        raw_form: dict[str, Any],
        fields: list[FormFieldSchema],
        submit_controls: list[dict[str, Any]],
        page_url: str,
    ) -> str:
        password_count = sum(1 for f in fields if f.field_type == "password")
        search_count = sum(
            1
            for f in fields
            if f.field_type == "search"
            or _SEARCH_RE.search(" ".join(p for p in (f.label, f.placeholder, f.name) if p))
        )
        submit_text = " ".join(str(c.get("label", "")) for c in submit_controls)
        form_name = str(raw_form.get("name") or raw_form.get("form_identifier") or "")
        context_text = f"{form_name} {submit_text} {page_url}".lower()

        if password_count >= 2 or (password_count >= 1 and _REGISTER_RE.search(context_text)):
            return "registration"
        if password_count == 1 or _LOGIN_RE.search(context_text):
            return "login"
        if search_count > 0 or _SEARCH_RE.search(context_text):
            return "search"
        if _SETTINGS_RE.search(context_text):
            return "settings"
        if len(fields) > 0:
            return "create_or_edit"
        return "unknown"
