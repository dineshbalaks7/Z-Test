"""LLM-assisted test case generation and bounded validation repair."""

import json
import uuid

from app.core.config import Settings
from app.core.security import sanitise_url
from app.llm.service import LLMCallBudget, LLMService
from app.planning.context_builder import ElementLookupIndex, PreparedPlanningContext
from app.planning.llm_schemas import LLMGeneratedTestCase, LLMTestPlanBatchOutput
from app.planning.prompts import REPAIR_SYSTEM_PROMPT, TEST_GENERATION_SYSTEM_PROMPT
from app.schemas.browser import LocatorSpec
from app.schemas.planning import (
    AssertionSchema,
    AssumptionSchema,
    ElementReferenceSchema,
    PreconditionSchema,
    RequirementReferenceSchema,
    TestCaseSchema,
    TestStepSchema,
    ValidationIssueSchema,
)


class LLMTestGenerator:
    """Translates requirements and compact discovery context into structured TestCaseSchema items."""

    def __init__(self, llm_service: LLMService, settings: Settings) -> None:
        self.llm_service = llm_service
        self.settings = settings

    async def generate_cases(
        self,
        *,
        context: PreparedPlanningContext,
        requirements: list[RequirementReferenceSchema],
        budget: LLMCallBudget,
        max_cases: int,
        additional_instructions: str | None = None,
    ) -> list[TestCaseSchema]:
        """Generate requirement-driven scenarios via LLM within budget."""
        if budget.calls_made >= budget.max_calls or max_cases <= 0:
            return []

        req_payload = [
            {
                "req_id": r.req_id,
                "text": r.raw_text,
                "category": r.category,
                "explicit_expectations": r.explicit_expectations,
                "needs_clarification": r.needs_clarification,
            }
            for r in requirements
        ]
        user_prompt = (
            f"Generate up to {max_cases} high-value structured test cases covering these requirements "
            "(focus on functional flows, multi-step workflows, positive/negative scenarios, and regression checks; "
            "avoid duplicating trivial single-field boundary checks already covered deterministically).\n"
            + (f"<additional_instructions>{additional_instructions}</additional_instructions>\n" if additional_instructions else "")
            + f"<user_requirements>\n{json.dumps(req_payload, ensure_ascii=False)}\n</user_requirements>\n"
            + f"<untrusted_website_context>\n{context.compact_json}\n</untrusted_website_context>"
        )

        response = await self.llm_service.generate_structured(
            system_prompt=TEST_GENERATION_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=LLMTestPlanBatchOutput,
            purpose="test_case_generation",
            budget=budget,
        )

        return [
            self._convert_case(raw_case, context.lookup_index, requirements)
            for raw_case in response.parsed.test_cases[:max_cases]
        ]

    async def repair_invalid_cases(
        self,
        *,
        invalid_cases: list[TestCaseSchema],
        errors: list[ValidationIssueSchema],
        context: PreparedPlanningContext,
        requirements: list[RequirementReferenceSchema],
        budget: LLMCallBudget,
    ) -> list[TestCaseSchema]:
        """Perform a single bounded LLM repair pass when validation errors are repairable."""
        if budget.calls_made >= budget.max_calls:
            return invalid_cases

        repair_payload = {
            "validation_errors": [e.model_dump() for e in errors[:15]],
            "cases_to_fix": [
                {
                    "title": c.title,
                    "requirement_ids": c.requirement_ids,
                    "page_ids": c.page_ids,
                    "steps": [s.model_dump(exclude_none=True) for s in c.steps],
                }
                for c in invalid_cases[:10]
            ],
        }
        user_prompt = (
            "Repair the validation errors below using ONLY valid page_id and element_key values from the context.\n"
            f"<repair_request>\n{json.dumps(repair_payload, ensure_ascii=False)}\n</repair_request>\n"
            f"<untrusted_website_context>\n{context.compact_json}\n</untrusted_website_context>"
        )

        response = await self.llm_service.generate_structured(
            system_prompt=REPAIR_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=LLMTestPlanBatchOutput,
            purpose="validation_repair",
            budget=budget,
        )
        return [
            self._convert_case(raw_case, context.lookup_index, requirements)
            for raw_case in response.parsed.test_cases
        ]

    def _convert_case(
        self,
        raw: LLMGeneratedTestCase,
        lookup: ElementLookupIndex,
        requirements: list[RequirementReferenceSchema],
    ) -> TestCaseSchema:
        req_ids = list(raw.requirement_ids) or ([requirements[0].req_id] if requirements else ["REQ-1"])
        req_needs_clarification = any(
            r.needs_clarification for r in requirements if r.req_id in req_ids
        )

        steps: list[TestStepSchema] = []
        element_refs: list[ElementReferenceSchema] = []
        seen_el_refs: set[tuple[str | None, str | None]] = set()

        for idx, rs in enumerate(raw.steps, start=1):
            resolved_loc = self._resolve_locator_for_step(
                target_page_id=rs.target_page_id,
                target_element_key=rs.target_element_key,
                locator_strategy=rs.locator_strategy,
                locator_value=rs.locator_value,
                locator_role=rs.locator_role,
                locator_name=rs.locator_name,
                case_page_ids=raw.page_ids,
                lookup=lookup,
            )

            nav_url = rs.url
            if rs.action == "navigate" and not nav_url and rs.target_page_id:
                page = lookup.pages_by_id.get(rs.target_page_id)
                if page is not None:
                    nav_url = sanitise_url(page.normalised_url)

            steps.append(
                TestStepSchema(
                    step_order=idx,
                    action=rs.action,
                    description=rs.description,
                    locator=resolved_loc,
                    target_element_id=rs.target_element_key,
                    target_page_id=rs.target_page_id,
                    input_value=rs.input_value,
                    test_data_ref=rs.test_data_ref,
                    key=rs.key,
                    attribute=rs.attribute,
                    url=sanitise_url(nav_url) if nav_url else None,
                )
            )

            if rs.target_element_key and resolved_loc is not None:
                key_pair = (rs.target_page_id, rs.target_element_key)
                if key_pair not in seen_el_refs:
                    seen_el_refs.add(key_pair)
                    el_obj = (
                        lookup.elements_by_page_and_key.get((rs.target_page_id, rs.target_element_key))
                        if rs.target_page_id
                        else None
                    )
                    element_refs.append(
                        ElementReferenceSchema(
                            page_id=rs.target_page_id,
                            element_id=el_obj.id if el_obj else None,
                            element_key=rs.target_element_key,
                            label=el_obj.accessible_name if el_obj else None,
                            locator_used=resolved_loc,
                        )
                    )

        assertions: list[AssertionSchema] = []
        for ra in raw.assertions:
            a_loc = None
            if ra.target_element_key:
                a_loc = self._resolve_locator_for_step(
                    target_page_id=ra.target_page_id,
                    target_element_key=ra.target_element_key,
                    locator_strategy=None,
                    locator_value=None,
                    locator_role=None,
                    locator_name=None,
                    case_page_ids=raw.page_ids,
                    lookup=lookup,
                )
            assertions.append(
                AssertionSchema(
                    assertion_type=ra.assertion_type,
                    target_element_id=ra.target_element_key,
                    locator=a_loc,
                    expected_value=ra.expected_value,
                    match_mode=ra.match_mode,
                    evidence_source=ra.evidence_source,
                )
            )

        clarification_notes = list(raw.clarification_notes)
        needs_clarification = bool(raw.needs_clarification or req_needs_clarification)
        if any(a.requires_review for a in assertions):
            needs_clarification = True
            clarification_notes.append(
                "One or more assertions require additional execution capabilities or human review."
            )

        return TestCaseSchema(
            id=f"tc_{uuid.uuid4().hex[:12]}",
            signature="pending",
            title=raw.title,
            description=raw.description,
            category=raw.category,
            priority=raw.priority,
            suite_name=raw.suite_name,
            generation_source="llm",
            requirement_ids=req_ids,
            page_ids=list(dict.fromkeys(raw.page_ids)),
            element_references=element_refs,
            preconditions=[
                PreconditionSchema(id=f"pre_{i + 1}", description=p)
                for i, p in enumerate(raw.preconditions)
            ],
            steps=steps,
            expected_results=list(raw.expected_results),
            assertions=assertions,
            evidence_sources=list({a.evidence_source for a in assertions}) or req_ids,
            needs_clarification=needs_clarification,
            clarification_notes=list(dict.fromkeys(clarification_notes)),
            assumptions=[
                AssumptionSchema(
                    assumption_id=f"asm_{i + 1}",
                    description=text,
                    reason="Inferred during LLM requirement planning.",
                )
                for i, text in enumerate(raw.assumptions)
            ],
            cleanup_requirements=list(raw.cleanup_requirements),
        )

    @staticmethod
    def _resolve_locator_for_step(
        *,
        target_page_id: str | None,
        target_element_key: str | None,
        locator_strategy: str | None,
        locator_value: str | None,
        locator_role: str | None,
        locator_name: str | None,
        case_page_ids: list[str],
        lookup: ElementLookupIndex,
    ) -> LocatorSpec | None:
        # Prefer grounding directly from discovered ElementLookupIndex
        if target_element_key:
            search_pages = [target_page_id] if target_page_id else list(case_page_ids)
            for pid in search_pages:
                if not pid:
                    continue
                el = lookup.elements_by_page_and_key.get((pid, target_element_key))
                if el and el.locator_candidates:
                    c = el.locator_candidates[0]
                    return LocatorSpec(
                        strategy=c.strategy,
                        value=c.value,
                        role=c.role,
                        name=c.name,
                        exact=c.exact,
                    )

        if locator_strategy:
            return LocatorSpec(
                strategy=locator_strategy,  # type: ignore[arg-type]
                value=locator_value,
                role=locator_role,
                name=locator_name,
            )
        return None
