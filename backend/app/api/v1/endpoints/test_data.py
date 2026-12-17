"""API v1 endpoints for Module 7 intelligent test data generation, validation, versioning, and approvals."""

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ExecutionAccessDeniedError
from app.database.session import get_db
from app.llm.service import LLMService
from app.schemas.test_data import (
    BoundaryGenerationRequest,
    BoundaryGenerationResponse,
    DatasetApprovalRequest,
    DatasetCoverageSchema,
    DatasetEditRequest,
    DatasetExecutionRefSchema,
    DatasetGenerationRequest,
    DatasetRowSchema,
    DatasetValidationReport,
    PairwiseGenerationRequest,
    PairwiseGenerationResponse,
    TestDatasetDetailSchema,
    TestDatasetSummarySchema,
    TestDatasetVersionSchema,
)
from app.services.test_data_service import TestDataService

router = APIRouter(prefix="/test-data", tags=["Test Data"])


def _resolve_owner_id(
    owner_id_query: str | None = Query(default=None, alias="owner_id"),
    x_test_data_owner: str | None = Header(default=None, alias="X-Test-Data-Owner"),
) -> str:
    """Resolve caller ownership identifier for dataset endpoints."""
    if x_test_data_owner and owner_id_query and x_test_data_owner != owner_id_query:
        raise ExecutionAccessDeniedError("owner-header-mismatch")
    return x_test_data_owner or owner_id_query or "default"


def _get_test_data_service(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TestDataService:
    effective_settings = getattr(request.app.state, "settings", None) or settings
    llm_service: LLMService | None = getattr(request.app.state, "test_data_llm_service", None)
    if llm_service is None and effective_settings.TEST_DATA_LLM_ENABLED:
        llm_service = LLMService(effective_settings)
    return TestDataService(db=db, settings=effective_settings, llm_service=llm_service)


@router.post(
    "/datasets",
    response_model=TestDatasetDetailSchema,
    status_code=status.HTTP_201_CREATED,
    summary="Generate constraint-aware deterministic test dataset",
)
async def generate_dataset(
    payload: DatasetGenerationRequest,
    x_test_data_owner: str | None = Header(default=None, alias="X-Test-Data-Owner"),
    service: TestDataService = Depends(_get_test_data_service),
) -> TestDatasetDetailSchema:
    """Extract constraints and generate valid, invalid, BVA, pairwise, or rule-based datasets."""
    if x_test_data_owner and x_test_data_owner != payload.owner_id:
        raise ExecutionAccessDeniedError("owner-header-mismatch")
    return await service.generate_dataset(payload)


@router.get(
    "/datasets",
    response_model=list[TestDatasetSummarySchema],
    summary="List generated test datasets",
)
async def list_datasets(
    application_id: str | None = Query(default=None),
    test_plan_id: str | None = Query(default=None),
    approval_status: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> list[TestDatasetSummarySchema]:
    """List test datasets belonging to the caller."""
    return service.list_datasets(
        owner_id=owner_id,
        application_id=application_id,
        test_plan_id=test_plan_id,
        approval_status=approval_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/datasets/{dataset_id}",
    response_model=TestDatasetDetailSchema,
    summary="Retrieve full dataset details",
)
async def get_dataset(
    dataset_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> TestDatasetDetailSchema:
    """Retrieve extracted constraints, business rules, generated rows, validation, and versions."""
    return service.get_dataset(dataset_id, owner_id=owner_id)


@router.get(
    "/datasets/{dataset_id}/preview",
    response_model=list[DatasetRowSchema],
    summary="Preview non-sensitive generated values",
)
async def preview_dataset(
    dataset_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> list[DatasetRowSchema]:
    """Preview generated rows with sensitive fields represented only as vault references."""
    return service.preview_dataset(dataset_id, owner_id=owner_id)


@router.post(
    "/datasets/{dataset_id}/validate",
    response_model=DatasetValidationReport,
    summary="Validate dataset against extracted constraints",
)
async def validate_dataset(
    dataset_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> DatasetValidationReport:
    """Re-run deterministic constraint and cross-field rule validation on a dataset."""
    return service.validate_dataset_by_id(dataset_id, owner_id=owner_id)


@router.patch(
    "/datasets/{dataset_id}",
    response_model=TestDatasetDetailSchema,
    summary="Edit draft dataset and revalidate",
)
async def edit_dataset(
    dataset_id: str,
    payload: DatasetEditRequest,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> TestDatasetDetailSchema:
    """Update draft dataset rows or metadata cleanly; rejects already-approved immutable datasets."""
    return service.edit_dataset(dataset_id, payload, owner_id=owner_id)


@router.post(
    "/datasets/{dataset_id}/approve",
    response_model=TestDatasetDetailSchema,
    summary="Approve dataset and create immutable version",
)
async def approve_dataset(
    dataset_id: str,
    payload: DatasetApprovalRequest,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> TestDatasetDetailSchema:
    """Approve a locally validated dataset and freeze an immutable replayable snapshot."""
    return service.approve_dataset(dataset_id, payload, owner_id=owner_id)


@router.post(
    "/datasets/{dataset_id}/reject",
    response_model=TestDatasetDetailSchema,
    summary="Reject a draft dataset",
)
async def reject_dataset(
    dataset_id: str,
    payload: DatasetApprovalRequest,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> TestDatasetDetailSchema:
    """Reject a draft dataset with reviewer comment."""
    return service.reject_dataset(dataset_id, payload, owner_id=owner_id)


@router.get(
    "/datasets/{dataset_id}/coverage",
    response_model=DatasetCoverageSchema,
    summary="Retrieve dataset constraint and partition coverage",
)
async def get_dataset_coverage(
    dataset_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> DatasetCoverageSchema:
    """Compute constraint, partition, and boundary coverage summary for a dataset."""
    return service.get_coverage(dataset_id, owner_id=owner_id)


@router.get(
    "/datasets/{dataset_id}/versions",
    response_model=list[TestDatasetVersionSchema],
    summary="List immutable versions of a dataset",
)
async def list_dataset_versions(
    dataset_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> list[TestDatasetVersionSchema]:
    """List immutable dataset version snapshots for exact bug reproduction."""
    return service.list_versions(dataset_id, owner_id=owner_id)


@router.get(
    "/datasets/{dataset_id}/executions",
    response_model=list[DatasetExecutionRefSchema],
    summary="List execution history linked to this dataset",
)
async def list_dataset_executions(
    dataset_id: str,
    owner_id: str = Depends(_resolve_owner_id),
    service: TestDataService = Depends(_get_test_data_service),
) -> list[DatasetExecutionRefSchema]:
    """List past parameterized execution outcomes associated with this dataset."""
    return service.list_execution_history(dataset_id, owner_id=owner_id)


@router.post(
    "/boundary-values",
    response_model=BoundaryGenerationResponse,
    summary="Compute deterministic boundary values (integer, Decimal, length, date)",
)
async def generate_boundary_values(
    payload: BoundaryGenerationRequest,
    service: TestDataService = Depends(_get_test_data_service),
) -> BoundaryGenerationResponse:
    """Compute deduplicated boundary values for constrained numeric, string, and date fields."""
    return service.generate_boundary_values(payload)


@router.post(
    "/pairwise",
    response_model=PairwiseGenerationResponse,
    summary="Generate bounded pairwise combinations with coverage report",
)
async def generate_pairwise_combinations(
    payload: PairwiseGenerationRequest,
    service: TestDataService = Depends(_get_test_data_service),
) -> PairwiseGenerationResponse:
    """Generate bounded 2-way combinations supporting required and excluded pairs."""
    return service.generate_pairwise_combinations(payload)
