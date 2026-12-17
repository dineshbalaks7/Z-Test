"""API v1 endpoints for Module 9 Intelligent Evidence Collection, Bundles, Retention, and RCA Context."""

from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ExecutionAccessDeniedError, NotFoundError
from app.database.session import get_db
from app.evidence.service import EvidenceService
from app.models.execution import TestExecution
from app.repositories.evidence_repository import EvidenceRepository
from app.schemas.evidence import (
    CollectedConsoleEventSchema,
    CollectedNetworkEventSchema,
    CreateEvidenceBundleRequest,
    EvidenceArtifactSchema,
    EvidenceBundleSchema,
    EvidenceCollectionErrorSchema,
    EvidenceCorrelationLinkSchema,
    EvidenceMetricsSchema,
    EvidenceRecordSchema,
    EvidenceRetentionRecordSchema,
    EvidenceSessionSchema,
    ExecutionTimelineEventSchema,
    RunRetentionRequest,
)

router = APIRouter(prefix="/evidence", tags=["Evidence Collection"])


def _resolve_owner_id(
    owner_id_query: str | None = Query(default=None, alias="owner_id"),
    x_execution_owner: str | None = Header(default=None, alias="X-Execution-Owner"),
    x_evidence_owner: str | None = Header(default=None, alias="X-Evidence-Owner"),
) -> str:
    """Resolve owner ID consistently across execution/evidence headers and query params."""
    hdr = x_evidence_owner or x_execution_owner
    if hdr and owner_id_query and hdr != owner_id_query:
        raise ExecutionAccessDeniedError("owner-header-mismatch")
    return hdr or owner_id_query or "default"


def _get_evidence_service(request: Request, settings: Settings = Depends(get_settings)) -> EvidenceService:
    coord = getattr(request.app.state, "execution_coordinator", None)
    if coord is not None and getattr(coord, "evidence_service", None) is not None:
        return coord.evidence_service
    effective_settings = getattr(request.app.state, "settings", None) or settings
    return EvidenceService(effective_settings)


def _require_owned_execution(db: Session, execution_id: str, owner_id: str) -> TestExecution:
    ex = db.get(TestExecution, execution_id)
    if ex is None:
        raise NotFoundError(f"Execution '{execution_id}' was not found.")
    if ex.owner_id != owner_id:
        raise ExecutionAccessDeniedError(execution_id)
    return ex


