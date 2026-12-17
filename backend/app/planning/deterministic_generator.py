"""Deterministic programmatic test generation for predictable validation, boundary, and navigation cases."""

import uuid

from app.core.security import sanitise_url
from app.planning.context_builder import PreparedPlanningContext
from app.schemas.browser import LocatorSpec
from app.schemas.discovery import DiscoveredElementSchema, DiscoveredFormSchema, FormFieldSchema
from app.test_data.boundary_generator import BoundaryValueGenerator
from app.test_data.constraint_extractor import ConstraintExtractor
from app.schemas.planning import (
    AssertionSchema,
    AssumptionSchema,
    ElementReferenceSchema,
    PreconditionSchema,
    RequirementReferenceSchema,
    TestCaseSchema,
    TestDataReferenceSchema,
    TestStepSchema,
)


def _best_locator(field: FormFieldSchema, fallback_el: DiscoveredElementSchema | None) -> LocatorSpec:
    candidates = field.locator_candidates or (fallback_el.locator_candidates if fallback_el else [])
    if candidates:
        c = candidates[0]
        return LocatorSpec(strategy=c.strategy, value=c.value, role=c.role, name=c.name, exact=c.exact)
    if field.label:
        return LocatorSpec(strategy="label", value=field.label)
    if field.placeholder:
        return LocatorSpec(strategy="placeholder", value=field.placeholder)
    return LocatorSpec(strategy="css", value=f'[name="{field.name or field.element_key}"]')


