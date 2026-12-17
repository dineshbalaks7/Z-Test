"""API v1 endpoints for website discovery and DOM intelligence."""

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import BrowserUnavailableError
from app.database.session import get_db
from app.schemas.discovery import (
    ApplicationMapSchema,
    DiscoveredFormSchema,
    DiscoveredPageDetail,
    DiscoveredPageSummary,
    DiscoveryProgressSchema,
    DiscoveryRunSummary,
    PotentialWorkflowSchema,
    StartDiscoveryRequest,
)
from app.services.discovery_service import DiscoveryCoordinator, DiscoveryService

router = APIRouter(prefix="/discovery", tags=["Discovery"])


def _get_discovery_service(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DiscoveryService:
    coordinator: DiscoveryCoordinator | None = getattr(
        request.app.state, "discovery_coordinator", None
    )
    if coordinator is None:
        raise BrowserUnavailableError("Discovery coordinator is not initialized.")
    effective_settings = getattr(request.app.state, "settings", None) or settings
    return DiscoveryService(db=db, coordinator=coordinator, settings=effective_settings)


@router.post(
    "/runs",
    response_model=DiscoveryRunSummary,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a bounded website discovery run",
)
async def start_discovery_run(
    payload: StartDiscoveryRequest,
    service: DiscoveryService = Depends(_get_discovery_service),
) -> DiscoveryRunSummary:
    """Validate target URL and launch non-blocking background BFS discovery."""
    return await service.start_discovery(payload)


@router.get(
    "/runs",
    response_model=list[DiscoveryRunSummary],
    summary="List previous discovery runs",
)
async def list_discovery_runs(
    application_id: str | None = Query(default=None),
    run_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    service: DiscoveryService = Depends(_get_discovery_service),
) -> list[DiscoveryRunSummary]:
    """List persisted discovery runs ordered newest first."""
    return service.list_runs(
        application_id=application_id,
        status=run_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/runs/{run_id}",
    response_model=DiscoveryRunSummary,
    summary="Get discovery run status and summary",
)
async def get_discovery_run(
    run_id: str,
    service: DiscoveryService = Depends(_get_discovery_service),
) -> DiscoveryRunSummary:
    """Retrieve status, stats, warnings, and coverage limitations for a discovery run."""
    return service.get_run(run_id)


@router.get(
    "/runs/{run_id}/progress",
    response_model=DiscoveryProgressSchema,
    summary="Get live discovery progress",
)
async def get_discovery_progress(
    run_id: str,
    service: DiscoveryService = Depends(_get_discovery_service),
) -> DiscoveryProgressSchema:
    """Retrieve live progress metrics for an active or finished discovery run."""
    return service.get_progress(run_id)


@router.get(
    "/runs/{run_id}/map",
    response_model=ApplicationMapSchema,
    summary="Retrieve compact structured application map",
)
async def get_application_map(
    run_id: str,
    page_id: str | None = Query(default=None),
    form_id: str | None = Query(default=None),
    workflow_id: str | None = Query(default=None),
    category: str | None = Query(default=None),
    service: DiscoveryService = Depends(_get_discovery_service),
) -> ApplicationMapSchema:
    """Retrieve the application map, optionally filtered by page, form, workflow, or category."""
    return service.get_application_map(
        run_id,
        page_id=page_id,
        form_id=form_id,
        workflow_id=workflow_id,
        category=category,
    )


@router.get(
    "/runs/{run_id}/pages",
    response_model=list[DiscoveredPageSummary],
    summary="List discovered pages",
)
async def list_discovered_pages(
    run_id: str,
    category: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    service: DiscoveryService = Depends(_get_discovery_service),
) -> list[DiscoveredPageSummary]:
    """List pages discovered during a run."""
    return service.list_pages(run_id, category=category, limit=limit, offset=offset)


@router.get(
    "/runs/{run_id}/pages/{page_id}",
    response_model=DiscoveredPageDetail,
    summary="Get detailed intelligence for a single discovered page",
)
async def get_discovered_page_detail(
    run_id: str,
    page_id: str,
    service: DiscoveryService = Depends(_get_discovery_service),
) -> DiscoveredPageDetail:
    """Retrieve page elements, forms, tables, dialogs, and outgoing navigation edges."""
    return service.get_page_detail(run_id, page_id)


@router.get(
    "/runs/{run_id}/forms",
    response_model=list[DiscoveredFormSchema],
    summary="List discovered forms",
)
async def list_discovered_forms(
    run_id: str,
    page_id: str | None = Query(default=None),
    purpose: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    service: DiscoveryService = Depends(_get_discovery_service),
) -> list[DiscoveredFormSchema]:
    """List forms discovered during a run."""
    return service.list_forms(
        run_id,
        page_id=page_id,
        purpose=purpose,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/runs/{run_id}/workflows",
    response_model=list[PotentialWorkflowSchema],
    summary="List inferred potential workflows",
)
async def list_potential_workflows(
    run_id: str,
    workflow_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    service: DiscoveryService = Depends(_get_discovery_service),
) -> list[PotentialWorkflowSchema]:
    """List potential workflows inferred during discovery."""
    return service.list_workflows(
        run_id,
        workflow_type=workflow_type,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/runs/{run_id}/cancel",
    response_model=DiscoveryRunSummary,
    summary="Cancel an active discovery run",
)
async def cancel_discovery_run(
    run_id: str,
    service: DiscoveryService = Depends(_get_discovery_service),
) -> DiscoveryRunSummary:
    """Signal an active discovery run to stop cleanly and preserve partial results."""
    return service.cancel_run(run_id)
