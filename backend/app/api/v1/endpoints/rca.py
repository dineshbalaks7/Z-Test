"""API v1 endpoints for Module 10 AI-Powered Root Cause Analysis."""

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ExecutionAccessDeniedError
from app.database.session import get_db
from app.rca import RCAService, to_analysis_schema, to_hypothesis_schema
from app.rca.defect_draft_and_cache import RCAMetricsCalculator
from app.repositories.rca_repository import RCARepository
from app.schemas.rca import (
    DefectDraftSchema,
    DuplicateCandidateSchema,
    RCAMetricsSchema,
    RCAReviewHistorySchema,
    ReanalyzeRCARequest,
    RequestRCAAnalysisRequest,
    ReviewAnalysisRequest,
    ReviewSeverityRequest,
    RootCauseAnalysisSchema,
    RootCauseHypothesisSchema,
    SeverityRecommendationSchema,
)

router = APIRouter(prefix="/rca", tags=["Root Cause Analysis"])


def _resolve_owner_id(
    owner_id_query: str | None = Query(default=None, alias="owner_id"),
    x_execution_owner: str | None = Header(default=None, alias="X-Execution-Owner"),
    x_rca_owner: str | None = Header(default=None, alias="X-RCA-Owner"),
) -> str:
    """Resolve owner ID consistently across execution/RCA headers and query params."""
    hdr = x_rca_owner or x_execution_owner
    if hdr and owner_id_query and hdr != owner_id_query:
        raise ExecutionAccessDeniedError("owner-header-mismatch")
    return hdr or owner_id_query or "default"


def _get_rca_service(request: Request, settings: Settings = Depends(get_settings)) -> RCAService:
    explicit = getattr(request.app.state, "rca_service", None)
    if explicit is not None:
        return explicit
    coord = getattr(request.app.state, "execution_coordinator", None)
    if coord is not None and getattr(coord, "rca_service", None) is not None:
        return coord.rca_service
    effective_settings = getattr(request.app.state, "settings", None) or settings
    return RCAService(effective_settings)


@router.post(
    "/executions/{execution_id}/analyze",
    response_model=list[RootCauseAnalysisSchema],
    summary="Trigger bounded RCA analysis for failed test cases of an execution",
)
async def analyze_execution_failures(
    execution_id: str,
    payload: RequestRCAAnalysisRequest | None = None,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: RCAService = Depends(_get_rca_service),
) -> list[RootCauseAnalysisSchema]:
    req = payload or RequestRCAAnalysisRequest()
    rows = await service.analyze_execution_failures(
        db,
        execution_id=execution_id,
        owner_id=owner_id,
        test_case_id=req.test_case_id,
        application_version=req.application_version,
        allow_llm=req.allow_llm,
        force_reanalyze=req.force_reanalyze,
        trigger_source="api",
    )
    return [to_analysis_schema(r) for r in rows]


