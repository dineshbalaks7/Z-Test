"""API v1 endpoints for Module 4 AI test planning, validation, coverage, metrics, and approvals."""

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import BrowserUnavailableError
from app.database.session import get_db
from app.schemas.planning import (
    CoverageSummarySchema,
    LLMUsageMetricSchema,
    PlanApprovalRequest,
    PlanValidationResultSchema,
    RegenerateScenariosRequest,
    StartPlanningRequest,
    TestCaseApprovalRequest,
    TestCaseSchema,
    TestPlanDetailSchema,
    TestPlanSummarySchema,
    UpdateTestCaseRequest,
)
from app.services.planning_service import PlanningCoordinator, PlanningService

router = APIRouter(prefix="/planning", tags=["Test Planning"])


def _get_planning_service(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PlanningService:
    coordinator: PlanningCoordinator | None = getattr(
        request.app.state, "planning_coordinator", None
    )
    if coordinator is None:
        raise BrowserUnavailableError("Planning coordinator is not initialized.")
    effective_settings = getattr(request.app.state, "settings", None) or settings
    return PlanningService(db=db, coordinator=coordinator, settings=effective_settings)


@router.post(
    "/plans",
    response_model=TestPlanSummarySchema,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start AI test plan generation",
)
async def start_plan_generation(
    payload: StartPlanningRequest,
    service: PlanningService = Depends(_get_planning_service),
) -> TestPlanSummarySchema:
    """Start non-blocking test plan generation from user requirements and a Module 3 discovery run."""
    return await service.start_generation(payload)


@router.get(
    "/plans",
    response_model=list[TestPlanSummarySchema],
    summary="List generated test plans",
)
async def list_test_plans(
    owner_id: str | None = Query(default=None),
    application_id: str | None = Query(default=None),
    plan_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    service: PlanningService = Depends(_get_planning_service),
) -> list[TestPlanSummarySchema]:
    """List test plans ordered newest first."""
    return service.list_plans(
        owner_id=owner_id,
        application_id=application_id,
        status=plan_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/plans/{plan_id}/status",
    response_model=TestPlanSummarySchema,
    summary="Get test plan generation status",
)
async def get_plan_status(
    plan_id: str,
    service: PlanningService = Depends(_get_planning_service),
) -> TestPlanSummarySchema:
    """Retrieve status and summary counters for a test plan."""
    return service.get_status(plan_id)


@router.get(
    "/plans/{plan_id}",
    response_model=TestPlanDetailSchema,
    summary="Retrieve full generated test plan",
)
async def get_test_plan(
    plan_id: str,
    service: PlanningService = Depends(_get_planning_service),
) -> TestPlanDetailSchema:
    """Retrieve complete test plan details including suites, cases, validation, coverage, and versions."""
    return service.get_plan_detail(plan_id)


@router.get(
    "/plans/{plan_id}/cases",
    response_model=list[TestCaseSchema],
    summary="List test cases in a plan",
)
async def list_test_cases(
    plan_id: str,
    category: str | None = Query(default=None),
    risk_level: str | None = Query(default=None),
    approval_status: str | None = Query(default=None),
    service: PlanningService = Depends(_get_planning_service),
) -> list[TestCaseSchema]:
    """List test cases belonging to a plan with optional filters."""
    return service.list_test_cases(
        plan_id,
        category=category,
        risk_level=risk_level,
        approval_status=approval_status,
    )


@router.get(
    "/plans/{plan_id}/cases/{case_id}",
    response_model=TestCaseSchema,
    summary="Retrieve an individual test case",
)
async def get_test_case(
    plan_id: str,
    case_id: str,
    service: PlanningService = Depends(_get_planning_service),
) -> TestCaseSchema:
    """Retrieve a single test case with its steps and assertions."""
    return service.get_test_case(plan_id, case_id)


@router.patch(
    "/plans/{plan_id}/cases/{case_id}",
    response_model=TestPlanDetailSchema,
    summary="Edit or remove a draft test case",
)
async def edit_test_case(
    plan_id: str,
    case_id: str,
    payload: UpdateTestCaseRequest,
    service: PlanningService = Depends(_get_planning_service),
) -> TestPlanDetailSchema:
    """Modify steps/expected results or remove a test case on a non-approved plan and revalidate."""
    return service.edit_test_case(plan_id, case_id, payload)


@router.post(
    "/plans/{plan_id}/validate",
    response_model=PlanValidationResultSchema,
    summary="Validate a test plan deterministically",
)
async def validate_test_plan(
    plan_id: str,
    service: PlanningService = Depends(_get_planning_service),
) -> PlanValidationResultSchema:
    """Run deterministic schema, locator, action, traceability, and security validation."""
    return service.validate_plan(plan_id)


@router.post(
    "/plans/{plan_id}/cases/{case_id}/approve",
    response_model=TestCaseSchema,
    summary="Approve or reject an individual test case",
)
async def approve_test_case(
    plan_id: str,
    case_id: str,
    payload: TestCaseApprovalRequest,
    service: PlanningService = Depends(_get_planning_service),
) -> TestCaseSchema:
    """Record approval decision for a single test case."""
    return service.approve_test_case(plan_id, case_id, payload)


@router.post(
    "/plans/{plan_id}/approve",
    response_model=TestPlanDetailSchema,
    summary="Approve a complete validated test plan",
)
async def approve_test_plan(
    plan_id: str,
    payload: PlanApprovalRequest,
    service: PlanningService = Depends(_get_planning_service),
) -> TestPlanDetailSchema:
    """Approve a validated test plan and create an immutable snapshot version."""
    return service.approve_plan(plan_id, payload)


@router.post(
    "/plans/{plan_id}/reject",
    response_model=TestPlanDetailSchema,
    summary="Reject a test plan",
)
async def reject_test_plan(
    plan_id: str,
    payload: PlanApprovalRequest,
    service: PlanningService = Depends(_get_planning_service),
) -> TestPlanDetailSchema:
    """Reject a test plan and record the audit decision."""
    return service.reject_plan(plan_id, payload)


@router.post(
    "/plans/{plan_id}/regenerate",
    response_model=TestPlanDetailSchema,
    summary="Regenerate selected scenarios within a test plan",
)
async def regenerate_scenarios(
    plan_id: str,
    payload: RegenerateScenariosRequest,
    service: PlanningService = Depends(_get_planning_service),
) -> TestPlanDetailSchema:
    """Regenerate specified scenarios using bounded LLM calls and revalidate."""
    return await service.regenerate_scenarios(plan_id, payload)


@router.get(
    "/plans/{plan_id}/coverage",
    response_model=CoverageSummarySchema,
    summary="Retrieve planned coverage summary",
)
async def get_plan_coverage(
    plan_id: str,
    service: PlanningService = Depends(_get_planning_service),
) -> CoverageSummarySchema:
    """Retrieve planned coverage across requirements, pages, forms, constraints, and workflows."""
    return service.get_coverage(plan_id)


@router.get(
    "/plans/{plan_id}/llm-usage",
    response_model=list[LLMUsageMetricSchema],
    summary="Retrieve LLM token and latency metrics",
)
async def get_plan_llm_usage(
    plan_id: str,
    service: PlanningService = Depends(_get_planning_service),
) -> list[LLMUsageMetricSchema]:
    """Retrieve token usage and cache hit telemetry for a test plan."""
    return service.get_llm_usage(plan_id)


@router.post(
    "/plans/{plan_id}/cancel",
    response_model=TestPlanSummarySchema,
    summary="Cancel an active test plan generation job",
)
async def cancel_plan_generation(
    plan_id: str,
    service: PlanningService = Depends(_get_planning_service),
) -> TestPlanSummarySchema:
    """Signal a running test plan generation job to stop cleanly."""
    return service.cancel_generation(plan_id)
