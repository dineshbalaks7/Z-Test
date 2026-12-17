"""Rule-based potential workflow detection from discovered pages, forms, and navigation."""

from dataclasses import dataclass
import re

from app.schemas.discovery import (
    DiscoveredElementSchema,
    DiscoveredFormSchema,
    DiscoveredPageSummary,
    NavigationEdgeSchema,
    PotentialWorkflowSchema,
)

_EDIT_RE = re.compile(r"\b(edit|update|modify|save\s+changes)\b", re.IGNORECASE)
_FILTER_RE = re.compile(r"\b(filter|sort|category|status|refine)\b", re.IGNORECASE)


@dataclass(slots=True)
class PageAnalysisBundle:
    """In-memory bundle pairing a persisted page summary with its elements and forms."""

    page: DiscoveredPageSummary
    elements: list[DiscoveredElementSchema]
    forms: list[DiscoveredFormSchema]


class WorkflowDetector:
    """Infers candidate application workflows from observed discovery artifacts without executing them."""

    def detect(
        self,
        bundles: list[PageAnalysisBundle],
        edges: list[NavigationEdgeSchema],
    ) -> list[PotentialWorkflowSchema]:
        """Identify candidate workflows with evidence, inferred steps, and approval metadata."""
        workflows: list[PotentialWorkflowSchema] = []
        pages_by_id = {b.page.id: b for b in bundles}
        seen_keys: set[str] = set()

        for bundle in bundles:
            page = bundle.page

            # 1. Form-driven workflows (login, search, create_record, edit_record)
            for form in bundle.forms:
                field_refs = [
                    {
                        "page_id": page.id,
                        "element_key": f.element_key,
                        "label": f.label or f.placeholder or f.name,
                        "field_type": f.field_type,
                    }
                    for f in form.fields[:15]
                ]
                submit_refs = [
                    {
                        "page_id": page.id,
                        "element_key": c.get("element_key"),
                        "label": c.get("label"),
                    }
                    for c in form.submit_controls[:5]
                ]

                if form.inferred_purpose == "login":
                    wf_key = f"login:{page.id}:{form.form_identifier}"
                    if wf_key not in seen_keys:
                        seen_keys.add(wf_key)
                        workflows.append(
                            PotentialWorkflowSchema(
                                workflow_key=wf_key,
                                name=f"User Login ({page.title or page.url})",
                                workflow_type="login",
                                related_page_ids=[page.id],
                                relevant_elements=field_refs + submit_refs,
                                observed_evidence=[
                                    f"Observed form '{form.form_identifier}' on {page.normalised_url} with password/login fields.",
                                    "Unverified hypothesis: workflow has not been executed.",
                                ],
                                inferred_steps=[
                                    f"Navigate to {page.normalised_url}",
                                    "Fill credential fields using authorised test account",
                                    "Activate login submit control and verify authenticated state",
                                ],
                                confidence_level="high",
                                confidence_score=0.88,
                                requires_approval=True,
                                potential_side_effects=["establishes_authenticated_session"],
                            )
                        )
                elif form.inferred_purpose == "search":
                    wf_key = f"search:{page.id}:{form.form_identifier}"
                    if wf_key not in seen_keys:
                        seen_keys.add(wf_key)
                        workflows.append(
                            PotentialWorkflowSchema(
                                workflow_key=wf_key,
                                name=f"Search ({page.title or page.url})",
                                workflow_type="search",
                                related_page_ids=[page.id],
                                relevant_elements=field_refs + submit_refs,
                                observed_evidence=[
                                    f"Observed search form '{form.form_identifier}' on {page.normalised_url}.",
                                    "Unverified hypothesis: workflow has not been executed.",
                                ],
                                inferred_steps=[
                                    f"Navigate to {page.normalised_url}",
                                    "Enter search query",
                                    "Submit search and inspect displayed results",
                                ],
                                confidence_level="high",
                                confidence_score=0.84,
                                requires_approval=False,
                                potential_side_effects=[],
                            )
                        )
                elif form.inferred_purpose in {"create_or_edit", "registration", "settings"}:
                    context = f"{page.normalised_url} {page.title} {form.name or ''} {' '.join(str(c.get('label', '')) for c in form.submit_controls)}"
                    is_edit = bool(_EDIT_RE.search(context)) or form.inferred_purpose == "settings"
                    wf_type = "edit_record" if is_edit else "create_record"
                    wf_key = f"{wf_type}:{page.id}:{form.form_identifier}"
                    if wf_key not in seen_keys:
                        seen_keys.add(wf_key)
                        workflows.append(
                            PotentialWorkflowSchema(
                                workflow_key=wf_key,
                                name=(
                                    f"Edit / Update Record ({page.title or form.form_identifier})"
                                    if is_edit
                                    else f"Create / Submit Record ({page.title or form.form_identifier})"
                                ),
                                workflow_type=wf_type,
                                related_page_ids=[page.id],
                                relevant_elements=field_refs + submit_refs,
                                observed_evidence=[
                                    f"Observed form '{form.form_identifier}' ({len(form.fields)} fields) on {page.normalised_url}.",
                                    "Unverified hypothesis: workflow has not been executed.",
                                ],
                                inferred_steps=[
                                    f"Navigate to {page.normalised_url}",
                                    "Populate required form fields with synthetic test data",
                                    "Submit form with approval and observe validation or state update",
                                ],
                                confidence_level="medium",
                                confidence_score=0.75,
                                requires_approval=True,
                                potential_side_effects=["mutates_application_state_or_database"],
                            )
                        )

            # 2. Filter records workflow on listing/search pages
            filter_controls = [
                {
                    "page_id": page.id,
                    "element_key": el.element_key,
                    "label": el.accessible_name or el.label or el.placeholder,
                    "category": el.category,
                }
                for el in bundle.elements
                if el.category in {"dropdown", "checkbox", "input"}
                and _FILTER_RE.search(
                    " ".join(p for p in (el.accessible_name, el.label, el.placeholder) if p)
                )
            ]
            if filter_controls and page.category in {"listing", "search", "reports"}:
                wf_key = f"filter_records:{page.id}"
                if wf_key not in seen_keys:
                    seen_keys.add(wf_key)
                    workflows.append(
                        PotentialWorkflowSchema(
                            workflow_key=wf_key,
                            name=f"Filter Records ({page.title or page.normalised_url})",
                            workflow_type="filter_records",
                            related_page_ids=[page.id],
                            relevant_elements=filter_controls[:10],
                            observed_evidence=[
                                f"Observed {len(filter_controls)} filter/sort control(s) on {page.category} page.",
                                "Unverified hypothesis: workflow has not been executed.",
                            ],
                            inferred_steps=[
                                f"Navigate to {page.normalised_url}",
                                "Adjust filter dropdown/checkbox controls",
                                "Verify displayed table or list updates",
                            ],
                            confidence_level="medium",
                            confidence_score=0.72,
                            requires_approval=False,
                            potential_side_effects=[],
                        )
                    )

        # 3. Pagination & View Record workflows from navigation edges
        pagination_by_source: dict[str, list[NavigationEdgeSchema]] = {}
        menu_nav_edges: list[NavigationEdgeSchema] = []
        for edge in edges:
            if edge.source_type == "pagination":
                pagination_by_source.setdefault(edge.source_page_id, []).append(edge)
            if edge.source_type in {"nav_menu", "sidebar", "tab"} and edge.target_page_id:
                menu_nav_edges.append(edge)

            # Listing -> Details view_record inference
            src_bundle = pages_by_id.get(edge.source_page_id)
            tgt_bundle = pages_by_id.get(edge.target_page_id) if edge.target_page_id else None
            if (
                src_bundle
                and tgt_bundle
                and src_bundle.page.category == "listing"
                and tgt_bundle.page.category == "details"
            ):
                wf_key = f"view_record:{src_bundle.page.id}:{tgt_bundle.page.id}"
                if wf_key not in seen_keys:
                    seen_keys.add(wf_key)
                    workflows.append(
                        PotentialWorkflowSchema(
                            workflow_key=wf_key,
                            name=f"View Record Details ({src_bundle.page.title or 'Listing'} -> {tgt_bundle.page.title or 'Details'})",
                            workflow_type="view_record",
                            related_page_ids=[src_bundle.page.id, tgt_bundle.page.id],
                            relevant_elements=[
                                {
                                    "page_id": src_bundle.page.id,
                                    "label": edge.label,
                                    "target_url": edge.normalised_target_url,
                                }
                            ],
                            observed_evidence=[
                                f"Observed navigation link '{edge.label or edge.normalised_target_url}' from listing page to details page.",
                                "Unverified hypothesis: workflow has not been executed.",
                            ],
                            inferred_steps=[
                                f"Open listing page {src_bundle.page.normalised_url}",
                                f"Select record link '{edge.label or edge.normalised_target_url}'",
                                f"Verify details render on {tgt_bundle.page.normalised_url}",
                            ],
                            confidence_level="medium",
                            confidence_score=0.76,
                            requires_approval=False,
                            potential_side_effects=[],
                        )
                    )

        for src_id, pg_edges in pagination_by_source.items():
            src_bundle = pages_by_id.get(src_id)
            if not src_bundle:
                continue
            related_ids = [src_id] + [
                e.target_page_id for e in pg_edges if e.target_page_id and e.target_page_id != src_id
            ]
            wf_key = f"pagination:{src_id}"
            if wf_key not in seen_keys:
                seen_keys.add(wf_key)
                workflows.append(
                    PotentialWorkflowSchema(
                        workflow_key=wf_key,
                        name=f"Paginate Results ({src_bundle.page.title or src_bundle.page.normalised_url})",
                        workflow_type="pagination",
                        related_page_ids=list(dict.fromkeys(related_ids)),
                        relevant_elements=[
                            {"page_id": src_id, "label": e.label, "target_url": e.normalised_target_url}
                            for e in pg_edges[:6]
                        ],
                        observed_evidence=[
                            f"Observed {len(pg_edges)} pagination link(s) on {src_bundle.page.normalised_url}.",
                            "Unverified hypothesis: workflow has not been executed.",
                        ],
                        inferred_steps=[
                            f"Open {src_bundle.page.normalised_url}",
                            "Click next/page link in pagination controls",
                            "Verify subsequent page slice loads",
                        ],
                        confidence_level="high",
                        confidence_score=0.82,
                        requires_approval=False,
                        potential_side_effects=[],
                    )
                )

        # 4. Primary Navigation workflow
        if menu_nav_edges:
            related_pages = list(
                dict.fromkeys(
                    [e.source_page_id for e in menu_nav_edges]
                    + [e.target_page_id for e in menu_nav_edges if e.target_page_id]
                )
            )
            workflows.append(
                PotentialWorkflowSchema(
                    workflow_key="navigation:primary",
                    name="Primary Application Navigation",
                    workflow_type="navigation",
                    related_page_ids=related_pages[:25],
                    relevant_elements=[
                        {
                            "page_id": e.source_page_id,
                            "source_type": e.source_type,
                            "label": e.label,
                            "target_url": e.normalised_target_url,
                        }
                        for e in menu_nav_edges[:15]
                    ],
                    observed_evidence=[
                        f"Observed {len(menu_nav_edges)} internal menu/sidebar/tab navigation transition(s).",
                        "Unverified hypothesis: workflow has not been executed.",
                    ],
                    inferred_steps=[
                        "Load entry page",
                        "Traverse discovered menu/sidebar/tab routes",
                        "Verify expected destination views render without errors",
                    ],
                    confidence_level="high",
                    confidence_score=0.85,
                    requires_approval=False,
                    potential_side_effects=[],
                )
            )

        return workflows