@router.get(
    "/sessions",
    response_model=list[EvidenceSessionSchema],
    summary="List evidence collection sessions",
)
async def list_evidence_sessions(
    execution_id: str | None = Query(default=None),
    application_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[EvidenceSessionSchema]:
    rows = EvidenceRepository(db).list_sessions(
        owner_id=owner_id,
        execution_id=execution_id,
        application_id=application_id,
        status=status_filter,
        limit=limit,
        offset=offset,
    )
    return [EvidenceSessionSchema.model_validate(r) for r in rows]


@router.get(
    "/executions/{execution_id}/session",
    response_model=EvidenceSessionSchema,
    summary="Get evidence collection session for an execution",
)
async def get_execution_evidence_session(
    execution_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> EvidenceSessionSchema:
    _require_owned_execution(db, execution_id, owner_id)
    row = EvidenceRepository(db).get_session_by_execution(execution_id)
    if row is None:
        raise NotFoundError(f"Evidence session for execution '{execution_id}' was not found.")
    return EvidenceSessionSchema.model_validate(row)


@router.get(
    "/executions/{execution_id}/artifacts",
    response_model=list[EvidenceArtifactSchema],
    summary="List collected artifacts for an execution",
)
async def list_execution_artifacts(
    execution_id: str,
    artifact_type: str | None = Query(default=None),
    test_case_id: str | None = Query(default=None),
    trigger_reason: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[EvidenceArtifactSchema]:
    _require_owned_execution(db, execution_id, owner_id)
    rows = EvidenceRepository(db).list_artifacts(
        execution_id=execution_id,
        artifact_type=artifact_type,
        test_case_id=test_case_id,
        trigger_reason=trigger_reason,
        limit=limit,
        offset=offset,
    )
    return [EvidenceArtifactSchema.model_validate(r) for r in rows]


@router.get(
    "/artifacts/{artifact_id}",
    response_model=EvidenceArtifactSchema,
    summary="Get evidence artifact metadata",
)
async def get_artifact_metadata(
    artifact_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> EvidenceArtifactSchema:
    row = EvidenceRepository(db).get_artifact(artifact_id)
    if row is None:
        raise NotFoundError(f"Artifact '{artifact_id}' was not found.")
    if row.owner_id != owner_id:
        raise ExecutionAccessDeniedError(row.execution_id)
    return EvidenceArtifactSchema.model_validate(row)


@router.get(
    "/artifacts/{artifact_id}/download",
    summary="Authorized evidence artifact download (never exposes host paths)",
)
async def download_artifact(
    artifact_id: str,
    allow_restricted: bool = Query(default=False),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: EvidenceService = Depends(_get_evidence_service),
) -> FileResponse:
    row = EvidenceRepository(db).get_artifact(artifact_id)
    if row is None or row.retention_status == "deleted":
        raise NotFoundError(f"Artifact '{artifact_id}' was not found.")
    if row.owner_id != owner_id:
        raise ExecutionAccessDeniedError(row.execution_id)
    if row.sensitivity_level == "restricted" and not allow_restricted:
        raise ExecutionAccessDeniedError(artifact_id)

    disk_path = service.storage.resolve_safe_path(row.relative_path)
    if not disk_path.is_file():
        raise NotFoundError(f"Artifact file '{row.filename}' is no longer present on disk.")

    return FileResponse(
        path=disk_path,
        media_type=row.mime_type,
        filename=row.filename,
    )


@router.get(
    "/executions/{execution_id}/network",
    response_model=list[CollectedNetworkEventSchema],
    summary="List sanitised network telemetry for an execution",
)
async def list_execution_network_events(
    execution_id: str,
    test_case_id: str | None = Query(default=None),
    status_category: str | None = Query(default=None),
    endpoint_contains: str | None = Query(default=None),
    exclude_polling: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[CollectedNetworkEventSchema]:
    _require_owned_execution(db, execution_id, owner_id)
    rows = EvidenceRepository(db).list_network_events(
        execution_id=execution_id,
        test_case_id=test_case_id,
        status_category=status_category,
        endpoint_contains=endpoint_contains,
        exclude_polling=exclude_polling,
        limit=limit,
        offset=offset,
    )
    return [CollectedNetworkEventSchema.model_validate(r) for r in rows]


@router.get(
    "/executions/{execution_id}/console",
    response_model=list[CollectedConsoleEventSchema],
    summary="List deduplicated console and pageerror events for an execution",
)
async def list_execution_console_events(
    execution_id: str,
    test_case_id: str | None = Query(default=None),
    event_type: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[CollectedConsoleEventSchema]:
    _require_owned_execution(db, execution_id, owner_id)
    rows = EvidenceRepository(db).list_console_events(
        execution_id=execution_id,
        test_case_id=test_case_id,
        event_type=event_type,
        limit=limit,
        offset=offset,
    )
    return [CollectedConsoleEventSchema.model_validate(r) for r in rows]


@router.get(
    "/executions/{execution_id}/records",
    response_model=list[EvidenceRecordSchema],
    summary="List DOM snapshots, filter decisions, and assertion evidence records",
)
async def list_execution_evidence_records(
    execution_id: str,
    record_type: str | None = Query(default=None),
    test_case_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[EvidenceRecordSchema]:
    _require_owned_execution(db, execution_id, owner_id)
    rows = EvidenceRepository(db).list_records(
        execution_id=execution_id,
        record_type=record_type,
        test_case_id=test_case_id,
        limit=limit,
        offset=offset,
    )
    return [EvidenceRecordSchema.model_validate(r) for r in rows]


@router.get(
    "/executions/{execution_id}/timeline",
    response_model=list[ExecutionTimelineEventSchema],
    summary="Retrieve chronological UTC execution timeline",
)
async def get_execution_timeline(
    execution_id: str,
    event_type: str | None = Query(default=None),
    test_case_id: str | None = Query(default=None),
    step_order: int | None = Query(default=None),
    severity: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[ExecutionTimelineEventSchema]:
    _require_owned_execution(db, execution_id, owner_id)
    rows = EvidenceRepository(db).list_timeline(
        execution_id=execution_id,
        event_type=event_type,
        test_case_id=test_case_id,
        step_order=step_order,
        severity=severity,
        limit=limit,
        offset=offset,
    )
    return [ExecutionTimelineEventSchema.model_validate(r) for r in rows]


@router.get(
    "/executions/{execution_id}/correlations",
    response_model=list[EvidenceCorrelationLinkSchema],
    summary="List deterministic vs inferred temporal correlation links",
)
async def list_execution_correlations(
    execution_id: str,
    correlation_type: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[EvidenceCorrelationLinkSchema]:
    _require_owned_execution(db, execution_id, owner_id)
    rows = EvidenceRepository(db).list_correlations(
        execution_id=execution_id,
        correlation_type=correlation_type,
        limit=limit,
        offset=offset,
    )
    return [EvidenceCorrelationLinkSchema.model_validate(r) for r in rows]


@router.get(
    "/executions/{execution_id}/errors",
    response_model=list[EvidenceCollectionErrorSchema],
    summary="List non-fatal evidence collection errors for an execution",
)
async def list_execution_evidence_errors(
    execution_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[EvidenceCollectionErrorSchema]:
    _require_owned_execution(db, execution_id, owner_id)
    rows = EvidenceRepository(db).list_errors(
        execution_id=execution_id,
        limit=limit,
        offset=offset,
    )
    return [EvidenceCollectionErrorSchema.model_validate(r) for r in rows]


@router.post(
    "/executions/{execution_id}/bundles",
    response_model=EvidenceBundleSchema,
    status_code=status.HTTP_201_CREATED,
    summary="Build evidence bundle and optional secure export ZIP",
)
async def create_execution_bundle(
    execution_id: str,
    payload: CreateEvidenceBundleRequest,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: EvidenceService = Depends(_get_evidence_service),
) -> EvidenceBundleSchema:
    _require_owned_execution(db, execution_id, owner_id)
    try:
        bundle = service.build_and_store_bundle(
            db,
            execution_id=execution_id,
            owner_id=owner_id,
            test_case_id=payload.test_case_id,
            include_restricted=payload.include_restricted,
            export_zip=payload.export_zip,
        )
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc
    db.commit()
    db.refresh(bundle)
    return EvidenceBundleSchema.model_validate(bundle)


@router.get(
    "/executions/{execution_id}/bundles",
    response_model=list[EvidenceBundleSchema],
    summary="List evidence bundles for an execution",
)
async def list_execution_bundles(
    execution_id: str,
    test_case_id: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[EvidenceBundleSchema]:
    _require_owned_execution(db, execution_id, owner_id)
    rows = EvidenceRepository(db).list_bundles(
        execution_id=execution_id,
        test_case_id=test_case_id,
        limit=limit,
        offset=offset,
    )
    return [EvidenceBundleSchema.model_validate(r) for r in rows]


@router.get(
    "/executions/{execution_id}/rca-context",
    summary="Prepare compact redacted RCA context package for Module 10",
)
async def get_execution_rca_context(
    execution_id: str,
    test_case_id: str | None = Query(default=None),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: EvidenceService = Depends(_get_evidence_service),
) -> dict:
    _require_owned_execution(db, execution_id, owner_id)
    try:
        bundle = service.build_and_store_bundle(
            db,
            execution_id=execution_id,
            owner_id=owner_id,
            test_case_id=test_case_id,
            include_restricted=False,
            export_zip=False,
        )
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc
    db.commit()
    return dict(bundle.rca_context_json or {})


@router.post(
    "/retention/run",
    response_model=list[EvidenceRetentionRecordSchema],
    summary="Run retention policy cleanup while protecting active executions",
)
async def run_evidence_retention(
    payload: RunRetentionRequest,
    request: Request,
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: EvidenceService = Depends(_get_evidence_service),
) -> list[EvidenceRetentionRecordSchema]:
    if payload.execution_id:
        _require_owned_execution(db, payload.execution_id, owner_id)
    coord = getattr(request.app.state, "execution_coordinator", None)
    coord_active = coord.active_execution_ids() if coord is not None and hasattr(coord, "active_execution_ids") else set()
    recs = service.run_retention(
        db,
        owner_id=owner_id,
        execution_id=payload.execution_id,
        extra_active_ids=coord_active,
        dry_run=payload.dry_run,
        purge_passed_videos=payload.force_purge_passed_videos,
        purge_expired=payload.force_purge_expired,
    )
    db.commit()
    for r in recs:
        db.refresh(r)
    return [EvidenceRetentionRecordSchema.model_validate(r) for r in recs]


@router.get(
    "/retention/records",
    response_model=list[EvidenceRetentionRecordSchema],
    summary="List retention audit records",
)
async def list_retention_records(
    execution_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
) -> list[EvidenceRetentionRecordSchema]:
    rows = EvidenceRepository(db).list_retention_records(
        owner_id=owner_id,
        execution_id=execution_id,
        limit=limit,
    )
    return [EvidenceRetentionRecordSchema.model_validate(r) for r in rows]


@router.get(
    "/metrics",
    response_model=EvidenceMetricsSchema,
    summary="Compute zero-denominator-safe evidence collection metrics",
)
async def get_evidence_metrics(
    execution_id: str | None = Query(default=None),
    owner_id: str = Depends(_resolve_owner_id),
    db: Session = Depends(get_db),
    service: EvidenceService = Depends(_get_evidence_service),
) -> EvidenceMetricsSchema:
    if execution_id:
        _require_owned_execution(db, execution_id, owner_id)
    return service.compute_metrics(db, owner_id=owner_id, execution_id=execution_id)