@router.get(
    "/executions/{execution_id}/analyses",
    response_model=list[RootCauseAnalysisSchema],
    summary="List RCA analyses for a test execution",
)
async def list_execution_analyses(
    execution_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[RootCauseAnalysisSchema]:
    rows = RCARepository(db).list_analyses(
        owner_id=owner_id,
        execution_id=execution_id,
        limit=limit,
        offset=offset,
    )
    return [to_analysis_schema(r) for r in rows]


@router.get(
    "/analyses",
    response_model=list[RootCauseAnalysisSchema],
    summary="List RCA analyses scoped to the authenticated owner",
)
async def list_analyses(
    execution_id: str | None = Query(default=None),
    application_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    evidence_strength: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[RootCauseAnalysisSchema]:
    rows = RCARepository(db).list_analyses(
        owner_id=owner_id,
        execution_id=execution_id,
        application_id=application_id,
        status=status_filter,
        evidence_strength=evidence_strength,
        review_status=review_status,
        limit=limit,
        offset=offset,
    )
    return [to_analysis_schema(r) for r in rows]


@router.get(
    "/analyses/{analysis_id}",
    response_model=RootCauseAnalysisSchema,
    summary="Get full root cause analysis record including hypotheses, severity, and defect draft",
)
async def get_analysis(
    analysis_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> RootCauseAnalysisSchema:
    row = RCARepository(db).get_analysis_owned(analysis_id, owner_id)
    return to_analysis_schema(row)


@router.get(
    "/analyses/{analysis_id}/hypotheses",
    response_model=list[RootCauseHypothesisSchema],
    summary="List ranked hypotheses for an RCA analysis",
)
async def list_analysis_hypotheses(
    analysis_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[RootCauseHypothesisSchema]:
    rows = RCARepository(db).list_hypotheses(analysis_id=analysis_id, owner_id=owner_id)
    return [to_hypothesis_schema(r) for r in rows]


@router.post(
    "/analyses/{analysis_id}/reanalyze",
    response_model=RootCauseAnalysisSchema,
    summary="Run bounded reanalysis creating a new immutable RCA version",
)
async def reanalyze_failure(
    analysis_id: str,
    payload: ReanalyzeRCARequest | None = None,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: RCAService = Depends(_get_rca_service),
) -> RootCauseAnalysisSchema:
    existing = RCARepository(db).get_analysis_owned(analysis_id, owner_id)
    req = payload or ReanalyzeRCARequest()
    row = await service.analyze_test_case_failure(
        db,
        execution_id=existing.execution_id,
        test_case_id=existing.test_case_id,
        owner_id=owner_id,
        trigger_source="reanalysis",
        application_version=req.application_version if req.application_version is not None else existing.application_version,
        allow_llm=req.allow_llm,
        bypass_cache=req.bypass_cache,
        execution_llm_budget_used=0,
    )
    return to_analysis_schema(row)


@router.post(
    "/analyses/{analysis_id}/review",
    response_model=RootCauseAnalysisSchema,
    summary="Submit human review decision (approved, rejected, or verified root cause)",
)
async def review_analysis(
    analysis_id: str,
    payload: ReviewAnalysisRequest,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: RCAService = Depends(_get_rca_service),
) -> RootCauseAnalysisSchema:
    return service.review_analysis(
        db,
        analysis_id=analysis_id,
        payload=payload,
        owner_id=owner_id,
    )


@router.post(
    "/analyses/{analysis_id}/severity",
    response_model=SeverityRecommendationSchema,
    summary="Override suggested defect severity and priority with audit history",
)
async def override_severity(
    analysis_id: str,
    payload: ReviewSeverityRequest,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: RCAService = Depends(_get_rca_service),
) -> SeverityRecommendationSchema:
    return service.review_severity(
        db,
        analysis_id=analysis_id,
        payload=payload,
        owner_id=owner_id,
    )


@router.get(
    "/analyses/{analysis_id}/reviews",
    response_model=list[RCAReviewHistorySchema],
    summary="List human review and severity override audit history for an analysis",
)
async def list_analysis_reviews(
    analysis_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[RCAReviewHistorySchema]:
    rows = RCARepository(db).list_review_history(analysis_id=analysis_id, owner_id=owner_id)
    return [RCAReviewHistorySchema.model_validate(r) for r in rows]


@router.get(
    "/defect-drafts",
    response_model=list[DefectDraftSchema],
    summary="List structured defect drafts (awaiting Module 11 verification)",
)
async def list_defect_drafts(
    execution_id: str | None = Query(default=None),
    application_id: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[DefectDraftSchema]:
    rows = RCARepository(db).list_defect_drafts(
        owner_id=owner_id,
        execution_id=execution_id,
        application_id=application_id,
        review_status=review_status,
        limit=limit,
        offset=offset,
    )
    return [DefectDraftSchema.model_validate(r) for r in rows]


@router.get(
    "/defect-drafts/{draft_id}",
    response_model=DefectDraftSchema,
    summary="Get a specific defect draft by ID",
)
async def get_defect_draft(
    draft_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> DefectDraftSchema:
    row = RCARepository(db).get_defect_draft_owned(draft_id, owner_id)
    return DefectDraftSchema.model_validate(row)


@router.get(
    "/defect-drafts/{draft_id}/duplicates",
    response_model=list[DuplicateCandidateSchema],
    summary="List potential duplicate candidates for a defect draft",
)
async def list_defect_draft_duplicates(
    draft_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[DuplicateCandidateSchema]:
    rows = RCARepository(db).list_duplicate_candidates(draft_id=draft_id, owner_id=owner_id)
    return [DuplicateCandidateSchema.model_validate(r) for r in rows]


@router.get(
    "/metrics",
    response_model=RCAMetricsSchema,
    summary="Compute zero-denominator-safe RCA metrics for an execution or owner",
)
async def get_rca_metrics(
    execution_id: str | None = Query(default=None),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> RCAMetricsSchema:
    if execution_id is not None:
        RCARepository(db).require_owned_execution(execution_id, owner_id)
    return RCAMetricsCalculator.compute(db, owner_id=owner_id, execution_id=execution_id)
