"""Deterministic structural page fingerprinting with volatile-token scrubbing."""

from dataclasses import dataclass
import hashlib
import json
import re
from urllib.parse import urlparse

from app.discovery.dom_extractor import ExtractedPageSnapshot
from app.discovery.url_utils import normalise_url
from app.schemas.discovery import DiscoveredFormSchema

_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_ISO_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?Z?)?\b")
_LONG_DIGITS_RE = re.compile(r"\b\d{4,}\b")
_HASH_ID_RE = re.compile(r"#\d+\b")
_NUMERIC_SEGMENT_RE = re.compile(r"/\d+(?=/|$)")


def scrub_volatile_text(value: str | None) -> str:
    """Remove timestamps, UUIDs, and long numeric tokens from text before hashing."""
    if not value:
        return ""
    cleaned = _UUID_RE.sub("<UUID>", value.strip())
    cleaned = _ISO_TS_RE.sub("<TIMESTAMP>", cleaned)
    cleaned = _HASH_ID_RE.sub("#<ID>", cleaned)
    cleaned = _LONG_DIGITS_RE.sub("<NUM>", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def normalise_url_pattern(url: str) -> str:
    """Normalise URL path by replacing numeric/UUID path IDs with placeholders."""
    norm = normalise_url(url)
    parsed = urlparse(norm)
    path = _UUID_RE.sub("<UUID>", parsed.path)
    path = _NUMERIC_SEGMENT_RE.sub("/<ID>", path)
    query_keys = sorted({kv.split("=", 1)[0] for kv in parsed.query.split("&") if kv})
    return f"{parsed.scheme}://{parsed.netloc}{path}?keys={','.join(query_keys)}"


@dataclass(frozen=True, slots=True)
class PageFingerprintResult:
    """Deterministic URL+structure fingerprint and layout-only structure hash."""

    fingerprint: str
    structure_hash: str


class PageFingerprinter:
    """Computes deterministic SHA-256 page fingerprints for deduplication and regression baselines."""

    def compute(
        self,
        snapshot: ExtractedPageSnapshot,
        forms: list[DiscoveredFormSchema],
    ) -> PageFingerprintResult:
        """Compute deterministic structural and full page fingerprints."""
        headings_sig = [
            (h.level, scrub_volatile_text(h.text))
            for h in snapshot.headings[:25]
        ]

        elements_sig = sorted(
            (
                el.category,
                el.tag,
                el.role or "",
                scrub_volatile_text(el.accessible_name or el.label or el.placeholder),
                el.required,
            )
            for el in snapshot.elements
        )

        forms_sig = sorted(
            (
                form.inferred_purpose,
                form.is_native_form,
                tuple(
                    (f.field_type, scrub_volatile_text(f.label or f.placeholder or f.name), f.required)
                    for f in form.fields
                ),
            )
            for form in forms
        )

        nav_sig = sorted(
            (
                str(item.get("source_type", "anchor")),
                scrub_volatile_text(item.get("label")),
            )
            for item in snapshot.raw_nav_items[:60]
        )

        tables_sig = sorted(
            tuple(scrub_volatile_text(h) for h in table.headers)
            for table in snapshot.tables
        )

        structure_payload = {
            "headings": headings_sig,
            "elements": elements_sig,
            "forms": forms_sig,
            "navigation": nav_sig,
            "tables": tables_sig,
        }
        structure_json = json.dumps(structure_payload, sort_keys=True, separators=(",", ":"))
        structure_hash = hashlib.sha256(structure_json.encode("utf-8")).hexdigest()

        full_payload = {
            "url_pattern": normalise_url_pattern(snapshot.url),
            "structure_hash": structure_hash,
        }
        full_json = json.dumps(full_payload, sort_keys=True, separators=(",", ":"))
        fingerprint = hashlib.sha256(full_json.encode("utf-8")).hexdigest()

        return PageFingerprintResult(fingerprint=fingerprint, structure_hash=structure_hash)
