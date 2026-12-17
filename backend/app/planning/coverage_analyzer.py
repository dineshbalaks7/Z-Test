"""Planned coverage computation distinguishing planned coverage from executed coverage."""

from app.schemas.discovery import ApplicationMapSchema
from app.schemas.planning import (
    CoverageSummarySchema,
    RequirementReferenceSchema,
    TestCaseSchema,
)


class CoverageAnalyzer:
    """Computes objective planned coverage against requirements and Module 3 discovery entities."""

    def analyze(
        self,
        *,
        app_map: ApplicationMapSchema,
        requirements: list[RequirementReferenceSchema],
        cases: list[TestCaseSchema],
    ) -> CoverageSummarySchema:
        """Compute planned-only coverage statistics and list uncovered items."""
        all_req_ids = [r.req_id for r in requirements]
        covered_reqs = {rid for c in cases for rid in c.requirement_ids}
        uncovered_reqs = [rid for rid in all_req_ids if rid not in covered_reqs]

        all_page_ids = [p.id for p in app_map.pages]
        covered_pages = sorted({pid for c in cases for pid in c.page_ids if pid in set(all_page_ids)})
        uncovered_pages = [pid for pid in all_page_ids if pid not in set(covered_pages)]

        covered_element_keys = {
            (ref.page_id, ref.element_key)
            for c in cases
            for ref in c.element_references
            if ref.element_key
        }
        for c in cases:
            for s in c.steps:
                if s.target_element_id:
                    covered_element_keys.add((s.target_page_id, s.target_element_id))

        covered_element_only_keys = {k for (_p, k) in covered_element_keys}

        covered_forms: list[str] = []
        total_req_fields = 0
        covered_req_fields = 0
        total_constraints = 0
        covered_constraints = 0
        uncovered_constraints: list[str] = []

        for form in app_map.forms:
            form_touched = False
            for fld in form.fields:
                is_fld_covered = (
                    (form.page_id, fld.element_key) in covered_element_keys
                    or fld.element_key in covered_element_only_keys
                )
                if is_fld_covered:
                    form_touched = True
                if fld.required:
                    total_req_fields += 1
                    if is_fld_covered:
                        covered_req_fields += 1
                for c_key in fld.observed_constraints:
                    total_constraints += 1
                    if is_fld_covered:
                        covered_constraints += 1
                    else:
                        uncovered_constraints.append(
                            f"{form.form_identifier}.{fld.element_key}:{c_key}"
                        )
            if form_touched and form.id:
                covered_forms.append(form.id)

        covered_workflows: list[str] = []
        covered_page_set = set(covered_pages)
        for wf in app_map.potential_workflows:
            if wf.id and any(pid in covered_page_set for pid in wf.related_page_ids):
                covered_workflows.append(wf.id)

        positive_count = sum(1 for c in cases if c.category in {"positive", "functional", "workflow", "navigation"})
        negative_count = sum(1 for c in cases if c.category in {"negative", "required_field", "format_validation", "error_handling"})
        boundary_count = sum(1 for c in cases if c.category == "boundary")

        return CoverageSummarySchema(
            is_executed_coverage=False,
            total_requirements=len(all_req_ids),
            covered_requirements=len([r for r in all_req_ids if r in covered_reqs]),
            uncovered_requirement_ids=uncovered_reqs,
            total_discovered_pages=len(all_page_ids),
            covered_page_ids=covered_pages,
            uncovered_page_ids=uncovered_pages,
            total_discovered_forms=len(app_map.forms),
            covered_form_ids=covered_forms,
            total_required_fields=total_req_fields,
            covered_required_fields=covered_req_fields,
            total_observed_constraints=total_constraints,
            covered_observed_constraints=covered_constraints,
            uncovered_constraints=uncovered_constraints[:50],
            total_potential_workflows=len(app_map.potential_workflows),
            covered_workflow_ids=covered_workflows,
            positive_test_count=positive_count,
            negative_test_count=negative_count,
            boundary_test_count=boundary_count,
        )
