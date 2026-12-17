"""Context selection, sensitive data scrubbing, prompt-injection isolation, and element lookup index."""

from dataclasses import dataclass, field
import json
import re
from typing import Any

from app.core.config import Settings
from app.core.security import redact_sensitive_text, sanitise_url
from app.discovery.url_utils import extract_origin
from app.schemas.browser import LocatorSpec
from app.schemas.discovery import (
    ApplicationMapSchema,
    DiscoveredElementSchema,
    DiscoveredFormSchema,
    DiscoveredPageSummary,
    NavigationEdgeSchema,
    PotentialWorkflowSchema,
)

_TOKEN_WORD_RE = re.compile(r"[a-zA-Z0-9_]{3,}")
_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "page",
        "pages",
        "test",
        "tests",
        "testing",
        "verify",
        "check",
        "should",
        "must",
        "user",
        "users",
        "when",
        "into",
        "then",
        "valid",
        "invalid",
    }
)


@dataclass(slots=True)
class ElementLookupIndex:
    """Fast deterministic lookup index used during generation and validation."""

    base_url: str
    allowed_origin: str
    pages_by_id: dict[str, DiscoveredPageSummary] = field(default_factory=dict)
    elements_by_page_and_key: dict[tuple[str, str], DiscoveredElementSchema] = field(
        default_factory=dict
    )
    elements_by_id: dict[str, DiscoveredElementSchema] = field(default_factory=dict)
    forms_by_id: dict[str, DiscoveredFormSchema] = field(default_factory=dict)
    workflows_by_id: dict[str, PotentialWorkflowSchema] = field(default_factory=dict)
    approved_user_locators: list[LocatorSpec] = field(default_factory=list)


@dataclass(slots=True)
class PreparedPlanningContext:
    """Compact, sanitised context slice ready for deterministic and LLM planners."""

    compact_json: str
    context_chars: int
    truncated: bool
    relevant_pages: list[DiscoveredPageSummary]
    relevant_forms: list[DiscoveredFormSchema]
    relevant_elements: list[DiscoveredElementSchema]
    relevant_edges: list[NavigationEdgeSchema]
    relevant_workflows: list[PotentialWorkflowSchema]
    lookup_index: ElementLookupIndex


