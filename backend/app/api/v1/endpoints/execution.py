"""API v1 endpoints for Module 5 LangGraph test execution orchestration."""

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import BrowserUnavailableError, ExecutionAccessDeniedError
from app.database.session import get_db
from app.execution.schemas import ExecutionMetricsSchema
from app.schemas.execution import (
    ApprovalDecisionRequest,
    ExecutionApprovalRequestSchema,
    ExecutionEventSchema,
    ExecutionProgressSchema,
    FailureClassificationDetailSchema,
    ResumeExecutionRequest,
    StartExecutionRequest,
    TestAssertionExecutionSchema,
    TestCaseExecutionSchema,
    TestExecutionSummarySchema,
    TestStepExecutionSchema,
)
from app.services.execution_service import ExecutionCoordinator, ExecutionService

router = APIRouter(prefix="/executions", tags=["Test Executions"])


def _resolve_owner_id(
    owner_id_query: str | None = Query(default=None, alias="owner_id"),
    x_execution_owner: str | None = Header(default=None, alias="X-Execution-Owner"),
) -> str:
    """Resolve caller ownership identifier from X-Execution-Owner header or query parameter."""
    if x_execution_owner and owner_id_query and x_execution_owner != owner_id_query:
        raise ExecutionAccessDeniedError("owner-header-mismatch")
    return x_execution_owner or owner_id_query or "default"


