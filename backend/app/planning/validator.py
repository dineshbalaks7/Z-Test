"""Deterministic test plan validation against schemas, Module 2 actions, discovery refs, and security."""

from app.core.config import Settings
from app.core.exceptions import TargetNotAuthorisedError
from app.core.security import validate_target_url_policy
from app.discovery.url_utils import is_same_origin
from app.planning.context_builder import ElementLookupIndex
from app.schemas.browser import LocatorSpec
from app.schemas.planning import (
    FUTURE_ASSERTION_TYPES,
    FUTURE_ONLY_ACTIONS,
    PlanValidationResultSchema,
    RequirementReferenceSchema,
    TestCaseSchema,
    ValidationIssueSchema,
)
from app.utils.datetime import utc_now

_SUPPORTED_LOCATOR_STRATEGIES = {"auto", "test_id", "role", "label", "placeholder", "text", "css"}


class TestPlanValidator:
    """Validates generated or edited test cases deterministically before approval or execution."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def validate(
        self,
        *,
        cases: list[TestCaseSchema],
        requirements: list[RequirementReferenceSchema],
        lookup: ElementLookupIndex,
    ) -> PlanValidationResultSchema:
        """Run all deterministic validation rules and return structured errors and warnings."""
        errors: list[ValidationIssueSchema] = []
        warnings: list[ValidationIssueSchema] = []
        checked_rules = [
            "schema_compliance",
            "plan_and_step_bounds",
            "supported_browser_actions",
            "valid_page_references",
            "valid_element_references",
            "locator_compatibility",
            "assertion_compatibility",
            "requirement_traceability",
            "authorised_navigation",
            "destructive_operation_safety",
        ]

        valid_req_ids = {r.req_id for r in requirements}

        if len(cases) == 0:
            errors.append(
                ValidationIssueSchema(
                    code="EMPTY_TEST_PLAN",
                    severity="error",
                    message="Test plan contains zero test cases.",
                )
            )

        if len(cases) > self.settings.PLANNING_MAX_TEST_CASES:
            errors.append(
                ValidationIssueSchema(
                    code="MAX_TEST_CASES_EXCEEDED",
                    severity="error",
                    message=(
                        f"Test plan contains {len(cases)} cases, exceeding PLANNING_MAX_TEST_CASES="
                        f"{self.settings.PLANNING_MAX_TEST_CASES}."
                    ),
                )
            )

        for case in cases:
            # Schema re-validation
            try:
                TestCaseSchema.model_validate(case.model_dump())
            except Exception as exc:
                errors.append(
                    ValidationIssueSchema(
                        code="SCHEMA_VALIDATION_FAILED",
                        severity="error",
                        message=str(exc),
                        test_case_id=case.id,
                    )
                )
                continue

            if len(case.steps) > self.settings.PLANNING_MAX_STEPS_PER_TEST:
                errors.append(
                    ValidationIssueSchema(
                        code="MAX_STEPS_EXCEEDED",
                        severity="error",
                        message=(
                            f"Test case '{case.title}' has {len(case.steps)} steps, exceeding "
                            f"PLANNING_MAX_STEPS_PER_TEST={self.settings.PLANNING_MAX_STEPS_PER_TEST}."
                        ),
                        test_case_id=case.id,
                    )
                )

            # Requirement traceability
            if not case.requirement_ids:
                errors.append(
                    ValidationIssueSchema(
                        code="MISSING_REQUIREMENT_TRACEABILITY",
                        severity="error",
                        message=f"Test case '{case.title}' has no linked requirement IDs.",
                        test_case_id=case.id,
                    )
                )
            else:
                unknown_reqs = [rid for rid in case.requirement_ids if valid_req_ids and rid not in valid_req_ids]
                if unknown_reqs:
                    errors.append(
                        ValidationIssueSchema(
                            code="INVALID_REQUIREMENT_REFERENCE",
                            severity="error",
                            message=f"Unknown requirement ID(s): {unknown_reqs}",
                            test_case_id=case.id,
                        )
                    )

            # Page references
            for pid in case.page_ids:
                if pid not in lookup.pages_by_id:
                    errors.append(
                        ValidationIssueSchema(
                            code="HALLUCINATED_PAGE_REFERENCE",
                            severity="error",
                            message=f"Test case references unknown page_id '{pid}'.",
                            test_case_id=case.id,
                        )
                    )

            # Step-level checks
            for step in case.steps:
                if step.action in FUTURE_ONLY_ACTIONS or step.is_future_capability:
                    warnings.append(
                        ValidationIssueSchema(
                            code="UNSUPPORTED_FUTURE_ACTION",
                            severity="warning",
                            message=f"Step {step.step_order} uses future action '{step.action}' not yet supported by Module 2.",
                            test_case_id=case.id,
                            step_order=step.step_order,
                        )
                    )

                if step.target_page_id and step.target_page_id not in lookup.pages_by_id:
                    errors.append(
                        ValidationIssueSchema(
                            code="HALLUCINATED_PAGE_REFERENCE",
                            severity="error",
                            message=f"Step {step.step_order} references unknown target_page_id '{step.target_page_id}'.",
                            test_case_id=case.id,
                            step_order=step.step_order,
                        )
                    )

                if step.target_element_id:
                    if not self._element_exists(step.target_page_id, step.target_element_id, case.page_ids, lookup):
                        errors.append(
                            ValidationIssueSchema(
                                code="HALLUCINATED_ELEMENT_REFERENCE",
                                severity="error",
                                message=(
                                    f"Step {step.step_order} references unknown element '{step.target_element_id}'."
                                ),
                                test_case_id=case.id,
                                step_order=step.step_order,
                            )
                        )

                if step.locator is not None:
                    if step.locator.strategy not in _SUPPORTED_LOCATOR_STRATEGIES:
                        errors.append(
                            ValidationIssueSchema(
                                code="UNSUPPORTED_LOCATOR_STRATEGY",
                                severity="error",
                                message=f"Step {step.step_order} uses unsupported locator strategy '{step.locator.strategy}'.",
                                test_case_id=case.id,
                                step_order=step.step_order,
                            )
                        )
                    elif not self._locator_is_grounded(step.locator, step.target_page_id, case.page_ids, lookup):
                        errors.append(
                            ValidationIssueSchema(
                                code="UNGROUNDED_LOCATOR",
                                severity="error",
                                message=(
                                    f"Step {step.step_order} locator ({step.locator.strategy}) does not match any discovered element or approved user locator."
                                ),
                                test_case_id=case.id,
                                step_order=step.step_order,
                            )
                        )

                if step.action == "navigate" and step.url:
                    try:
                        validate_target_url_policy(step.url, self.settings)
                    except TargetNotAuthorisedError as exc:
                        errors.append(
                            ValidationIssueSchema(
                                code="UNAUTHORISED_NAVIGATION_URL",
                                severity="error",
                                message=f"Step {step.step_order} navigation URL blocked: {exc.message}",
                                test_case_id=case.id,
                                step_order=step.step_order,
                            )
                        )
                    else:
                        if not self.settings.DISCOVERY_ALLOW_EXTERNAL_LINKS and not is_same_origin(
                            step.url, lookup.base_url
                        ):
                            errors.append(
                                ValidationIssueSchema(
                                    code="EXTERNAL_NAVIGATION_BLOCKED",
                                    severity="error",
                                    message=f"Step {step.step_order} navigates outside target application origin '{lookup.allowed_origin}'.",
                                    test_case_id=case.id,
                                    step_order=step.step_order,
                                )
                            )

            # Assertion checks
            if not case.assertions:
                warnings.append(
                    ValidationIssueSchema(
                        code="MISSING_ASSERTIONS",
                        severity="warning",
                        message=f"Test case '{case.title}' has no structured assertions and requires human review.",
                        test_case_id=case.id,
                    )
                )

            for assertion in case.assertions:
                if assertion.assertion_type in FUTURE_ASSERTION_TYPES or not assertion.supported_by_current_engine:
                    warnings.append(
                        ValidationIssueSchema(
                            code="FUTURE_ASSERTION_CAPABILITY",
                            severity="warning",
                            message=(
                                f"Assertion '{assertion.assertion_type}' requires additional execution capabilities and is flagged for review."
                            ),
                            test_case_id=case.id,
                        )
                    )
                if assertion.target_element_id and not self._element_exists(
                    None, assertion.target_element_id, case.page_ids, lookup
                ):
                    errors.append(
                        ValidationIssueSchema(
                            code="HALLUCINATED_ASSERTION_ELEMENT",
                            severity="error",
                            message=f"Assertion references unknown element '{assertion.target_element_id}'.",
                            test_case_id=case.id,
                        )
                    )

            if case.risk_level in {"high", "restricted"}:
                warnings.append(
                    ValidationIssueSchema(
                        code="HIGH_RISK_REQUIRES_APPROVAL",
                        severity="warning",
                        message=f"Test case '{case.title}' is classified as '{case.risk_level}' risk and requires explicit approval.",
                        test_case_id=case.id,
                    )
                )

        return PlanValidationResultSchema(
            is_valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            checked_rules=checked_rules,
            validated_at=utc_now(),
        )

    @staticmethod
    def _element_exists(
        target_page_id: str | None,
        element_ref: str,
        case_page_ids: list[str],
        lookup: ElementLookupIndex,
    ) -> bool:
        if element_ref in lookup.elements_by_id:
            return True
        if target_page_id and (target_page_id, element_ref) in lookup.elements_by_page_and_key:
            return True
        for pid in case_page_ids:
            if (pid, element_ref) in lookup.elements_by_page_and_key:
                return True
        return False

    @staticmethod
    def _locator_is_grounded(
        locator: LocatorSpec,
        target_page_id: str | None,
        case_page_ids: list[str],
        lookup: ElementLookupIndex,
    ) -> bool:
        # Check approved user-provided locators first
        for user_loc in lookup.approved_user_locators:
            if (
                user_loc.strategy == locator.strategy
                and user_loc.value == locator.value
                and user_loc.role == locator.role
                and user_loc.name == locator.name
            ):
                return True

        candidate_pages = [target_page_id] if target_page_id else list(case_page_ids)
        for pid in candidate_pages:
            if not pid:
                continue
            for (p_id, _el_key), el in lookup.elements_by_page_and_key.items():
                if p_id != pid:
                    continue
                for cand in el.locator_candidates:
                    if (
                        cand.strategy == locator.strategy
                        and cand.value == locator.value
                        and cand.role == locator.role
                        and cand.name == locator.name
                    ):
                        return True
        return False
