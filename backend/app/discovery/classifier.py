"""Deterministic rule-based page classification (zero LLM usage)."""

from dataclasses import dataclass
import re
from urllib.parse import urlparse

from app.discovery.dom_extractor import ExtractedPageSnapshot
from app.schemas.discovery import DiscoveredFormSchema, PageCategory

_ERROR_RE = re.compile(r"\b(404|500|502|503|not\s+found|server\s+error|access\s+denied|forbidden|error\s+occurred)\b", re.IGNORECASE)
_LOGIN_RE = re.compile(r"\b(log\s*in|sign\s*in|authenticate|welcome\s+back)\b", re.IGNORECASE)
_REGISTER_RE = re.compile(r"\b(register|sign\s*up|create\s+account|new\s+account)\b", re.IGNORECASE)
_SETTINGS_RE = re.compile(r"\b(settings|preferences|account\s+settings|profile|configuration)\b", re.IGNORECASE)
_REPORTS_RE = re.compile(r"\b(reports?|analytics|metrics|export\s+csv|export\s+pdf|summary\s+report)\b", re.IGNORECASE)
_DASHBOARD_RE = re.compile(r"\b(dashboard|overview|control\s+panel|workspace)\b", re.IGNORECASE)
_SEARCH_RE = re.compile(r"\b(search|find|lookup|results\s+for)\b", re.IGNORECASE)
_LISTING_RE = re.compile(r"\b(items|users|orders|products|projects|records|list|catalog|directory)\b", re.IGNORECASE)
_DETAILS_RE = re.compile(r"\b(details?|profile\s+of|view\s+item|overview\s+of)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    """Rule-based page category with heuristic confidence score and supporting evidence."""

    category: PageCategory
    heuristic_confidence: float
    evidence: list[str]


class PageClassifier:
    """Classifies pages using deterministic DOM, URL, and form heuristics."""

    def classify(
        self,
        snapshot: ExtractedPageSnapshot,
        forms: list[DiscoveredFormSchema],
        *,
        http_status: int | None = None,
    ) -> ClassificationResult:
        """Assign a rule-based page category and explain the observed heuristic evidence."""
        parsed = urlparse(snapshot.url)
        path_lower = parsed.path.lower()
        headings_text = " ".join(h.text for h in snapshot.headings)
        title_and_headings = f"{snapshot.title} {headings_text}".strip()
        form_purposes = {f.inferred_purpose for f in forms}

        if (http_status is not None and http_status >= 400) or _ERROR_RE.search(title_and_headings):
            evidence = [f"HTTP status {http_status}" if http_status and http_status >= 400 else "Error heading/title keywords matched"]
            evidence.append("Heuristic rule score (not a calibrated statistical probability).")
            return ClassificationResult(category="error_page", heuristic_confidence=0.9, evidence=evidence)

        if "registration" in form_purposes or _REGISTER_RE.search(f"{path_lower} {title_and_headings}"):
            evidence = []
            if "registration" in form_purposes:
                evidence.append("Observed registration form characteristics")
            if _REGISTER_RE.search(f"{path_lower} {title_and_headings}"):
                evidence.append("URL or heading matched registration keywords")
            evidence.append("Heuristic rule score (not a calibrated statistical probability).")
            return ClassificationResult(category="registration", heuristic_confidence=0.88, evidence=evidence)

        if "login" in form_purposes or _LOGIN_RE.search(f"{path_lower} {title_and_headings}"):
            evidence = []
            if "login" in form_purposes:
                evidence.append("Observed password-bearing login form")
            if _LOGIN_RE.search(f"{path_lower} {title_and_headings}"):
                evidence.append("URL or heading matched login keywords")
            evidence.append("Heuristic rule score (not a calibrated statistical probability).")
            return ClassificationResult(category="login", heuristic_confidence=0.9, evidence=evidence)

        if _SETTINGS_RE.search(f"{path_lower} {title_and_headings}") or "settings" in form_purposes:
            return ClassificationResult(
                category="settings",
                heuristic_confidence=0.82,
                evidence=[
                    "URL, heading, or form matched settings/preferences signals",
                    "Heuristic rule score (not a calibrated statistical probability).",
                ],
            )

        if _REPORTS_RE.search(f"{path_lower} {title_and_headings}"):
            return ClassificationResult(
                category="reports",
                heuristic_confidence=0.8,
                evidence=[
                    "URL or heading matched reporting/analytics keywords",
                    "Heuristic rule score (not a calibrated statistical probability).",
                ],
            )

        if _DASHBOARD_RE.search(f"{path_lower} {title_and_headings}"):
            return ClassificationResult(
                category="dashboard",
                heuristic_confidence=0.8,
                evidence=[
                    "URL or heading matched dashboard/overview keywords",
                    "Heuristic rule score (not a calibrated statistical probability).",
                ],
            )

        has_search_input = any(
            el.input_type == "search" or (el.category == "input" and _SEARCH_RE.search(el.accessible_name or el.placeholder or ""))
            for el in snapshot.elements
        )
        if ("search" in form_purposes or has_search_input) and (
            _SEARCH_RE.search(f"{path_lower} {title_and_headings}") or not snapshot.tables
        ):
            return ClassificationResult(
                category="search",
                heuristic_confidence=0.78,
                evidence=[
                    "Observed search input/form controls",
                    "Heuristic rule score (not a calibrated statistical probability).",
                ],
            )

        has_pagination = any(
            str(item.get("source_type")) == "pagination" for item in snapshot.raw_nav_items
        )
        if snapshot.tables or has_pagination or _LISTING_RE.search(path_lower):
            evidence = []
            if snapshot.tables:
                evidence.append(f"Observed {len(snapshot.tables)} data table(s)")
            if has_pagination:
                evidence.append("Observed pagination controls")
            if _LISTING_RE.search(path_lower):
                evidence.append("URL path matched collection/listing pattern")
            evidence.append("Heuristic rule score (not a calibrated statistical probability).")
            return ClassificationResult(category="listing", heuristic_confidence=0.8, evidence=evidence)

        if "create_or_edit" in form_purposes or len(forms) > 0:
            return ClassificationResult(
                category="data_entry_form",
                heuristic_confidence=0.76,
                evidence=[
                    f"Observed {len(forms)} non-login data entry form(s)",
                    "Heuristic rule score (not a calibrated statistical probability).",
                ],
            )

        if _DETAILS_RE.search(f"{path_lower} {title_and_headings}") or re.search(r"/\d+/?$", path_lower):
            return ClassificationResult(
                category="details",
                heuristic_confidence=0.7,
                evidence=[
                    "URL/heading matched detail-view pattern without write forms",
                    "Heuristic rule score (not a calibrated statistical probability).",
                ],
            )

        return ClassificationResult(
            category="unknown",
            heuristic_confidence=0.35,
            evidence=[
                "No strong deterministic rule matched page structure.",
                "Heuristic rule score (not a calibrated statistical probability).",
            ],
        )
