"""SQLAlchemy repository for Module 8 healing attempts, candidates, memory mappings, and metrics."""

from sqlalchemy.orm import Session, selectinload

from app.models.execution import FailureClassification, TestCaseExecution
from app.models.healing import (
    ExecutionLocatorOverride,
    HealingApprovalRecord,
    HealingAttempt,
    HealingCandidateRecord,
    VerifiedHealingMapping,
)


class HealingRepository:
    """Data access layer for self-healing audit trails and verified memory mappings."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_attempt(self, attempt_id: str) -> HealingAttempt | None:
        return (
            self.db.query(HealingAttempt)
            .options(selectinload(HealingAttempt.candidates), selectinload(HealingAttempt.approvals))
            .filter(HealingAttempt.id == attempt_id)
            .first()
        )

    def get_attempt_by_idempotency(
        self, execution_id: str, idempotency_key: str
    ) -> HealingAttempt | None:
        return (
            self.db.query(HealingAttempt)
            .filter(
                HealingAttempt.execution_id == execution_id,
                HealingAttempt.idempotency_key == idempotency_key,
            )
            .first()
        )

    def list_attempts(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[HealingAttempt]:
        q = (
            self.db.query(HealingAttempt)
            .options(selectinload(HealingAttempt.candidates))
            .filter(HealingAttempt.owner_id == owner_id)
        )
        if execution_id:
            q = q.filter(HealingAttempt.execution_id == execution_id)
        if application_id:
            q = q.filter(HealingAttempt.application_id == application_id)
        if status:
            q = q.filter(HealingAttempt.status == status)
        return (
            q.order_by(HealingAttempt.created_at.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    def list_candidates(self, attempt_id: str) -> list[HealingCandidateRecord]:
        return (
            self.db.query(HealingCandidateRecord)
            .filter(HealingCandidateRecord.healing_attempt_id == attempt_id)
            .order_by(HealingCandidateRecord.rank.asc())
            .all()
        )

    def get_mapping(self, mapping_id: str) -> VerifiedHealingMapping | None:
        return self.db.get(VerifiedHealingMapping, mapping_id)

    def list_mappings(
        self,
        *,
        owner_id: str,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[VerifiedHealingMapping]:
        q = self.db.query(VerifiedHealingMapping).filter(
            VerifiedHealingMapping.owner_id == owner_id
        )
        if application_id:
            q = q.filter(VerifiedHealingMapping.application_id == application_id)
        if status:
            q = q.filter(VerifiedHealingMapping.status == status)
        return (
            q.order_by(VerifiedHealingMapping.updated_at.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    def find_active_mappings(
        self,
        *,
        owner_id: str,
        application_id: str,
        original_locator_key: str,
        page_url_path: str | None = None,
        page_fingerprint: str | None = None,
    ) -> list[VerifiedHealingMapping]:
        q = self.db.query(VerifiedHealingMapping).filter(
            VerifiedHealingMapping.owner_id == owner_id,
            VerifiedHealingMapping.application_id == application_id,
            VerifiedHealingMapping.original_locator_key == original_locator_key,
            VerifiedHealingMapping.status == "active",
        )
        rows = q.order_by(
            VerifiedHealingMapping.successful_reuse_count.desc(),
            VerifiedHealingMapping.updated_at.desc(),
        ).all()
        if not rows:
            return []
        # Prioritise exact page_fingerprint or page_url_path matches
        def _rank_key(m: VerifiedHealingMapping) -> tuple[int, int, int]:
            fp_match = 1 if (page_fingerprint and m.page_fingerprint == page_fingerprint) else 0
            path_match = 1 if (page_url_path and m.page_url_path == page_url_path) else 0
            return (fp_match, path_match, m.successful_reuse_count)

        return sorted(rows, key=_rank_key, reverse=True)

    def list_overrides(self, execution_id: str) -> list[ExecutionLocatorOverride]:
        return (
            self.db.query(ExecutionLocatorOverride)
            .filter(ExecutionLocatorOverride.execution_id == execution_id)
            .all()
        )

    def get_latest_approval(self, attempt_id: str) -> HealingApprovalRecord | None:
        return (
            self.db.query(HealingApprovalRecord)
            .filter(HealingApprovalRecord.healing_attempt_id == attempt_id)
            .order_by(HealingApprovalRecord.created_at.desc())
            .first()
        )

    def count_failures(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        application_id: str | None = None,
    ) -> tuple[int, int]:
        """Return (total_automation_failures, recoverable_failures) scoped to owner."""
        from app.models.execution import TestExecution

        q = (
            self.db.query(FailureClassification)
            .join(TestExecution, FailureClassification.execution_id == TestExecution.id)
            .filter(
                TestExecution.owner_id == owner_id,
                FailureClassification.is_application_defect.is_(False),
            )
        )
        if execution_id:
            q = q.filter(TestExecution.id == execution_id)
        if application_id:
            q = q.filter(TestExecution.application_id == application_id)
        rows = q.all()
        total = len(rows)
        rec = sum(1 for r in rows if r.recoverable)
        return total, rec

    def count_tests_passed_with_healing(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        application_id: str | None = None,
    ) -> int:
        from app.models.execution import TestExecution

        q = (
            self.db.query(TestCaseExecution)
            .join(TestExecution, TestCaseExecution.execution_id == TestExecution.id)
            .filter(
                TestExecution.owner_id == owner_id,
                TestCaseExecution.outcome == "passed",
                TestCaseExecution.healed_count > 0,
            )
        )
        if execution_id:
            q = q.filter(TestExecution.id == execution_id)
        if application_id:
            q = q.filter(TestExecution.application_id == application_id)
        return q.count()
