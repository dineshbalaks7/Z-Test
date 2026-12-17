"""API v1 endpoints for Module 8 self-healing attempts, candidates, memory, approvals, metrics, and draft plan revisions."""

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ExecutionAccessDeniedError
from app.database.session import get_db
from app.schemas.healing import (
    DraftPlanRevisionFromHealingRequest,
    DraftPlanRevisionResponse,
    HealingApprovalRequest,
    HealingAttemptSchema,
    HealingMappingInvalidationRequest,
    HealingMetricsSchema,
    VerifiedHealingMappingSchema,
)
from app.services.healing_service import HealingService

router = APIRouter(prefix="/healing", tags=["Self-Healing"])


def _resolve_owner_id(
    owner_id_query: str | None = Query(default=None, alias="owner_id"),
    x_execution_owner: str | None = Header(default=None, alias="X-Execution-Owner"),
    x_healing_owner: str | None = Header(default=None, alias="X-Healing-Owner"),
) -> str:
    """Resolve owner ID consistently across execution/healing headers and query params."""
    hdr = x_healing_owner or x_execution_owner
    if hdr and owner_id_query and hdr != owner_id_query:
        raise ExecutionAccessDeniedError("owner-header-mismatch")
    return hdr or owner_id_query or "default"


def _get_healing_service(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HealingService:
    effective_settings = getattr(request.app.state, "settings", None) or settings
    return HealingService(db=db, settings=effective_settings)


@router.get(
    "/attempts",
    response_model=list[HealingAttemptSchema],
    summary="List self-healing attempts",
)
async def list_healing_attempts(
    execution_id: str | None = Query(default=None),
    application_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    service: HealingService = Depends(_get_healing_service),
) -> list[HealingAttemptSchema]:
    return service.list_attempts(
        owner_id=owner_id,
        execution_id=execution_id,
        application_id=application_id,
        status=status_filter,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/proposals",
    response_model=list[HealingAttemptSchema],
    summary="Review proposed locator replacements awaiting approval or verified",
)
async def list_healing_proposals(
    execution_id: str | None = Query(default=None),
    application_id: str | None = Query(default=None),
    awaiting_only: bool = Query(default=False),
    owner_id: str = Depends(_resolve_owner_id),
    service: HealingService = Depends(_get_healing_service),
) -> list[HealingAttemptSchema]:
    rows = service.list_attempts(
        owner_id=owner_id,
        execution_id=execution_id,
        application_id=application_id,
        status="awaiting_approval" if awaiting_only else None,
        limit=100,
    )
    return [r for r in rows if r.proposed_locator is not None]


@router.get(
    "/attempts/{attempt_id}",
    response_model=HealingAttemptSchema,
    summary="Retrieve healing attempt details",
)
async def get_healing_attempt(
    attempt_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: HealingService = Depends(_get_healing_service),
) -> HealingAttemptSchema:
    return service.get_attempt(attempt_id, owner_id=owner_id)


@router.get(
    "/attempts/{attempt_id}/candidates",
    response_model=list[dict],
    summary="Retrieve candidate evaluation and similarity score breakdowns",
)
async def get_healing_candidates(
    attempt_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: HealingService = Depends(_get_healing_service),
) -> list[dict]:
    return service.get_candidate_breakdowns(attempt_id, owner_id=owner_id)


@router.post(
    "/attempts/{attempt_id}/decision",
    response_model=HealingAttemptSchema,
    summary="Approve or reject a pending self-healing action",
)
async def decide_healing_attempt(
    attempt_id: str,
    payload: HealingApprovalRequest,
    owner_id: str = Depends(_resolve_owner_id),
    service: HealingService = Depends(_get_healing_service),
) -> HealingAttemptSchema:
    return service.decide_healing_approval(attempt_id, payload, owner_id=owner_id)


@router.get(
    "/mappings",
    response_model=list[VerifiedHealingMappingSchema],
    summary="List verified healing memory mappings",
)
async def list_healing_mappings(
    application_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    service: HealingService = Depends(_get_healing_service),
) -> list[VerifiedHealingMappingSchema]:
    return service.list_mappings(
        owner_id=owner_id,
        application_id=application_id,
        status=status_filter,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/mappings/{mapping_id}/invalidate",
    response_model=VerifiedHealingMappingSchema,
    summary="Invalidate a stale or unreliable healing mapping",
)
async def invalidate_healing_mapping(
    mapping_id: str,
    payload: HealingMappingInvalidationRequest,
    owner_id: str = Depends(_resolve_owner_id),
    service: HealingService = Depends(_get_healing_service),
) -> VerifiedHealingMappingSchema:
    return service.invalidate_mapping(mapping_id, payload, owner_id=owner_id)


@router.get(
    "/metrics",
    response_model=HealingMetricsSchema,
    summary="Retrieve self-healing success, coverage, and safety metrics",
)
async def get_healing_metrics(
    execution_id: str | None = Query(default=None),
    application_id: str | None = Query(default=None),
    owner_id: str = Depends(_resolve_owner_id),
    service: HealingService = Depends(_get_healing_service),
) -> HealingMetricsSchema:
    return service.get_metrics(
        owner_id=owner_id,
        execution_id=execution_id,
        application_id=application_id,
    )


@router.post(
    "/plan-revisions",
    response_model=DraftPlanRevisionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an unapproved draft test plan revision from a verified healing suggestion",
)
async def create_draft_plan_revision(
    payload: DraftPlanRevisionFromHealingRequest,
    x_execution_owner: str | None = Header(default=None, alias="X-Execution-Owner"),
    x_healing_owner: str | None = Header(default=None, alias="X-Healing-Owner"),
    service: HealingService = Depends(_get_healing_service),
) -> DraftPlanRevisionResponse:
    hdr = x_healing_owner or x_execution_owner
    if hdr and hdr != payload.owner_id:
        raise ExecutionAccessDeniedError("owner-header-mismatch")
    return service.create_draft_plan_revision(payload, owner_id=payload.owner_id)