class DeterministicTestGenerator:
    """Generates predictable boundary, required-field, format, and navigation tests with zero LLM calls."""

    def generate(
        self,
        *,
        context: PreparedPlanningContext,
        requirements: list[RequirementReferenceSchema],
        max_cases: int,
    ) -> list[TestCaseSchema]:
        """Produce deterministic TestCaseSchema items grounded strictly in discovery artifacts."""
        cases: list[TestCaseSchema] = []
        default_req_ids = [r.req_id for r in requirements[:2]] or ["REQ-1"]

        # 1. Form-driven deterministic rules (required fields, boundary lengths/ranges, format)
        for form in context.relevant_forms:
            if len(cases) >= max_cases:
                break
            page_id = form.page_id
            page = context.lookup_index.pages_by_id.get(page_id) if page_id else None
            if page is None:
                continue

            page_url = sanitise_url(page.normalised_url)
            submit_ctrl = form.submit_controls[0] if form.submit_controls else None
            submit_loc = self._submit_locator(submit_ctrl)
            submit_key = str(submit_ctrl.get("element_key")) if submit_ctrl and submit_ctrl.get("element_key") else None

            for fld in form.fields:
                if len(cases) >= max_cases:
                    break
                el_match = context.lookup_index.elements_by_page_and_key.get(
                    (page.id, fld.element_key)
                )
                fld_loc = _best_locator(fld, el_match)
                fld_name = fld.label or fld.placeholder or fld.name or fld.element_key

                # 1a. Required field missing submission test
                if fld.required and submit_loc is not None and not fld.disabled:
                    cases.append(
                        self._build_required_field_case(
                            page_id=page.id,
                            page_url=page_url,
                            form=form,
                            fld=fld,
                            fld_loc=fld_loc,
                            fld_name=fld_name,
                            submit_loc=submit_loc,
                            submit_key=submit_key,
                            req_ids=default_req_ids,
                        )
                    )

                # 1b. Boundary value analysis delegated to shared Module 7 BoundaryValueGenerator
                mini_form = DiscoveredFormSchema(
                    form_identifier=form.form_identifier,
                    inferred_purpose=form.inferred_purpose,
                    fields=[fld],
                )
                f_specs = ConstraintExtractor().extract(discovered_forms=[mini_form])
                bva_cases, _ = BoundaryValueGenerator().generate_for_fields(f_specs)
                obs = fld.observed_constraints
                for bcase in bva_cases:
                    if len(cases) >= max_cases:
                        break
                    if bcase.data_type == "length":
                        if bcase.boundary_position == "below_min" and "minlength" in obs:
                            min_len = int(obs["minlength"])
                            if min_len > 1:
                                cases.append(
                                    self._build_boundary_case(
                                        page_id=page.id,
                                        page_url=page_url,
                                        form=form,
                                        fld=fld,
                                        fld_loc=fld_loc,
                                        fld_name=fld_name,
                                        submit_loc=submit_loc,
                                        submit_key=submit_key,
                                        boundary_label=f"below minlength ({min_len - 1} chars)",
                                        test_value=str(bcase.value),
                                        expect_valid=False,
                                        req_ids=default_req_ids,
                                        constraint_desc=f"observed minlength={min_len}",
                                    )
                                )
                        elif bcase.boundary_position == "at_max" and "maxlength" in obs:
                            max_len = int(obs["maxlength"])
                            if 1 <= max_len <= 500:
                                cases.append(
                                    self._build_boundary_case(
                                        page_id=page.id,
                                        page_url=page_url,
                                        form=form,
                                        fld=fld,
                                        fld_loc=fld_loc,
                                        fld_name=fld_name,
                                        submit_loc=submit_loc,
                                        submit_key=submit_key,
                                        boundary_label=f"at maxlength ({max_len} chars)",
                                        test_value=str(bcase.value),
                                        expect_valid=True,
                                        req_ids=default_req_ids,
                                        constraint_desc=f"observed maxlength={max_len}",
                                    )
                                )
                    elif bcase.data_type in {"integer", "decimal"} and "min" in obs and "max" in obs:
                        if bcase.boundary_position == "below_min":
                            cases.append(
                                self._build_boundary_case(
                                    page_id=page.id,
                                    page_url=page_url,
                                    form=form,
                                    fld=fld,
                                    fld_loc=fld_loc,
                                    fld_name=fld_name,
                                    submit_loc=submit_loc,
                                    submit_key=submit_key,
                                    boundary_label=f"below numeric min ({bcase.value})",
                                    test_value=str(bcase.value),
                                    expect_valid=False,
                                    req_ids=default_req_ids,
                                    constraint_desc=f"observed min={obs['min']}",
                                )
                            )
                        elif bcase.boundary_position == "above_max":
                            cases.append(
                                self._build_boundary_case(
                                    page_id=page.id,
                                    page_url=page_url,
                                    form=form,
                                    fld=fld,
                                    fld_loc=fld_loc,
                                    fld_name=fld_name,
                                    submit_loc=submit_loc,
                                    submit_key=submit_key,
                                    boundary_label=f"above numeric max ({bcase.value})",
                                    test_value=str(bcase.value),
                                    expect_valid=False,
                                    req_ids=default_req_ids,
                                    constraint_desc=f"observed max={obs['max']}",
                                )
                            )

                # 1c. Format validation negative test
                if (
                    fld.field_type == "email"
                    or "email_format_inferred_from_label" in fld.inferred_constraints
                ) and len(cases) < max_cases:
                    cases.append(
                        self._build_boundary_case(
                            page_id=page.id,
                            page_url=page_url,
                            form=form,
                            fld=fld,
                            fld_loc=fld_loc,
                            fld_name=fld_name,
                            submit_loc=submit_loc,
                            submit_key=submit_key,
                            boundary_label="invalid email format",
                            test_value="not-an-email",
                            expect_valid=False,
                            req_ids=default_req_ids,
                            constraint_desc="email format validation",
                        )
                    )

        # 2. Deterministic navigation reachability tests for discovered non-destructive edges
        seen_nav_targets: set[str] = set()
        for edge in context.relevant_edges:
            if len(cases) >= max_cases:
                break
            if edge.status != "followed" or not edge.target_page_id:
                continue
            if edge.normalised_target_url in seen_nav_targets:
                continue
            src_page = context.lookup_index.pages_by_id.get(edge.source_page_id)
            tgt_page = context.lookup_index.pages_by_id.get(edge.target_page_id)
            if not src_page or not tgt_page or src_page.id == tgt_page.id or not edge.locator_candidates:
                continue

            seen_nav_targets.add(edge.normalised_target_url)
            c = edge.locator_candidates[0]
            link_loc = LocatorSpec(strategy=c.strategy, value=c.value, role=c.role, name=c.name, exact=c.exact)
            cases.append(
                TestCaseSchema(
                    id=f"tc_{uuid.uuid4().hex[:12]}",
                    signature="pending",
                    title=f"Navigate from {src_page.title or src_page.normalised_url} to {tgt_page.title or tgt_page.normalised_url}",
                    description=f"Verify internal navigation via '{edge.label or edge.normalised_target_url}' reaches the expected page.",
                    category="navigation",
                    priority="medium",
                    suite_name="Navigation",
                    generation_source="deterministic",
                    requirement_ids=default_req_ids,
                    page_ids=[src_page.id, tgt_page.id],
                    element_references=[
                        ElementReferenceSchema(
                            page_id=src_page.id,
                            label=edge.label,
                            locator_used=link_loc,
                        )
                    ],
                    preconditions=[
                        PreconditionSchema(
                            id="pre_1",
                            description=f"Start at {sanitise_url(src_page.normalised_url)}",
                            precondition_type="navigation",
                        )
                    ],
                    steps=[
                        TestStepSchema(
                            step_order=1,
                            action="navigate",
                            description=f"Open {sanitise_url(src_page.normalised_url)}",
                            target_page_id=src_page.id,
                            url=sanitise_url(src_page.normalised_url),
                        ),
                        TestStepSchema(
                            step_order=2,
                            action="click",
                            description=f"Click navigation link '{edge.label or edge.normalised_target_url}'",
                            target_page_id=src_page.id,
                            locator=link_loc,
                        ),
                    ],
                    expected_results=[
                        f"Browser navigates to {sanitise_url(tgt_page.normalised_url)}."
                    ],
                    assertions=[
                        AssertionSchema(
                            assertion_type="expected_url",
                            expected_value=sanitise_url(tgt_page.normalised_url),
                            match_mode="contains",
                            evidence_source=f"Discovered navigation edge to {tgt_page.id}",
                        )
                    ],
                    evidence_sources=[f"Discovery edge from {src_page.id} to {tgt_page.id}"],
                    risk_level="low",
                    requires_approval=True,
                )
            )

        # 3. Single-page / linkless site smoke fallback: if no forms or cross-page edges exist,
        # generate grounded page availability verification tests from discovered pages.
        if not cases:
            for page in context.relevant_pages:
                if len(cases) >= min(3, max_cases):
                    break
                page_url = sanitise_url(page.normalised_url)
                assertions: list[AssertionSchema] = [
                    AssertionSchema(
                        assertion_type="expected_url",
                        expected_value=page_url,
                        match_mode="contains",
                        evidence_source=f"Discovered page {page.id}",
                    )
                ]
                expected_results = [f"Browser loads {page_url} cleanly."]
                if page.title:
                    assertions.append(
                        AssertionSchema(
                            assertion_type="expected_title",
                            expected_value=page.title,
                            match_mode="contains",
                            evidence_source=f"Discovered page title for {page.id}",
                        )
                    )
                    expected_results.append(f"Page title contains '{page.title}'.")
                cases.append(
                    TestCaseSchema(
                        id=f"tc_{uuid.uuid4().hex[:12]}",
                        signature="pending",
                        title=f"Verify page loads: {page.title or page_url}",
                        description=f"Verify discovered page {page_url} is reachable and renders expected page identity.",
                        category="navigation",
                        priority="medium",
                        suite_name="Navigation",
                        generation_source="deterministic",
                        requirement_ids=default_req_ids,
                        page_ids=[page.id],
                        element_references=[],
                        preconditions=[],
                        steps=[
                            TestStepSchema(
                                step_order=1,
                                action="navigate",
                                description=f"Open {page_url}",
                                target_page_id=page.id,
                                url=page_url,
                            )
                        ],
                        expected_results=expected_results,
                        assertions=assertions,
                        evidence_sources=[f"Discovered page {page.id} ({page_url})"],
                        risk_level="low",
                        requires_approval=False,
                    )
                )

        return cases

    @staticmethod
    def _submit_locator(submit_ctrl: dict | None) -> LocatorSpec | None:
        if not submit_ctrl:
            return None
        locs = submit_ctrl.get("locator_candidates") or []
        if locs:
            first = locs[0]
            return LocatorSpec(
                strategy=first["strategy"],
                value=first.get("value"),
                role=first.get("role"),
                name=first.get("name"),
                exact=bool(first.get("exact", False)),
            )
        label = submit_ctrl.get("label")
        if label:
            return LocatorSpec(strategy="role", role="button", name=str(label))
        return None

    def _build_required_field_case(
        self,
        *,
        page_id: str,
        page_url: str,
        form: DiscoveredFormSchema,
        fld: FormFieldSchema,
        fld_loc: LocatorSpec,
        fld_name: str,
        submit_loc: LocatorSpec,
        submit_key: str | None,
        req_ids: list[str],
    ) -> TestCaseSchema:
        has_observed_msg = bool(form.validation_messages)
        assertions = [
            AssertionSchema(
                assertion_type="field_invalid",
                target_element_id=fld.element_key,
                locator=fld_loc,
                expected_value=True,
                match_mode="exact",
                evidence_source=f"Observed required=true on '{fld.element_key}' in form '{form.form_identifier}'",
            )
        ]
        if has_observed_msg:
            assertions.append(
                AssertionSchema(
                    assertion_type="visible_text",
                    expected_value=form.validation_messages[0],
                    match_mode="contains",
                    evidence_source=f"Observed validation message in form '{form.form_identifier}'",
                )
            )

        return TestCaseSchema(
            id=f"tc_{uuid.uuid4().hex[:12]}",
            signature="pending",
            title=f"Required field validation: {fld_name} left empty ({form.form_identifier})",
            description=f"Verify submitting '{form.form_identifier}' with required field '{fld_name}' empty triggers validation.",
            category="required_field",
            priority="high",
            suite_name=f"Form Validation — {form.form_identifier}",
            generation_source="deterministic",
            requirement_ids=req_ids,
            page_ids=[page_id],
            element_references=[
                ElementReferenceSchema(
                    page_id=page_id,
                    element_key=fld.element_key,
                    label=fld_name,
                    locator_used=fld_loc,
                )
            ],
            steps=[
                TestStepSchema(
                    step_order=1,
                    action="navigate",
                    description=f"Navigate to {page_url}",
                    target_page_id=page_id,
                    url=page_url,
                ),
                TestStepSchema(
                    step_order=2,
                    action="clear",
                    description=f"Ensure required field '{fld_name}' is empty",
                    target_page_id=page_id,
                    target_element_id=fld.element_key,
                    locator=fld_loc,
                ),
                TestStepSchema(
                    step_order=3,
                    action="click",
                    description="Attempt form submission",
                    target_page_id=page_id,
                    target_element_id=submit_key,
                    locator=submit_loc,
                ),
            ],
            expected_results=[
                f"Field '{fld_name}' fails required validation and form submission does not succeed."
            ],
            assertions=assertions,
            evidence_sources=[f"Discovered form '{form.form_identifier}' required constraint"],
            needs_clarification=not has_observed_msg,
            clarification_notes=(
                []
                if has_observed_msg
                else ["Exact error message text not observed during discovery; relying on field_invalid state."]
            ),
            assumptions=(
                []
                if has_observed_msg
                else [
                    AssumptionSchema(
                        assumption_id="asm_req_msg",
                        description="Browser/application marks empty required field invalid without asserting custom error string.",
                        reason="No custom validation message text was observed in discovery.",
                    )
                ]
            ),
        )

    def _build_boundary_case(
        self,
        *,
        page_id: str,
        page_url: str,
        form: DiscoveredFormSchema,
        fld: FormFieldSchema,
        fld_loc: LocatorSpec,
        fld_name: str,
        submit_loc: LocatorSpec | None,
        submit_key: str | None,
        boundary_label: str,
        test_value: str,
        expect_valid: bool,
        req_ids: list[str],
        constraint_desc: str,
    ) -> TestCaseSchema:
        data_ref_key = f"boundary_{fld.element_key}"
        steps = [
            TestStepSchema(
                step_order=1,
                action="navigate",
                description=f"Navigate to {page_url}",
                target_page_id=page_id,
                url=page_url,
            ),
            TestStepSchema(
                step_order=2,
                action="fill",
                description=f"Fill '{fld_name}' with {boundary_label}",
                target_page_id=page_id,
                target_element_id=fld.element_key,
                locator=fld_loc,
                input_value=None if fld.sensitive else test_value,
                test_data_ref=f"secret://boundary_{fld.element_key}" if fld.sensitive else data_ref_key,
            ),
        ]
        if submit_loc is not None:
            steps.append(
                TestStepSchema(
                    step_order=3,
                    action="click",
                    description="Trigger form validation / submission",
                    target_page_id=page_id,
                    target_element_id=submit_key,
                    locator=submit_loc,
                )
            )

        return TestCaseSchema(
            id=f"tc_{uuid.uuid4().hex[:12]}",
            signature="pending",
            title=f"Boundary test for {fld_name}: {boundary_label}",
            description=f"Verify '{fld_name}' behaviour against {constraint_desc}.",
            category="boundary" if "length" in constraint_desc or "min" in constraint_desc or "max" in constraint_desc else "format_validation",
            priority="medium",
            suite_name=f"Boundary & Format — {form.form_identifier}",
            generation_source="deterministic",
            requirement_ids=req_ids,
            page_ids=[page_id],
            element_references=[
                ElementReferenceSchema(
                    page_id=page_id,
                    element_key=fld.element_key,
                    label=fld_name,
                    locator_used=fld_loc,
                )
            ],
            steps=steps,
            expected_results=[
                f"Field '{fld_name}' is {'accepted as valid' if expect_valid else 'rejected as invalid'}."
            ],
            assertions=[
                AssertionSchema(
                    assertion_type="field_valid" if expect_valid else "field_invalid",
                    target_element_id=fld.element_key,
                    locator=fld_loc,
                    expected_value=True,
                    match_mode="exact",
                    evidence_source=f"{constraint_desc} on '{fld.element_key}'",
                )
            ],
            evidence_sources=[f"Discovery constraint: {constraint_desc}"],
            test_data_refs=[
                TestDataReferenceSchema(
                    ref_key=f"secret://boundary_{fld.element_key}" if fld.sensitive else data_ref_key,
                    data_type=fld.field_type,
                    source="boundary",
                    description=f"Synthetic boundary input ({boundary_label})",
                    is_sensitive=fld.sensitive,
                )
            ],
            needs_clarification=True,
            clarification_notes=[
                "Confirm whether custom inline validation text should also be asserted."
            ],
        )
