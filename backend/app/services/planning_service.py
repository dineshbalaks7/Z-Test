"""AI test planning orchestration service, caching, versioning, approval workflow, and recovery."""

import asyncio
from dataclasses import dataclass
import logging
import uuid

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import NotFoundError, PlanApprovalError, ValidationError, LLMError
from app.database.session import SessionLocal
from app.discovery.map_builder import ApplicationMapBuilder
from app.llm.base import BaseLLMProvider
from app.llm.service import LLMCallBudget, LLMService
from app.models.discovery import DiscoveryRun
from app.models.planning import (
    ApprovalRecord,
    LLMUsageMetric,
    PlanCoverageReport,
    PlanValidationResult,
    RequirementReference,
    TestAssertion,
    TestCase,
    TestPlan,
    TestPlanVersion,
    TestStep,
    TestSuite,
)
from app.planning.cache import PlanCacheKeyBuilder
from app.planning.context_builder import ContextBuilder
from app.planning.coverage_analyzer import CoverageAnalyzer
from app.planning.deduplicator import TestCaseDeduplicator, compute_test_signature
from app.planning.deterministic_generator import DeterministicTestGenerator
from app.planning.llm_generator import LLMTestGenerator
from app.planning.requirement_analyzer import RequirementAnalyzer
from app.planning.risk_classifier import RiskClassifier
from app.planning.validator import TestPlanValidator
from app.repositories.application_repository import ApplicationRepository
from app.repositories.discovery_repository import DiscoveryRepository
from app.repositories.planning_repository import PlanningRepository
from app.schemas.browser import LocatorSpec
from app.schemas.discovery import ApplicationMapSchema
from app.schemas.planning import (
    ApprovalRecordSchema,
    AssertionSchema,
    AssumptionSchema,
    CoverageSummarySchema,
    ElementReferenceSchema,
    LLMUsageMetricSchema,
    PlanApprovalRequest,
    PlanValidationResultSchema,
    PreconditionSchema,
    RegenerateScenariosRequest,
    RequirementReferenceSchema,
    StartPlanningRequest,
    TestCaseApprovalRequest,
    TestCaseSchema,
    TestDataReferenceSchema,
    TestPlanDetailSchema,
    TestPlanSummarySchema,
    TestPlanVersionSchema,
    TestStepSchema,
    TestSuiteSchema,
    UpdateTestCaseRequest,
    ValidationIssueSchema,
)
from app.utils.datetime import utc_now

logger = logging.getLogger("ztest.services.planning")


@dataclass(slots=True)
class _ActivePlanJob:
    task: asyncio.Task[None]
    cancel_event: asyncio.Event


