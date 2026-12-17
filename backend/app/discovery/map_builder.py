"""Assembles compact, filterable ApplicationMap payloads from persisted discovery records."""

from app.models.application import Application
from app.models.discovery import (
    DiscoveredElement,
    DiscoveredForm,
    DiscoveredPage,
    DiscoveryRun,
    NavigationEdge,
    PotentialWorkflow,
)
from app.repositories.discovery_repository import DiscoveryRepository
from app.schemas.discovery import (
    ApplicationMapSchema,
    DiscoveredElementSchema,
    DiscoveredFormSchema,
    DiscoveredPageDetail,
    DiscoveredPageSummary,
    HeadingSchema,
    LocatorCandidate,
    NavigationEdgeSchema,
    PageFingerprintSummary,
    PotentialWorkflowSchema,
    TableSummarySchema,
    DialogSummarySchema,
)


def page_model_to_summary(page: DiscoveredPage) -> DiscoveredPageSummary:
    """Convert a DiscoveredPage ORM entity to a compact summary schema."""
    return DiscoveredPageSummary(
        id=page.id,
        url=page.url,
        normalised_url=page.normalised_url,
        title=page.title,
        depth=page.depth,
        http_status=page.http_status,
        fingerprint=page.fingerprint,
        duplicate_of_page_id=page.duplicate_of_page_id,
        category=page.category,
        classification_confidence=page.classification_confidence,
        classification_evidence=list(page.classification_evidence_json or []),
        headings=[HeadingSchema(**h) for h in (page.headings_json or [])],
        auth_required=page.auth_required,
        discovered_at=page.discovered_at,
    )


def element_model_to_schema(el: DiscoveredElement) -> DiscoveredElementSchema:
    """Convert a DiscoveredElement ORM entity to its Pydantic schema."""
    return DiscoveredElementSchema(
        id=el.id,
        page_id=el.page_id,
        element_key=el.element_key,
        category=el.category,
        tag=el.tag,
        role=el.role,
        accessible_name=el.accessible_name,
        label=el.label,
        placeholder=el.placeholder,
        test_id=el.test_id,
        input_type=el.input_type,
        required=el.required,
        disabled=el.disabled,
        sensitive=el.sensitive,
        validation_rules=dict(el.validation_rules_json or {}),
        locator_candidates=[LocatorCandidate(**c) for c in (el.locator_candidates_json or [])],
        is_destructive_candidate=el.is_destructive_candidate,
        requires_approval=el.requires_approval,
    )


def form_model_to_schema(form: DiscoveredForm) -> DiscoveredFormSchema:
    """Convert a DiscoveredForm ORM entity to its Pydantic schema."""
    return DiscoveredFormSchema(
        id=form.id,
        page_id=form.page_id,
        form_identifier=form.form_identifier,
        name=form.name,
        inferred_purpose=form.inferred_purpose,
        is_native_form=form.is_native_form,
        fields=form.fields_json or [],
        submit_controls=form.submit_controls_json or [],
        cancel_controls=form.cancel_controls_json or [],
        validation_messages=list(form.validation_messages_json or []),
    )


def edge_model_to_schema(edge: NavigationEdge) -> NavigationEdgeSchema:
    """Convert a NavigationEdge ORM entity to its Pydantic schema."""
    return NavigationEdgeSchema(
        id=edge.id,
        source_page_id=edge.source_page_id,
        target_page_id=edge.target_page_id,
        target_url=edge.target_url,
        normalised_target_url=edge.normalised_target_url,
        source_type=edge.source_type,
        label=edge.label,
        locator_candidates=[LocatorCandidate(**c) for c in (edge.locator_candidates_json or [])],
        status=edge.status,
        requires_approval=edge.requires_approval,
    )


