"""Repository for persisting and querying Module 7 test datasets, versions, constraints, rules, and links."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.test_data import (
    DatasetExecutionLink,
    TestDataset,
    TestDatasetEntry,
    TestDatasetVersion,
)
from app.repositories.base import BaseRepository


class TestDataRepository(BaseRepository[TestDataset]):
    """Data access methods for versioned Module 7 test datasets and execution links."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, TestDataset)

    def list_datasets(
        self,
        *,
        owner_id: str,
        application_id: str | None = None,
        test_plan_id: str | None = None,
        approval_status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Sequence[TestDataset]:
        stmt = (
            select(TestDataset)
            .where(TestDataset.owner_id == owner_id)
            .order_by(TestDataset.created_at.desc())
        )
        if application_id:
            stmt = stmt.where(TestDataset.application_id == application_id)
        if test_plan_id:
            stmt = stmt.where(TestDataset.test_plan_id == test_plan_id)
        if approval_status:
            stmt = stmt.where(TestDataset.approval_status == approval_status)
        stmt = stmt.offset(offset).limit(limit)
        return self.session.scalars(stmt).all()

    def list_entries(self, dataset_id: str) -> Sequence[TestDatasetEntry]:
        stmt = (
            select(TestDatasetEntry)
            .where(TestDatasetEntry.dataset_id == dataset_id)
            .order_by(TestDatasetEntry.row_index.asc())
        )
        return self.session.scalars(stmt).all()

    def list_versions(self, dataset_id: str) -> Sequence[TestDatasetVersion]:
        stmt = (
            select(TestDatasetVersion)
            .where(TestDatasetVersion.dataset_id == dataset_id)
            .order_by(TestDatasetVersion.version_number.asc())
        )
        return self.session.scalars(stmt).all()

    def get_approved_version(
        self, dataset_id: str, version_number: int | None = None
    ) -> TestDatasetVersion | None:
        ds = self.get_by_id(dataset_id)
        if ds is None:
            return None
        target_ver = version_number or ds.approved_version_number
        if target_ver is None:
            return None
        stmt = select(TestDatasetVersion).where(
            TestDatasetVersion.dataset_id == dataset_id,
            TestDatasetVersion.version_number == target_ver,
            TestDatasetVersion.is_immutable.is_(True),
        )
        return self.session.scalar(stmt)

    def list_execution_links(self, dataset_id: str) -> Sequence[DatasetExecutionLink]:
        stmt = (
            select(DatasetExecutionLink)
            .where(DatasetExecutionLink.dataset_id == dataset_id)
            .order_by(DatasetExecutionLink.executed_at.desc())
        )
        return self.session.scalars(stmt).all()
