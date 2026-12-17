"""Modular deterministic redaction service for Module 9 evidence artifacts and telemetry."""

import copy
import re
from typing import Any

from app.core.security import redact_sensitive_text, sanitise_url
from app.schemas.evidence import RedactionSummary

_SENSITIVE_FIELD_KEYS = frozenset(
    {
        "password",
        "passwd",
        "passcode",
        "pwd",
        "secret",
        "client_secret",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "bearer",
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "session_id",
        "sessionid",
        "sid",
        "csrf_token",
        "xsrf_token",
        "private_key",
        "ssh_key",
        "pin",
        "cvv",
        "cvc",
        "ssn",
        "credit_card",
        "card_number",
    }
)

_EXTRA_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bgsk_[A-Za-z0-9_-]{12,}\b"), "gsk_[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "sk-[REDACTED]"),
    (re.compile(r"\b(?:postgres|postgresql|mysql|mongodb|redis)://[^\s\"']+@[^\s\"']+", re.I), "[REDACTED_CONNECTION_URI]"),
    (re.compile(r"(?i)(cookie|set-cookie)\s*[:=]\s*[^\r\n;]+"), r"\1=[REDACTED]"),
    (re.compile(r"\b(?:\d[ -]*?){13,19}\b"), "[REDACTED_CARD_NUMBER]"),
)


class RedactionService:
    """Deterministic field & pattern redactor preserving explicit awareness of redaction limits."""

    def redact_text(self, value: str | None) -> tuple[str, int]:
        """Redact known credential, header, URI, and token patterns from text."""
        if not value:
            return "", 0
        count = 0
        out = redact_sensitive_text(str(value))
        if out != value:
            count += 1
        for pat, repl in _EXTRA_SECRET_PATTERNS:
            new_out, n = pat.subn(repl, out)
            if n > 0:
                count += n
                out = new_out
        return out, count

    def redact_url(self, raw_url: str | None) -> tuple[str, int]:
        """Strip credentials and sensitive query parameters from URLs."""
        if not raw_url:
            return "", 0
        cleaned = sanitise_url(raw_url)
        cleaned2, n = self.redact_text(cleaned)
        return cleaned2, n + (1 if cleaned != raw_url else 0)

    def redact_payload(self, data: Any) -> tuple[Any, RedactionSummary]:
        """Recursively redact dictionaries/lists without mutating caller objects."""
        fields_redacted = 0
        patterns_masked = 0

        def _walk(obj: Any) -> Any:
            nonlocal fields_redacted, patterns_masked
            if isinstance(obj, dict):
                out: dict[str, Any] = {}
                for k, v in obj.items():
                    key_str = str(k)
                    key_norm = key_str.strip().lower().replace("-", "_")
                    if key_norm in _SENSITIVE_FIELD_KEYS or any(
                        tok in key_norm for tok in ("password", "secret", "token", "cookie", "authorization", "api_key")
                    ):
                        if v not in (None, "", "[REDACTED]"):
                            fields_redacted += 1
                        out[key_str] = "[REDACTED]" if v is not None else None
                    elif key_norm in {"url", "page_url", "redirect_from_url", "redirect_to_url", "source", "target_url"} and isinstance(v, str):
                        clean_u, u_cnt = self.redact_url(v)
                        patterns_masked += u_cnt
                        out[key_str] = clean_u
                    else:
                        out[key_str] = _walk(v)
                return out
            if isinstance(obj, list):
                return [_walk(item) for item in obj]
            if isinstance(obj, str):
                clean_s, s_cnt = self.redact_text(obj)
                patterns_masked += s_cnt
                return clean_s
            return copy.deepcopy(obj)

        sanitised = _walk(data)
        summary = RedactionSummary(
            applied=True,
            fields_redacted_count=fields_redacted,
            pattern_matches_masked=patterns_masked,
        )
        return sanitised, summary