class PlanningCoordinator:
    """Manages bounded background test-plan generation jobs, cancellation, and startup recovery."""

    def __init__(
        self,
        settings: Settings,
        llm_provider: BaseLLMProvider | None = None,
    ) -> None:
        self.settings = settings
        self.llm_provider = llm_provider
        if self.llm_provider is None and settings.DEMO_SCRIPTED_LLM:
            if settings.APP_ENV not in {'development', 'testing'}:
                raise ValueError('Scripted demo provider is only available locally')
            from app.demo_provider import demo_provider
            self.llm_provider = demo_provider()
        self._active_jobs: dict[str, _ActivePlanJob] = {}

    def recover_on_startup(self) -> int:
        """Mark any leftover 'generating' plans from an unexpected restart as failed."""
        with SessionLocal() as db:
            inspector = inspect(db.get_bind())
            if not inspector.has_table("test_plans"):
                return 0
            recovered = PlanningRepository(db).mark_stale_generating_plans_failed()
            db.commit()
            if recovered:
                logger.warning(
                    "Recovered interrupted test planning jobs on startup",
                    extra={"recovered_count": recovered},
                )
            return recovered

    def start_background_generation(
        self,
        *,
        plan_id: str,
        request_payload: StartPlanningRequest,
        cache_key: str | None,
    ) -> None:
        """Launch a bounded async generation job for a persisted TestPlan."""
        cancel_event = asyncio.Event()
        task = asyncio.create_task(
            self._run_generation_job(
                plan_id=plan_id,
                request_payload=request_payload,
                cache_key=cache_key,
                cancel_event=cancel_event,
            ),
            name=f"ztest-planning-{plan_id[:8]}",
        )
        self._active_jobs[plan_id] = _ActivePlanJob(task=task, cancel_event=cancel_event)
        task.add_done_callback(lambda _t: self._active_jobs.pop(plan_id, None))

    def request_cancel(self, plan_id: str) -> bool:
        """Signal an active generation job to cancel cleanly."""
        job = self._active_jobs.get(plan_id)
        if job is None:
            return False
        job.cancel_event.set()
        return True

    async def await_job(self, plan_id: str) -> None:
        """Await completion of an active background generation job (primarily for tests)."""
        job = self._active_jobs.get(plan_id)
        if job is not None:
            await job.task

    async def shutdown(self) -> None:
        """Cancel and await active generation tasks on application shutdown."""
        jobs = list(self._active_jobs.values())
        for job in jobs:
            job.cancel_event.set()
        for job in jobs:
            try:
                await job.task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug("Ignored planning shutdown error", extra={"error": str(exc)})
        self._active_jobs.clear()

    async def _run_generation_job(
        self,
        *,
        plan_id: str,
        request_payload: StartPlanningRequest,
        cache_key: str | None,
        cancel_event: asyncio.Event,
    ) -> None:
        llm_service = LLMService(self.settings, provider=self.llm_provider)
        budget = LLMCallBudget(max_calls=self.settings.PLANNING_MAX_LLM_CALLS)
        use_llm = self.settings.PLANNING_LLM_ENABLED and request_payload.use_llm is not False
        if not use_llm:
            budget.max_calls = 0
        context_builder = ContextBuilder(self.settings)
        req_analyzer = RequirementAnalyzer(llm_service)
        det_generator = DeterministicTestGenerator()
        llm_generator = LLMTestGenerator(llm_service, self.settings)
        risk_classifier = RiskClassifier(self.settings)
        deduplicator = TestCaseDeduplicator()
        validator = TestPlanValidator(self.settings)
        coverage_analyzer = CoverageAnalyzer()

        try:
            with SessionLocal() as db:
                plan = db.get(TestPlan, plan_id)
                if plan is None:
                    return
                plan.status = "generating"
                plan.started_at = utc_now()
                db.commit()

                app_map = _load_app_map(db, request_payload.discovery_run_id)

            if cancel_event.is_set():
                _mark_cancelled(plan_id)
                return

            context = context_builder.build(
                app_map=app_map,
                requirements_text=request_payload.requirements_text,
                target_page_ids=request_payload.target_page_ids,
                target_form_ids=request_payload.target_form_ids,
                target_workflow_ids=request_payload.target_workflow_ids,
                approved_user_locators=request_payload.approved_user_locators,
            )

            warnings: list[str] = []
            degraded = False
            try:
                requirements = await req_analyzer.analyze(
                    requirements_text=request_payload.requirements_text,
                    context=context,
                    budget=budget,
                )
            except LLMError as exc:
                degraded = True
                warnings.append(f"AI requirement analysis unavailable ({exc.error_code}). Using deterministic discovery-derived cases only; requirement coverage may be incomplete.")
                requirements = req_analyzer.analyze_without_llm(request_payload.requirements_text)
                budget.max_calls = budget.calls_made  # No further calls in a throttled job.

            if cancel_event.is_set():
                _mark_cancelled(plan_id)
                return

            max_total = self.settings.PLANNING_MAX_TEST_CASES
            det_cases = det_generator.generate(
                context=context,
                requirements=requirements,
                max_cases=max(1, max_total // 2),
            )

            remaining_slots = max(0, max_total - len(det_cases))
            llm_cases: list[TestCaseSchema] = []
            if not use_llm:
                warnings.append("Offline deterministic planning: AI generation is disabled.")
            if context.truncated:
                warnings.append(
                    f"Application context exceeded PLANNING_MAX_CONTEXT_CHARS={self.settings.PLANNING_MAX_CONTEXT_CHARS} and was compacted."
                )

            if remaining_slots > 0 and budget.calls_made < budget.max_calls:
                try:
                    llm_cases = await llm_generator.generate_cases(
                        context=context,
                        requirements=requirements,
                        budget=budget,
                        max_cases=remaining_slots,
                    )
                except PydanticValidationError as exc:
                    warnings.append(f"Initial LLM output required bounded repair: {exc}")
                    llm_cases = []
                except LLMError as exc:
                    degraded = True
                    if det_cases:
                        warnings.append(f"AI scenario generation unavailable ({exc.error_code}). Kept deterministic discovery-derived cases; review their limited requirement coverage.")
                    else:
                        warnings.append(f"AI scenario generation unavailable ({exc.error_code}) and no deterministic discovery-derived cases could be created for this target.")
                    llm_cases = []
                    budget.max_calls = budget.calls_made

                # Bounded single repair pass if LLM-generated cases fail deterministic validation
                if llm_cases:
                    pre_val = validator.validate(
                        cases=llm_cases,
                        requirements=requirements,
                        lookup=context.lookup_index,
                    )
                    if not pre_val.is_valid and budget.calls_made < budget.max_calls:
                        warnings.append(
                            f"LLM batch had {len(pre_val.errors)} validation issue(s); attempting bounded repair."
                        )
                        try:
                            repaired = await llm_generator.repair_invalid_cases(
                                invalid_cases=llm_cases,
                                errors=pre_val.errors,
                                context=context,
                                requirements=requirements,
                                budget=budget,
                            )
                            if repaired:
                                llm_cases = repaired
                        except Exception as repair_exc:
                            warnings.append(f"Bounded LLM repair failed: {repair_exc}")

            if cancel_event.is_set():
                _mark_cancelled(plan_id)
                return

            combined = [
                risk_classifier.classify_and_harden(c, context.lookup_index)
                for c in (det_cases + llm_cases)
            ]
            unique_cases, removed_dups = deduplicator.deduplicate(combined)
            unique_cases = unique_cases[:max_total]
            if removed_dups:
                warnings.append(f"Removed {removed_dups} canonical duplicate test case(s).")

            validation = validator.validate(
                cases=unique_cases,
                requirements=requirements,
                lookup=context.lookup_index,
            )
            coverage = coverage_analyzer.analyze(
                app_map=app_map,
                requirements=requirements,
                cases=unique_cases,
            )

            with SessionLocal() as db:
                _persist_generated_plan(
                    db=db,
                    plan_id=plan_id,
                    requirements=requirements,
                    cases=unique_cases,
                    validation=validation,
                    coverage=coverage,
                    budget=budget,
                    warnings=warnings,
                    cache_key=None if degraded else cache_key,
                )
        except asyncio.CancelledError:
            _mark_cancelled(plan_id)
            raise
        except Exception as exc:
            logger.exception("Test plan generation failed", extra={"plan_id": plan_id})
            with SessionLocal() as db:
                plan = db.get(TestPlan, plan_id)
                if plan is not None:
                    plan.status = "failed"
                    plan.error_message = str(exc)
                    plan.completed_at = utc_now()
                    for purpose, usage in budget.records:
                        db.add(
                            LLMUsageMetric(
                                test_plan_id=plan_id,
                                provider=usage.provider,
                                model_name=usage.model_name,
                                purpose=purpose,
                                prompt_tokens=usage.prompt_tokens,
                                completion_tokens=usage.completion_tokens,
                                total_tokens=usage.total_tokens,
                                latency_ms=usage.latency_ms,
                                cached=False,
                            )
                        )
                    db.commit()


def _load_app_map(db: Session, discovery_run_id: str) -> ApplicationMapSchema:
    disc_repo = DiscoveryRepository(db)
    app_repo = ApplicationRepository(db)
    run = disc_repo.get_by_id(discovery_run_id)
    if run is None:
        raise NotFoundError(f"Discovery run '{discovery_run_id}' was not found.")
    app = app_repo.get_by_id(run.application_id)
    if app is None:
        raise NotFoundError(f"Application '{run.application_id}' was not found.")
    return ApplicationMapBuilder().build(repo=disc_repo, application=app, run=run)


def _mark_cancelled(plan_id: str) -> None:
    with SessionLocal() as db:
        plan = db.get(TestPlan, plan_id)
        if plan is not None:
            plan.status = "cancelled"
            plan.completed_at = utc_now()
            warnings = list(plan.warnings_json or [])
            warnings.append("Generation job was cancelled.")
            plan.warnings_json = warnings
            db.commit()


def _persist_generated_plan(
    *,
    db: Session,
    plan_id: str,
    requirements: list[RequirementReferenceSchema],
    cases: list[TestCaseSchema],
    validation: PlanValidationResultSchema,
    coverage: CoverageSummarySchema,
    budget: LLMCallBudget,
    warnings: list[str],
    cache_key: str | None,
) -> None:
    plan = db.get(TestPlan, plan_id)
    if plan is None:
        return

    for req in requirements:
        db.add(
            RequirementReference(
                test_plan_id=plan_id,
                req_key=req.req_id,
                raw_text=req.raw_text,
                category=req.category,
                target_scope=req.target_scope,
                explicit_expectations_json=req.explicit_expectations,
                inferred_assumptions_json=req.inferred_assumptions,
                missing_expectations_json=req.missing_expectations,
                ambiguities_json=req.ambiguities,
                needs_clarification=req.needs_clarification,
            )
        )

    suites_by_name: dict[str, TestSuite] = {}
    for idx, tc in enumerate(cases):
        suite = suites_by_name.get(tc.suite_name)
        if suite is None:
            suite = TestSuite(
                test_plan_id=plan_id,
                name=tc.suite_name,
                description=f"Test suite for {tc.suite_name}",
                category=tc.category,
            )
            db.add(suite)
            db.flush()
            suites_by_name[tc.suite_name] = suite

        case_row = TestCase(
            id=tc.id,
            test_plan_id=plan_id,
            suite_id=suite.id,
            signature=tc.signature,
            title=tc.title,
            description=tc.description,
            category=tc.category,
            priority=tc.priority,
            generation_source=tc.generation_source,
            requirement_ids_json=tc.requirement_ids,
            page_ids_json=tc.page_ids,
            element_references_json=[r.model_dump() for r in tc.element_references],
            preconditions_json=[p.model_dump() for p in tc.preconditions],
            expected_results_json=tc.expected_results,
            evidence_sources_json=tc.evidence_sources,
            risk_level=tc.risk_level,
            risk_reasons_json=tc.risk_reasons,
            requires_approval=tc.requires_approval,
            approval_status="pending",
            needs_clarification=tc.needs_clarification,
            clarification_notes_json=tc.clarification_notes,
            assumptions_json=[a.model_dump() for a in tc.assumptions],
            cleanup_requirements_json=tc.cleanup_requirements,
            test_data_refs_json=[d.model_dump() for d in tc.test_data_refs],
            order_index=idx,
        )
        db.add(case_row)
        db.flush()

        for step in tc.steps:
            db.add(
                TestStep(
                    test_case_id=case_row.id,
                    step_order=step.step_order,
                    action=step.action,
                    description=step.description,
                    locator_json=step.locator.model_dump(exclude_none=True) if step.locator else None,
                    target_element_id=step.target_element_id,
                    target_page_id=step.target_page_id,
                    input_value=step.input_value,
                    test_data_ref=step.test_data_ref,
                    key=step.key,
                    attribute=step.attribute,
                    url=step.url,
                    scroll_x=step.scroll_x,
                    scroll_y=step.scroll_y,
                    wait_state=step.wait_state,
                    timeout_ms=step.timeout_ms,
                    is_future_capability=step.is_future_capability,
                )
            )

        for a_idx, assertion in enumerate(tc.assertions, start=1):
            db.add(
                TestAssertion(
                    test_case_id=case_row.id,
                    assertion_order=a_idx,
                    assertion_type=assertion.assertion_type,
                    target_element_id=assertion.target_element_id,
                    locator_json=(
                        assertion.locator.model_dump(exclude_none=True)
                        if assertion.locator
                        else None
                    ),
                    expected_value_json=assertion.expected_value,
                    match_mode=assertion.match_mode,
                    supported_by_current_engine=assertion.supported_by_current_engine,
                    requires_review=assertion.requires_review,
                    evidence_source=assertion.evidence_source,
                )
            )

    db.add(
        PlanValidationResult(
            test_plan_id=plan_id,
            is_valid=validation.is_valid,
            errors_json=[e.model_dump() for e in validation.errors],
            warnings_json=[w.model_dump() for w in validation.warnings],
            checked_rules_json=validation.checked_rules,
            validated_at=validation.validated_at,
        )
    )
    db.add(
        PlanCoverageReport(
            test_plan_id=plan_id,
            coverage_json=coverage.model_dump(),
        )
    )
    for purpose, usage in budget.records:
        db.add(
            LLMUsageMetric(
                test_plan_id=plan_id,
                provider=usage.provider,
                model_name=usage.model_name,
                purpose=purpose,
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens,
                latency_ms=usage.latency_ms,
                cached=False,
            )
        )

    plan.status = "pending_review" if validation.is_valid else "validation_failed"
    plan.cache_key = cache_key if validation.is_valid else None
    plan.warnings_json = warnings
    plan.completed_at = utc_now()
    db.commit()


class PlanningService:
    """Application service handling test plan generation, review, edits, approval, and metrics."""

    def __init__(
        self,
        *,
        db: Session,
        coordinator: PlanningCoordinator,
        settings: Settings,
    ) -> None:
        self.db = db
        self.coordinator = coordinator
        self.settings = settings
        self.disc_repo = DiscoveryRepository(db)
        self.app_repo = ApplicationRepository(db)
        self.plan_repo = PlanningRepository(db)

    async def start_generation(self, payload: StartPlanningRequest) -> TestPlanSummarySchema:
        """Validate discovery run, check owner-scoped plan cache, or launch background generation."""
        run: DiscoveryRun | None = self.disc_repo.get_by_id(payload.discovery_run_id)
        if run is None:
            raise NotFoundError(f"Discovery run '{payload.discovery_run_id}' was not found.")
        if run.status in {"pending", "running"}:
            raise ValidationError(
                f"Discovery run '{run.id}' is still '{run.status}'. Wait for discovery to finish before planning."
            )
        pages = self.disc_repo.list_pages(run.id, limit=1)
        if not pages:
            raise ValidationError(
                f"Discovery run '{run.id}' has no discovered pages to generate a test plan from."
            )

        app = self.app_repo.get_by_id(run.application_id)
        if app is None:
            raise NotFoundError(f"Application '{run.application_id}' was not found.")

        app_map = ApplicationMapBuilder().build(repo=self.disc_repo, application=app, run=run)
        cache_key = PlanCacheKeyBuilder.build(
            app_map=app_map,
            request=payload,
            settings=self.settings,
        )
        plan_name = (payload.plan_name or "").strip() or f"Test Plan — {app.name}"

        if self.settings.PLANNING_CACHE_ENABLED and not payload.bypass_cache:
            cached_plan = self.plan_repo.find_cached_plan(
                cache_key=cache_key,
                application_id=app.id,
                owner_id=payload.owner_id,
            )
            if cached_plan is not None:
                return self._clone_from_cache(
                    cached_plan=cached_plan,
                    app_map=app_map,
                    plan_name=plan_name,
                    payload=payload,
                    cache_key=cache_key,
                )

        plan = TestPlan(
            application_id=app.id,
            discovery_run_id=run.id,
            owner_id=payload.owner_id,
            name=plan_name,
            status="generating",
            requirements_text=payload.requirements_text,
            cache_key=cache_key,
        )
        self.db.add(plan)
        self.db.commit()
        self.db.refresh(plan)

        self.coordinator.start_background_generation(
            plan_id=plan.id,
            request_payload=payload,
            cache_key=cache_key,
        )
        return self._to_summary(plan, case_count=0)

    def _clone_from_cache(
        self,
        *,
        cached_plan: TestPlan,
        app_map: ApplicationMapSchema,
        plan_name: str,
        payload: StartPlanningRequest,
        cache_key: str,
    ) -> TestPlanSummarySchema:
        source = self.plan_repo.get_plan_full(cached_plan.id)
        assert source is not None

        new_plan = TestPlan(
            application_id=source.application_id,
            discovery_run_id=payload.discovery_run_id,
            owner_id=payload.owner_id,
            name=plan_name,
            status="pending_review",
            requirements_text=payload.requirements_text,
            cache_key=cache_key,
            warnings_json=list(source.warnings_json or [])
            + [f"Reused validated cached plan structure from plan '{source.id}'."],
            started_at=utc_now(),
            completed_at=utc_now(),
        )
        self.db.add(new_plan)
        self.db.flush()

        reqs = [
            RequirementReferenceSchema(
                req_id=r.req_key,
                raw_text=r.raw_text,
                category=r.category,
                target_scope=r.target_scope,
                explicit_expectations=list(r.explicit_expectations_json or []),
                inferred_assumptions=list(r.inferred_assumptions_json or []),
                missing_expectations=list(r.missing_expectations_json or []),
                ambiguities=list(r.ambiguities_json or []),
                needs_clarification=r.needs_clarification,
            )
            for r in source.requirement_references
        ]
        cloned_cases = [
            self._case_model_to_schema(c).model_copy(
                update={"id": f"tc_{uuid.uuid4().hex[:12]}", "approval_status": "pending"}
            )
            for c in source.test_cases
        ]

        context = ContextBuilder(self.settings).build(
            app_map=app_map,
            requirements_text=payload.requirements_text,
            approved_user_locators=payload.approved_user_locators,
        )
        validation = TestPlanValidator(self.settings).validate(
            cases=cloned_cases,
            requirements=reqs,
            lookup=context.lookup_index,
        )
        coverage = CoverageAnalyzer().analyze(
            app_map=app_map,
            requirements=reqs,
            cases=cloned_cases,
        )

        budget = LLMCallBudget(max_calls=0)
        _persist_generated_plan(
            db=self.db,
            plan_id=new_plan.id,
            requirements=reqs,
            cases=cloned_cases,
            validation=validation,
            coverage=coverage,
            budget=budget,
            warnings=list(new_plan.warnings_json or []),
            cache_key=cache_key,
        )
        self.db.add(
            LLMUsageMetric(
                test_plan_id=new_plan.id,
                provider="cache",
                model_name=self.settings.GROQ_MODEL,
                purpose="plan_cache_hit",
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                latency_ms=0.0,
                cached=True,
            )
        )
        self.db.commit()
        self.db.refresh(new_plan)
        return self._to_summary(new_plan, case_count=len(cloned_cases))

    def list_plans(
        self,
        *,
        owner_id: str | None = None,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[TestPlanSummarySchema]:
        plans = self.plan_repo.list_plans(
            owner_id=owner_id,
            application_id=application_id,
            status=status,
            limit=limit,
            offset=offset,
        )
        return [
            self._to_summary(p, case_count=len(self.plan_repo.list_test_cases(p.id)))
            for p in plans
        ]

    def get_status(self, plan_id: str) -> TestPlanSummarySchema:
        plan = self._require_plan(plan_id)
        count = len(self.plan_repo.list_test_cases(plan.id))
        return self._to_summary(plan, case_count=count)

    def get_plan_detail(self, plan_id: str) -> TestPlanDetailSchema:
        plan = self.plan_repo.get_plan_full(plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{plan_id}' was not found.")
        return self._to_detail(plan)

    def list_test_cases(
        self,
        plan_id: str,
        *,
        category: str | None = None,
        risk_level: str | None = None,
        approval_status: str | None = None,
    ) -> list[TestCaseSchema]:
        self._require_plan(plan_id)
        cases = self.plan_repo.list_test_cases(
            plan_id,
            category=category,
            risk_level=risk_level,
            approval_status=approval_status,
        )
        return [self._case_model_to_schema(c) for c in cases]

    def get_test_case(self, plan_id: str, case_id: str) -> TestCaseSchema:
        self._require_plan(plan_id)
        case = self.plan_repo.get_test_case(plan_id, case_id)
        if case is None:
            raise NotFoundError(f"Test case '{case_id}' was not found in plan '{plan_id}'.")
        return self._case_model_to_schema(case)

    def edit_test_case(
        self,
        plan_id: str,
        case_id: str,
        payload: UpdateTestCaseRequest,
    ) -> TestPlanDetailSchema:
        """Edit or remove a test case on a mutable plan and immediately revalidate."""
        plan = self.plan_repo.get_plan_full(plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{plan_id}' was not found.")
        if plan.status == "approved":
            raise PlanApprovalError(
                "Approved test plans have immutable snapshots and cannot be edited directly."
            )

        target_case = next((c for c in plan.test_cases if c.id == case_id), None)
        if target_case is None:
            raise NotFoundError(f"Test case '{case_id}' was not found in plan '{plan_id}'.")

        if payload.remove:
            self.db.delete(target_case)
            self.db.flush()
        else:
            if payload.title is not None:
                target_case.title = payload.title
            if payload.description is not None:
                target_case.description = payload.description
            if payload.priority is not None:
                target_case.priority = payload.priority
            if payload.expected_results is not None:
                target_case.expected_results_json = payload.expected_results
            if payload.cleanup_requirements is not None:
                target_case.cleanup_requirements_json = payload.cleanup_requirements
            if payload.steps is not None:
                target_case.steps.clear()
                self.db.flush()
                for s in payload.steps:
                    target_case.steps.append(
                        TestStep(
                            step_order=s.step_order,
                            action=s.action,
                            description=s.description,
                            locator_json=s.locator.model_dump(exclude_none=True) if s.locator else None,
                            target_element_id=s.target_element_id,
                            target_page_id=s.target_page_id,
                            input_value=s.input_value,
                            test_data_ref=s.test_data_ref,
                            key=s.key,
                            attribute=s.attribute,
                            url=s.url,
                            scroll_x=s.scroll_x,
                            scroll_y=s.scroll_y,
                            wait_state=s.wait_state,
                            timeout_ms=s.timeout_ms,
                            is_future_capability=s.is_future_capability,
                        )
                    )
            if payload.assertions is not None:
                target_case.assertions.clear()
                self.db.flush()
                for idx, a in enumerate(payload.assertions, start=1):
                    target_case.assertions.append(
                        TestAssertion(
                            assertion_order=idx,
                            assertion_type=a.assertion_type,
                            target_element_id=a.target_element_id,
                            locator_json=a.locator.model_dump(exclude_none=True) if a.locator else None,
                            expected_value_json=a.expected_value,
                            match_mode=a.match_mode,
                            supported_by_current_engine=a.supported_by_current_engine,
                            requires_review=a.requires_review,
                            evidence_source=a.evidence_source,
                        )
                    )
            target_case.approval_status = "pending"
            target_case.signature = compute_test_signature(self._case_model_to_schema(target_case))

        plan.current_version_number += 1
        self.db.flush()
        self._revalidate_and_update_coverage(plan)
        self.db.commit()
        self.db.expire_all()
        return self.get_plan_detail(plan_id)

    def validate_plan(self, plan_id: str) -> PlanValidationResultSchema:
        """Run deterministic validation on the current plan state."""
        plan = self.plan_repo.get_plan_full(plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{plan_id}' was not found.")
        validation = self._revalidate_and_update_coverage(plan)
        self.db.commit()
        return validation

    def approve_test_case(
        self,
        plan_id: str,
        case_id: str,
        payload: TestCaseApprovalRequest,
    ) -> TestCaseSchema:
        """Record an individual test case approval decision."""
        plan = self.plan_repo.get_plan_full(plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{plan_id}' was not found.")
        validation = self._revalidate_and_update_coverage(plan)
        if payload.decision == "approved" and not validation.is_valid:
            raise PlanApprovalError(
                "Cannot approve test cases while plan validation contains errors."
            )

        target_case = next((c for c in plan.test_cases if c.id == case_id), None)
        if target_case is None:
            raise NotFoundError(f"Test case '{case_id}' was not found in plan '{plan_id}'.")

        target_case.approval_status = payload.decision
        self.db.add(
            ApprovalRecord(
                test_plan_id=plan_id,
                target_type="test_case",
                target_id=case_id,
                decision=payload.decision,
                reviewer=payload.reviewer,
                comment=payload.comment,
                plan_version_number=plan.current_version_number,
            )
        )
        self.db.commit()
        return self.get_test_case(plan_id, case_id)

    def approve_plan(self, plan_id: str, payload: PlanApprovalRequest) -> TestPlanDetailSchema:
        """Approve a validated test plan and create an immutable TestPlanVersion snapshot."""
        plan = self.plan_repo.get_plan_full(plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{plan_id}' was not found.")
        if plan.status in {"generating", "cancelled", "failed"}:
            raise PlanApprovalError(f"Cannot approve plan in status '{plan.status}'.")

        validation = self._revalidate_and_update_coverage(plan)
        if not validation.is_valid:
            self.db.commit()
            raise PlanApprovalError(
                "Plan failed validation and cannot be approved until all validation errors are resolved.",
                details={"errors": [e.model_dump() for e in validation.errors]},
            )

        for tc in plan.test_cases:
            if tc.approval_status == "pending":
                tc.approval_status = "approved"

        plan.status = "approved"
        plan.approved_version_number = plan.current_version_number
        snapshot_detail = self._to_detail(plan).model_dump(mode="json")

        self.db.add(
            TestPlanVersion(
                test_plan_id=plan.id,
                version_number=plan.current_version_number,
                is_immutable=True,
                snapshot_json=snapshot_detail,
                approved_by=payload.reviewer,
                approved_at=utc_now(),
            )
        )
        self.db.add(
            ApprovalRecord(
                test_plan_id=plan.id,
                target_type="plan",
                target_id=plan.id,
                decision="approved",
                reviewer=payload.reviewer,
                comment=payload.comment,
                plan_version_number=plan.current_version_number,
            )
        )
        self.db.commit()
        self.db.expire_all()
        return self.get_plan_detail(plan_id)

    def reject_plan(self, plan_id: str, payload: PlanApprovalRequest) -> TestPlanDetailSchema:
        """Reject a test plan and record the audit decision."""
        plan = self.plan_repo.get_plan_full(plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{plan_id}' was not found.")
        plan.status = "rejected"
        self.db.add(
            ApprovalRecord(
                test_plan_id=plan.id,
                target_type="plan",
                target_id=plan.id,
                decision="rejected",
                reviewer=payload.reviewer,
                comment=payload.comment,
                plan_version_number=plan.current_version_number,
            )
        )
        self.db.commit()
        self.db.expire_all()
        return self.get_plan_detail(plan_id)

    async def regenerate_scenarios(
        self,
        plan_id: str,
        payload: RegenerateScenariosRequest,
    ) -> TestPlanDetailSchema:
        """Regenerate selected scenarios within LLM budget and revalidate the plan."""
        plan = self.plan_repo.get_plan_full(plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{plan_id}' was not found.")
        if plan.status == "approved":
            raise PlanApprovalError("Cannot mutate an approved test plan directly.")

        app_map = _load_app_map(self.db, plan.discovery_run_id)
        context = ContextBuilder(self.settings).build(
            app_map=app_map,
            requirements_text=plan.requirements_text,
        )
        reqs = [
            RequirementReferenceSchema(
                req_id=r.req_key,
                raw_text=r.raw_text,
                category=r.category,
                target_scope=r.target_scope,
                explicit_expectations=list(r.explicit_expectations_json or []),
                inferred_assumptions=list(r.inferred_assumptions_json or []),
                missing_expectations=list(r.missing_expectations_json or []),
                ambiguities=list(r.ambiguities_json or []),
                needs_clarification=r.needs_clarification,
            )
            for r in plan.requirement_references
        ]

        llm_service = LLMService(self.settings, provider=self.coordinator.llm_provider)
        budget = LLMCallBudget(max_calls=self.settings.PLANNING_MAX_LLM_CALLS)
        llm_gen = LLMTestGenerator(llm_service, self.settings)

        target_count = max(1, min(len(payload.test_case_ids) or 3, self.settings.PLANNING_MAX_TEST_CASES))
        new_cases = await llm_gen.generate_cases(
            context=context,
            requirements=reqs,
            budget=budget,
            max_cases=target_count,
            additional_instructions=payload.additional_instructions,
        )

        # Remove selected test cases being replaced
        if payload.test_case_ids:
            for tc in list(plan.test_cases):
                if tc.id in set(payload.test_case_ids):
                    self.db.delete(tc)
            self.db.flush()

        risk_classifier = RiskClassifier(self.settings)
        deduplicator = TestCaseDeduplicator()
        existing_schemas = [
            self._case_model_to_schema(c)
            for c in plan.test_cases
            if c.id not in set(payload.test_case_ids)
        ]
        hardened_new = [risk_classifier.classify_and_harden(c, context.lookup_index) for c in new_cases]
        merged, _ = deduplicator.deduplicate(existing_schemas + hardened_new)
        existing_sigs = {c.signature for c in existing_schemas}

        suite = plan.suites[0] if plan.suites else TestSuite(test_plan_id=plan.id, name="Regenerated", category="functional")
        if suite not in plan.suites:
            self.db.add(suite)
            self.db.flush()

        next_order = len(existing_schemas)
        for tc in merged:
            if tc.signature in existing_sigs:
                continue
            case_row = TestCase(
                id=tc.id,
                test_plan_id=plan.id,
                suite_id=suite.id,
                signature=tc.signature,
                title=tc.title,
                description=tc.description,
                category=tc.category,
                priority=tc.priority,
                generation_source=tc.generation_source,
                requirement_ids_json=tc.requirement_ids,
                page_ids_json=tc.page_ids,
                element_references_json=[r.model_dump() for r in tc.element_references],
                preconditions_json=[p.model_dump() for p in tc.preconditions],
                expected_results_json=tc.expected_results,
                evidence_sources_json=tc.evidence_sources,
                risk_level=tc.risk_level,
                risk_reasons_json=tc.risk_reasons,
                requires_approval=tc.requires_approval,
                approval_status="pending",
                needs_clarification=tc.needs_clarification,
                clarification_notes_json=tc.clarification_notes,
                assumptions_json=[a.model_dump() for a in tc.assumptions],
                cleanup_requirements_json=tc.cleanup_requirements,
                test_data_refs_json=[d.model_dump() for d in tc.test_data_refs],
                order_index=next_order,
            )
            next_order += 1
            self.db.add(case_row)
            self.db.flush()
            for step in tc.steps:
                self.db.add(
                    TestStep(
                        test_case_id=case_row.id,
                        step_order=step.step_order,
                        action=step.action,
                        description=step.description,
                        locator_json=step.locator.model_dump(exclude_none=True) if step.locator else None,
                        target_element_id=step.target_element_id,
                        target_page_id=step.target_page_id,
                        input_value=step.input_value,
                        test_data_ref=step.test_data_ref,
                        key=step.key,
                        attribute=step.attribute,
                        url=step.url,
                        is_future_capability=step.is_future_capability,
                    )
                )
            for idx, assertion in enumerate(tc.assertions, start=1):
                self.db.add(
                    TestAssertion(
                        test_case_id=case_row.id,
                        assertion_order=idx,
                        assertion_type=assertion.assertion_type,
                        target_element_id=assertion.target_element_id,
                        locator_json=assertion.locator.model_dump(exclude_none=True) if assertion.locator else None,
                        expected_value_json=assertion.expected_value,
                        match_mode=assertion.match_mode,
                        supported_by_current_engine=assertion.supported_by_current_engine,
                        requires_review=assertion.requires_review,
                        evidence_source=assertion.evidence_source,
                    )
                )

        for purpose, usage in budget.records:
            self.db.add(
                LLMUsageMetric(
                    test_plan_id=plan.id,
                    provider=usage.provider,
                    model_name=usage.model_name,
                    purpose=purpose,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    total_tokens=usage.total_tokens,
                    latency_ms=usage.latency_ms,
                    cached=False,
                )
            )

        plan.current_version_number += 1
        self.db.flush()
        self.db.expire(plan, ["test_cases"])
        plan = self.plan_repo.get_plan_full(plan_id)
        assert plan is not None
        self._revalidate_and_update_coverage(plan)
        self.db.commit()
        self.db.expire_all()
        return self.get_plan_detail(plan_id)

    def get_coverage(self, plan_id: str) -> CoverageSummarySchema:
        self._require_plan(plan_id)
        report = self.plan_repo.get_latest_coverage(plan_id)
        if report is None:
            raise NotFoundError(f"No coverage report found for test plan '{plan_id}'.")
        return CoverageSummarySchema.model_validate(report.coverage_json)

    def get_llm_usage(self, plan_id: str) -> list[LLMUsageMetricSchema]:
        self._require_plan(plan_id)
        metrics = self.plan_repo.list_usage_metrics(plan_id)
        return [
            LLMUsageMetricSchema(
                id=m.id,
                provider=m.provider,
                model_name=m.model_name,
                purpose=m.purpose,
                prompt_tokens=m.prompt_tokens,
                completion_tokens=m.completion_tokens,
                total_tokens=m.total_tokens,
                latency_ms=m.latency_ms,
                cached=m.cached,
                created_at=m.created_at,
            )
            for m in metrics
        ]

    def cancel_generation(self, plan_id: str) -> TestPlanSummarySchema:
        plan = self._require_plan(plan_id)
        if plan.status not in {"draft", "generating"}:
            raise ValidationError(f"Cannot cancel test plan in terminal status '{plan.status}'.")

        signalled = self.coordinator.request_cancel(plan_id)
        if not signalled:
            plan.status = "cancelled"
            plan.completed_at = utc_now()
            self.db.commit()
            self.db.refresh(plan)
        return self._to_summary(plan, case_count=len(self.plan_repo.list_test_cases(plan.id)))

    def _revalidate_and_update_coverage(self, plan: TestPlan) -> PlanValidationResultSchema:
        app_map = _load_app_map(self.db, plan.discovery_run_id)
        context = ContextBuilder(self.settings).build(
            app_map=app_map,
            requirements_text=plan.requirements_text,
        )
        reqs = [
            RequirementReferenceSchema(
                req_id=r.req_key,
                raw_text=r.raw_text,
                category=r.category,
                target_scope=r.target_scope,
                explicit_expectations=list(r.explicit_expectations_json or []),
                inferred_assumptions=list(r.inferred_assumptions_json or []),
                missing_expectations=list(r.missing_expectations_json or []),
                ambiguities=list(r.ambiguities_json or []),
                needs_clarification=r.needs_clarification,
            )
            for r in plan.requirement_references
        ]
        case_schemas = [self._case_model_to_schema(c) for c in plan.test_cases]
        validation = TestPlanValidator(self.settings).validate(
            cases=case_schemas,
            requirements=reqs,
            lookup=context.lookup_index,
        )
        coverage = CoverageAnalyzer().analyze(
            app_map=app_map,
            requirements=reqs,
            cases=case_schemas,
        )
        self.db.add(
            PlanValidationResult(
                test_plan_id=plan.id,
                is_valid=validation.is_valid,
                errors_json=[e.model_dump() for e in validation.errors],
                warnings_json=[w.model_dump() for w in validation.warnings],
                checked_rules_json=validation.checked_rules,
                validated_at=validation.validated_at,
            )
        )
        self.db.add(
            PlanCoverageReport(
                test_plan_id=plan.id,
                coverage_json=coverage.model_dump(),
            )
        )
        if plan.status != "approved":
            plan.status = "pending_review" if validation.is_valid else "validation_failed"
        return validation

    def _require_plan(self, plan_id: str) -> TestPlan:
        plan = self.plan_repo.get_by_id(plan_id)
        if plan is None:
            raise NotFoundError(f"Test plan '{plan_id}' was not found.")
        return plan

    @staticmethod
    def _to_summary(plan: TestPlan, *, case_count: int) -> TestPlanSummarySchema:
        return TestPlanSummarySchema(
            id=plan.id,
            application_id=plan.application_id,
            discovery_run_id=plan.discovery_run_id,
            owner_id=plan.owner_id,
            name=plan.name,
            status=plan.status,  # type: ignore[arg-type]
            current_version_number=plan.current_version_number,
            approved_version_number=plan.approved_version_number,
            test_case_count=case_count,
            warnings=list(plan.warnings_json or []),
            error_message=plan.error_message,
            started_at=plan.started_at,
            completed_at=plan.completed_at,
            created_at=plan.created_at,
        )

    def _to_detail(self, plan: TestPlan) -> TestPlanDetailSchema:
        ordered_cases = sorted(plan.test_cases, key=lambda c: c.order_index)
        latest_val = (
            sorted(plan.validation_results, key=lambda v: v.validated_at)[-1]
            if plan.validation_results
            else None
        )
        latest_cov = (
            sorted(plan.coverage_reports, key=lambda c: c.calculated_at)[-1]
            if plan.coverage_reports
            else None
        )

        return TestPlanDetailSchema(
            **self._to_summary(plan, case_count=len(ordered_cases)).model_dump(),
            requirements_text=plan.requirements_text,
            requirements=[
                RequirementReferenceSchema(
                    req_id=r.req_key,
                    raw_text=r.raw_text,
                    category=r.category,
                    target_scope=r.target_scope,
                    explicit_expectations=list(r.explicit_expectations_json or []),
                    inferred_assumptions=list(r.inferred_assumptions_json or []),
                    missing_expectations=list(r.missing_expectations_json or []),
                    ambiguities=list(r.ambiguities_json or []),
                    needs_clarification=r.needs_clarification,
                )
                for r in plan.requirement_references
            ],
            suites=[
                TestSuiteSchema(
                    id=s.id,
                    name=s.name,
                    description=s.description,
                    category=s.category,
                    test_case_ids=[c.id for c in ordered_cases if c.suite_id == s.id],
                )
                for s in plan.suites
            ],
            test_cases=[self._case_model_to_schema(c) for c in ordered_cases],
            validation=(
                PlanValidationResultSchema(
                    is_valid=latest_val.is_valid,
                    errors=[ValidationIssueSchema(**e) for e in (latest_val.errors_json or [])],
                    warnings=[ValidationIssueSchema(**w) for w in (latest_val.warnings_json or [])],
                    checked_rules=list(latest_val.checked_rules_json or []),
                    validated_at=latest_val.validated_at,
                )
                if latest_val
                else None
            ),
            coverage=(
                CoverageSummarySchema.model_validate(latest_cov.coverage_json)
                if latest_cov
                else None
            ),
            approvals=[
                ApprovalRecordSchema(
                    id=a.id,
                    target_type=a.target_type,  # type: ignore[arg-type]
                    target_id=a.target_id,
                    decision=a.decision,  # type: ignore[arg-type]
                    reviewer=a.reviewer,
                    comment=a.comment,
                    plan_version_number=a.plan_version_number,
                    created_at=a.created_at,
                )
                for a in sorted(plan.approval_records, key=lambda x: x.created_at)
            ],
            versions=[
                TestPlanVersionSchema(
                    id=v.id,
                    version_number=v.version_number,
                    is_immutable=v.is_immutable,
                    approved_by=v.approved_by,
                    approved_at=v.approved_at,
                    snapshot=dict(v.snapshot_json or {}),
                )
                for v in sorted(plan.versions, key=lambda x: x.version_number)
            ],
        )

    @staticmethod
    def _case_model_to_schema(case: TestCase) -> TestCaseSchema:
        return TestCaseSchema(
            id=case.id,
            signature=case.signature,
            title=case.title,
            description=case.description,
            category=case.category,  # type: ignore[arg-type]
            priority=case.priority,  # type: ignore[arg-type]
            suite_name=case.suite.name if case.suite else "General",
            generation_source=case.generation_source,  # type: ignore[arg-type]
            requirement_ids=list(case.requirement_ids_json or []),
            page_ids=list(case.page_ids_json or []),
            element_references=[
                ElementReferenceSchema(**e) for e in (case.element_references_json or [])
            ],
            preconditions=[PreconditionSchema(**p) for p in (case.preconditions_json or [])],
            steps=[
                TestStepSchema(
                    step_order=s.step_order,
                    action=s.action,  # type: ignore[arg-type]
                    description=s.description,
                    locator=LocatorSpec(**s.locator_json) if s.locator_json else None,
                    target_element_id=s.target_element_id,
                    target_page_id=s.target_page_id,
                    input_value=s.input_value,
                    test_data_ref=s.test_data_ref,
                    key=s.key,
                    attribute=s.attribute,
                    url=s.url,
                    scroll_x=s.scroll_x,
                    scroll_y=s.scroll_y,
                    wait_state=s.wait_state,  # type: ignore[arg-type]
                    timeout_ms=s.timeout_ms,
                    is_future_capability=s.is_future_capability,
                )
                for s in sorted(case.steps, key=lambda x: x.step_order)
            ],
            expected_results=list(case.expected_results_json or []),
            assertions=[
                AssertionSchema(
                    id=a.id,
                    assertion_type=a.assertion_type,  # type: ignore[arg-type]
                    target_element_id=a.target_element_id,
                    locator=LocatorSpec(**a.locator_json) if a.locator_json else None,
                    expected_value=a.expected_value_json,
                    match_mode=a.match_mode,  # type: ignore[arg-type]
                    supported_by_current_engine=a.supported_by_current_engine,
                    requires_review=a.requires_review,
                    evidence_source=a.evidence_source,
                )
                for a in sorted(case.assertions, key=lambda x: x.assertion_order)
            ],
            evidence_sources=list(case.evidence_sources_json or []),
            risk_level=case.risk_level,  # type: ignore[arg-type]
            risk_reasons=list(case.risk_reasons_json or []),
            requires_approval=case.requires_approval,
            approval_status=case.approval_status,  # type: ignore[arg-type]
            needs_clarification=case.needs_clarification,
            clarification_notes=list(case.clarification_notes_json or []),
            assumptions=[AssumptionSchema(**a) for a in (case.assumptions_json or [])],
            cleanup_requirements=list(case.cleanup_requirements_json or []),
            test_data_refs=[
                TestDataReferenceSchema(**d) for d in (case.test_data_refs_json or [])
            ],
        )