def workflow_model_to_schema(wf: PotentialWorkflow) -> PotentialWorkflowSchema:
    """Convert a PotentialWorkflow ORM entity to its Pydantic schema."""
    conf_level = wf.confidence_level if wf.confidence_level in {"high", "medium", "low"} else "medium"
    return PotentialWorkflowSchema(
        id=wf.id,
        workflow_key=wf.workflow_key,
        name=wf.name,
        workflow_type=wf.workflow_type,
        related_page_ids=list(wf.related_page_ids_json or []),
        relevant_elements=list(wf.relevant_elements_json or []),
        observed_evidence=list(wf.observed_evidence_json or []),
        inferred_steps=list(wf.inferred_steps_json or []),
        confidence_level=conf_level,  # type: ignore[arg-type]
        confidence_score=wf.confidence_score,
        requires_approval=wf.requires_approval,
        potential_side_effects=list(wf.potential_side_effects_json or []),
    )


def page_model_to_detail(
    page: DiscoveredPage,
    elements: list[DiscoveredElement],
    forms: list[DiscoveredForm],
    edges: list[NavigationEdge],
) -> DiscoveredPageDetail:
    """Build detailed page view combining summary, elements, forms, and outgoing edges."""
    summary = page_model_to_summary(page)
    return DiscoveredPageDetail(
        **summary.model_dump(),
        visible_text_excerpt=page.visible_text_excerpt,
        navigation_items=list(page.navigation_items_json or []),
        tables=[TableSummarySchema(**t) for t in (page.tables_json or [])],
        dialogs=[DialogSummarySchema(**d) for d in (page.dialogs_json or [])],
        validation_messages=list(page.validation_messages_json or []),
        elements=[element_model_to_schema(el) for el in elements],
        forms=[form_model_to_schema(f) for f in forms],
        outgoing_edges=[edge_model_to_schema(e) for e in edges],
    )


class ApplicationMapBuilder:
    """Builds compact or filtered ApplicationMapSchema instances from SQLite repositories."""

    def build(
        self,
        *,
        repo: DiscoveryRepository,
        application: Application,
        run: DiscoveryRun,
        page_id: str | None = None,
        form_id: str | None = None,
        workflow_id: str | None = None,
        category: str | None = None,
    ) -> ApplicationMapSchema:
        """Assemble the structured application map with optional page/form/workflow filters."""
        pages = list(repo.list_pages(run.id, page_id=page_id, category=category, limit=500))
        page_ids_scope = {p.id for p in pages}

        forms = list(repo.list_forms(run.id, page_id=page_id, form_id=form_id, limit=500))
        if category and not page_id:
            forms = [f for f in forms if f.page_id in page_ids_scope]

        elements = list(repo.list_elements(run.id, page_id=page_id))
        if category and not page_id:
            elements = [el for el in elements if el.page_id in page_ids_scope]
        if form_id:
            form_keys = {
                str(field.get("element_key"))
                for f in forms
                for field in (f.fields_json or [])
            }
            form_page_ids = {f.page_id for f in forms}
            elements = [
                el
                for el in elements
                if el.page_id in form_page_ids and el.element_key in form_keys
            ]

        edges = list(repo.list_edges(run.id, source_page_id=page_id))
        if category and not page_id:
            edges = [e for e in edges if e.source_page_id in page_ids_scope]

        workflows = list(repo.list_workflows(run.id, workflow_id=workflow_id, limit=200))
        if page_id:
            workflows = [w for w in workflows if page_id in (w.related_page_ids_json or [])]

        return ApplicationMapSchema(
            application_id=application.id,
            application_name=application.name,
            base_url=application.base_url,
            discovery_id=run.id,
            status=run.status,  # type: ignore[arg-type]
            pages=[page_model_to_summary(p) for p in pages],
            navigation_relationships=[edge_model_to_schema(e) for e in edges],
            interactive_elements=[element_model_to_schema(el) for el in elements],
            forms=[form_model_to_schema(f) for f in forms],
            potential_workflows=[workflow_model_to_schema(w) for w in workflows],
            page_fingerprints=[
                PageFingerprintSummary(
                    page_id=p.id,
                    normalised_url=p.normalised_url,
                    fingerprint=p.fingerprint,
                    duplicate_of_page_id=p.duplicate_of_page_id,
                    category=p.category,
                )
                for p in pages
            ],
            statistics=dict(run.stats_json or {}),
            warnings=list(run.warnings_json or []),
            coverage_limitations=list(run.limitations_json or []),
        )