def _get_execution_service(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ExecutionService:
    coordinator: ExecutionCoordinator | None = getattr(
        request.app.state, "execution_coordinator", None
    )
    if coordinator is None:
        raise BrowserUnavailableError("Execution coordinator is not initialized.")
    effective_settings = getattr(request.app.state, "settings", None) or settings
    return ExecutionService(db=db, coordinator=coordinator, settings=effective_settings)


@router.post(
    "",
    response_model=TestExecutionSummarySchema,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start approved test plan execution",
)
async def start_execution(
    payload: StartExecutionRequest,
    x_execution_owner: str | None = Header(default=None, alias="X-Execution-Owner"),
    service: ExecutionService = Depends(_get_execution_service),
) -> TestExecutionSummarySchema:
    """Start non-blocking LangGraph execution of an immutable approved test plan version."""
    if x_execution_owner and x_execution_owner != payload.owner_id:
        raise ExecutionAccessDeniedError(payload.test_plan_id)
    return await service.start_execution(payload)


@router.get(
    "",
    response_model=list[TestExecutionSummarySchema],
    summary="List execution history",
)
async def list_executions(
    test_plan_id: str | None = Query(default=None),
    execution_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> list[TestExecutionSummarySchema]:
    """List persisted test executions owned by the caller."""
    return service.list_executions(
        owner_id=owner_id,
        test_plan_id=test_plan_id,
        status=execution_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{execution_id}",
    response_model=TestExecutionSummarySchema,
    summary="Retrieve execution status and summary",
)
async def get_execution(
    execution_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> TestExecutionSummarySchema:
    """Retrieve status, counters, and statistics for a specific execution."""
    return service.get_execution(execution_id, owner_id=owner_id)


@router.get(
    "/{execution_id}/progress",
    response_model=ExecutionProgressSchema,
    summary="Retrieve live execution progress",
)
async def get_execution_progress(
    execution_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> ExecutionProgressSchema:
    """Retrieve progress counters and LangGraph checkpoint cursor for an execution."""
    return await service.get_progress(execution_id, owner_id=owner_id)


@router.get(
    "/{execution_id}/cases",
    response_model=list[TestCaseExecutionSchema],
    summary="List test case execution results",
)
async def list_execution_cases(
    execution_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> list[TestCaseExecutionSchema]:
    """Retrieve test case execution outcomes and assertion results."""
    return service.list_case_results(execution_id, owner_id=owner_id)


@router.get(
    "/{execution_id}/steps",
    response_model=list[TestStepExecutionSchema],
    summary="List step execution results",
)
async def list_execution_steps(
    execution_id: str,
    test_case_execution_id: str | None = Query(default=None),
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> list[TestStepExecutionSchema]:
    """Retrieve individual browser step execution records."""
    return service.list_step_results(
        execution_id,
        owner_id=owner_id,
        test_case_execution_id=test_case_execution_id,
    )


@router.get(
    "/{execution_id}/events",
    response_model=list[ExecutionEventSchema],
    summary="List execution progress events",
)
async def list_execution_events(
    execution_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> list[ExecutionEventSchema]:
    """Retrieve sanitised structured execution progress events."""
    return service.list_events(execution_id, owner_id=owner_id)


@router.get(
    "/{execution_id}/assertions",
    response_model=list[TestAssertionExecutionSchema],
    summary="List detailed assertion results",
)
async def list_execution_assertions(
    execution_id: str,
    test_case_id: str | None = Query(default=None),
    assertion_status: str | None = Query(default=None, alias="status"),
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> list[TestAssertionExecutionSchema]:
    """Retrieve normalised expected-vs-actual assertion results for an execution."""
    return service.list_assertions(
        execution_id,
        owner_id=owner_id,
        test_case_id=test_case_id,
        status=assertion_status,
    )


@router.get(
    "/{execution_id}/metrics",
    response_model=ExecutionMetricsSchema,
    summary="Retrieve execution metrics and formulas",
)
async def get_execution_metrics(
    execution_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> ExecutionMetricsSchema:
    """Compute and return Module 6 execution coverage, pass rate, and timing metrics."""
    return service.get_metrics(execution_id, owner_id=owner_id)


@router.get(
    "/{execution_id}/failures",
    response_model=list[FailureClassificationDetailSchema],
    summary="List structured failure classifications",
)
async def list_execution_failures(
    execution_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> list[FailureClassificationDetailSchema]:
    """Retrieve classified automation errors and application failures for an execution."""
    return service.list_failures(execution_id, owner_id=owner_id)


@router.post(
    "/{execution_id}/cancel",
    response_model=TestExecutionSummarySchema,
    summary="Cancel an active or paused execution",
)
async def cancel_execution(
    execution_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> TestExecutionSummarySchema:
    """Signal cancellation for a running, pending, awaiting_approval, or paused execution."""
    return await service.cancel_execution(execution_id, owner_id=owner_id)


@router.get(
    "/{execution_id}/approvals",
    response_model=list[ExecutionApprovalRequestSchema],
    summary="List execution approval requests",
)
async def list_execution_approvals(
    execution_id: str,
    approval_status: str | None = Query(default=None, alias="status"),
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> list[ExecutionApprovalRequestSchema]:
    """List pending or decided HITL approval requests for an execution."""
    return service.list_approvals(execution_id, owner_id=owner_id, status=approval_status)


@router.post(
    "/{execution_id}/approvals/{approval_id}/decide",
    response_model=ExecutionApprovalRequestSchema,
    summary="Approve or reject a paused action approval request",
)
async def decide_execution_approval(
    execution_id: str,
    approval_id: str,
    payload: ApprovalDecisionRequest,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> ExecutionApprovalRequestSchema:
    """Record human approval or rejection bound to the exact execution and plan version."""
    return service.decide_approval(
        execution_id,
        approval_id,
        payload,
        owner_id=owner_id,
    )


@router.post(
    "/{execution_id}/resume",
    response_model=TestExecutionSummarySchema,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Resume an awaiting_approval, paused, or interrupted execution",
)
async def resume_execution(
    execution_id: str,
    payload: ResumeExecutionRequest | None = None,
    owner_id: str = Depends(_resolve_owner_id),
    service: ExecutionService = Depends(_get_execution_service),
) -> TestExecutionSummarySchema:
    """Resume execution from its persistent SQLite LangGraph checkpoint."""
    effective_payload = payload or ResumeExecutionRequest()
    return await service.resume_execution(
        execution_id,
        effective_payload,
        owner_id=owner_id,
    )