class ContextBuilder:
    """Selects only requirement-relevant discovery artifacts within configured character budgets."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build(
        self,
        *,
        app_map: ApplicationMapSchema,
        requirements_text: str,
        target_page_ids: list[str] | None = None,
        target_form_ids: list[str] | None = None,
        target_workflow_ids: list[str] | None = None,
        approved_user_locators: list[LocatorSpec] | None = None,
    ) -> PreparedPlanningContext:
        """Filter, sanitise, and compact the Module 3 ApplicationMap for planning."""
        keywords = self._extract_keywords(requirements_text)

        # Build full lookup index over the discovered application for deterministic validation
        lookup = ElementLookupIndex(
            base_url=app_map.base_url,
            allowed_origin=extract_origin(app_map.base_url),
            pages_by_id={p.id: p for p in app_map.pages},
            forms_by_id={f.id: f for f in app_map.forms if f.id},
            workflows_by_id={w.id: w for w in app_map.potential_workflows if w.id},
            approved_user_locators=list(approved_user_locators or []),
        )
        for el in app_map.interactive_elements:
            if el.id:
                lookup.elements_by_id[el.id] = el
            if el.page_id:
                lookup.elements_by_page_and_key[(el.page_id, el.element_key)] = el

        # Select relevant pages
        explicit_page_ids = set(target_page_ids or [])
        explicit_form_ids = set(target_form_ids or [])
        explicit_wf_ids = set(target_workflow_ids or [])

        if explicit_form_ids:
            for form in app_map.forms:
                if form.id in explicit_form_ids and form.page_id:
                    explicit_page_ids.add(form.page_id)
        if explicit_wf_ids:
            for wf in app_map.potential_workflows:
                if wf.id in explicit_wf_ids:
                    explicit_page_ids.update(wf.related_page_ids)

        if explicit_page_ids:
            selected_pages = [p for p in app_map.pages if p.id in explicit_page_ids]
        else:
            scored_pages = sorted(
                app_map.pages,
                key=lambda p: self._score_page(p, app_map, keywords),
                reverse=True,
            )
            matched = [p for p in scored_pages if self._score_page(p, app_map, keywords) > 0]
            selected_pages = matched[:10] if matched else scored_pages[:8]

        selected_page_ids = {p.id for p in selected_pages}
        selected_forms = [
            f
            for f in app_map.forms
            if (not explicit_form_ids or f.id in explicit_form_ids)
            and (f.page_id in selected_page_ids)
        ]
        selected_elements = [
            el for el in app_map.interactive_elements if el.page_id in selected_page_ids
        ]
        selected_edges = [
            e
            for e in app_map.navigation_relationships
            if e.source_page_id in selected_page_ids
            and e.status in {"followed", "queued_skipped_limit"}
        ]
        selected_workflows = [
            w
            for w in app_map.potential_workflows
            if (not explicit_wf_ids or w.id in explicit_wf_ids)
            and (
                not selected_page_ids
                or any(pid in selected_page_ids for pid in w.related_page_ids)
            )
        ]

        # Serialize compactly under PLANNING_MAX_CONTEXT_CHARS, trimming progressively if needed
        max_chars = self.settings.PLANNING_MAX_CONTEXT_CHARS
        compact_obj = self._serialise_compact_payload(
            app_map=app_map,
            pages=selected_pages,
            forms=selected_forms,
            elements=selected_elements,
            edges=selected_edges,
            workflows=selected_workflows,
            approved_user_locators=lookup.approved_user_locators,
        )
        compact_json = json.dumps(compact_obj, separators=(",", ":"), ensure_ascii=False)
        truncated = False

        if len(compact_json) > max_chars:
            truncated = True
            # Progressive trim: reduce edges, then element locator candidate count, then element count
            compact_obj = self._serialise_compact_payload(
                app_map=app_map,
                pages=selected_pages[:6],
                forms=selected_forms[:12],
                elements=selected_elements[:60],
                edges=selected_edges[:20],
                workflows=selected_workflows[:10],
                approved_user_locators=lookup.approved_user_locators,
                max_locators=1,
            )
            compact_json = json.dumps(compact_obj, separators=(",", ":"), ensure_ascii=False)
            if len(compact_json) > max_chars:
                # Keep valid structured JSON; slicing can cut a string or identifier in half.
                for key in ["navigation", "edges", "navigation_relationships", "workflows", "forms", "elements", "pages"]:
                    values = compact_obj.get(key)
                    while isinstance(values, list) and values and len(compact_json) > max_chars:
                        values.pop()
                        compact_json = json.dumps(compact_obj, separators=(",", ":"), ensure_ascii=False)
                if len(compact_json) > max_chars:
                    compact_json = json.dumps({"base_url": compact_obj.get("base_url"), "pages": [], "elements": [], "truncated": True})

        return PreparedPlanningContext(
            compact_json=compact_json,
            context_chars=len(compact_json),
            truncated=truncated,
            relevant_pages=selected_pages,
            relevant_forms=selected_forms,
            relevant_elements=selected_elements,
            relevant_edges=selected_edges,
            relevant_workflows=selected_workflows,
            lookup_index=lookup,
        )

    @staticmethod
    def _extract_keywords(text: str) -> set[str]:
        words = {w.lower() for w in _TOKEN_WORD_RE.findall(text)}
        return {w for w in words if w not in _STOP_WORDS}

    @staticmethod
    def _score_page(
        page: DiscoveredPageSummary,
        app_map: ApplicationMapSchema,
        keywords: set[str],
    ) -> int:
        if not keywords:
            return 1
        haystack = " ".join(
            [
                page.normalised_url,
                page.title,
                page.category,
                " ".join(h.text for h in page.headings),
            ]
        ).lower()
        score = sum(3 for kw in keywords if kw in haystack)
        for form in app_map.forms:
            if form.page_id == page.id:
                form_text = f"{form.form_identifier} {form.inferred_purpose} " + " ".join(
                    f"{f.label or ''} {f.name or ''} {f.placeholder or ''}" for f in form.fields
                )
                score += sum(2 for kw in keywords if kw in form_text.lower())
        return score

    @staticmethod
    def _serialise_compact_payload(
        *,
        app_map: ApplicationMapSchema,
        pages: list[DiscoveredPageSummary],
        forms: list[DiscoveredFormSchema],
        elements: list[DiscoveredElementSchema],
        edges: list[NavigationEdgeSchema],
        workflows: list[PotentialWorkflowSchema],
        approved_user_locators: list[LocatorSpec],
        max_locators: int = 2,
    ) -> dict[str, Any]:
        return {
            "application_id": app_map.application_id,
            "base_url": sanitise_url(app_map.base_url),
            "pages": [
                {
                    "page_id": p.id,
                    "url": sanitise_url(p.normalised_url),
                    "title": redact_sensitive_text(p.title),
                    "category": p.category,
                    "headings": [redact_sensitive_text(h.text) for h in p.headings[:6]],
                    "auth_required": p.auth_required,
                }
                for p in pages
            ],
            "forms": [
                {
                    "form_id": f.id,
                    "page_id": f.page_id,
                    "identifier": f.form_identifier,
                    "purpose": f.inferred_purpose,
                    "fields": [
                        {
                            "element_key": fld.element_key,
                            "type": fld.field_type,
                            "label": redact_sensitive_text(fld.label) or None,
                            "required": fld.required,
                            "sensitive": fld.sensitive,
                            "observed_constraints": fld.observed_constraints,
                            "inferred_constraints": fld.inferred_constraints,
                            "options": fld.options[:15],
                        }
                        for fld in f.fields[:20]
                    ],
                    "submit_controls": [
                        {
                            "element_key": c.get("element_key"),
                            "label": redact_sensitive_text(str(c.get("label") or "")),
                        }
                        for c in f.submit_controls[:4]
                    ],
                    "validation_messages": [
                        redact_sensitive_text(m) for m in f.validation_messages[:5]
                    ],
                }
                for f in forms
            ],
            "elements": [
                {
                    "page_id": el.page_id,
                    "element_key": el.element_key,
                    "category": el.category,
                    "role": el.role,
                    "label": redact_sensitive_text(el.accessible_name or el.label or el.placeholder),
                    "required": el.required,
                    "disabled": el.disabled,
                    "sensitive": el.sensitive,
                    "destructive": el.is_destructive_candidate,
                    "locators": [
                        c.model_dump(exclude_none=True)
                        for c in el.locator_candidates[:max_locators]
                    ],
                }
                for el in elements[:80]
            ],
            "navigation": [
                {
                    "from_page_id": e.source_page_id,
                    "to_page_id": e.target_page_id,
                    "to_url": sanitise_url(e.normalised_target_url),
                    "label": redact_sensitive_text(e.label),
                }
                for e in edges[:35]
            ],
            "workflows": [
                {
                    "workflow_id": w.id,
                    "type": w.workflow_type,
                    "name": redact_sensitive_text(w.name),
                    "page_ids": w.related_page_ids,
                    "requires_approval": w.requires_approval,
                    "inferred_steps": w.inferred_steps[:5],
                }
                for w in workflows[:12]
            ],
            "approved_user_locators": [loc.model_dump(exclude_none=True) for loc in approved_user_locators],
        }
