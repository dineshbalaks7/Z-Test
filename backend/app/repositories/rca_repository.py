"""Repository layer for Module 10 Root Cause Analysis entities."""

from sqlalchemy import desc, or_
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ExecutionAccessDeniedError, NotFoundError
from app.models.execution import TestExecution
from app.models.rca import (
    DefectDraft,
    PotentialDuplicateDefect,
    RCAEvidenceAssociation,
    RCAHypothesis,
    RCAReviewHistory,
    RootCauseAnalysis,
)


class RCARepository:
    """Data access helper enforcing owner isolation and eager loading for RCA entities."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def require_owned_execution(self, execution_id: str, owner_id: str) -> TestExecution:
        ex = self.db.get(TestExecution, execution_id)
        if ex is None:
            raise NotFoundError(f"Execution '{execution_id}' was not found.")
        if ex.owner_id != owner_id:
            raise ExecutionAccessDeniedError(execution_id)
        return ex

    def get_analysis_owned(self, analysis_id: str, owner_id: str) -> RootCauseAnalysis:
        row = (
            self.db.query(RootCauseAnalysis)
            .options(
                selectinload(RootCauseAnalysis.hypotheses),
                selectinload(RootCauseAnalysis.defect_draft),
                selectinload(RootCauseAnalysis.severity_recommendation),
            )
            .filter(RootCauseAnalysis.id == analysis_id)
            .first()
        )
        if row is None:
            raise NotFoundError(f"RCA analysis '{analysis_id}' was not found.")
        if row.owner_id != owner_id:
            raise ExecutionAccessDeniedError(row.execution_id)
        return row

    def list_analyses(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        application_id: str | None = None,
        status: str | None = None,
        evidence_strength: str | None = None,
        review_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RootCauseAnalysis]:
        if execution_id is not None:
            self.require_owned_execution(execution_id, owner_id)
        q = (
            self.db.query(RootCauseAnalysis)
            .options(
                selectinload(RootCauseAnalysis.hypotheses),
                selectinload(RootCauseAnalysis.defect_draft),
                selectinload(RootCauseAnalysis.severity_recommendation),
            )
            .filter(RootCauseAnalysis.owner_id == owner_id)
        )
        if execution_id:
            q = q.filter(RootCauseAnalysis.execution_id == execution_id)
        if application_id:
            q = q.filter(RootCauseAnalysis.application_id == application_id)
        if status:
            q = q.filter(RootCauseAnalysis.status == status)
        if evidence_strength:
            q = q.filter(RootCauseAnalysis.evidence_strength == evidence_strength)
        if review_status:
            q = q.filter(RootCauseAnalysis.review_status == review_status)
        return (
            q.order_by(desc(RootCauseAnalysis.created_at), desc(RootCauseAnalysis.version_number))
            .offset(offset)
            .limit(limit)
            .all()
        )

    def list_hypotheses(self, *, analysis_id: str, owner_id: str) -> list[RCAHypothesis]:
        analysis = self.get_analysis_owned(analysis_id, owner_id)
        return (
            self.db.query(RCAHypothesis)
            .filter(RCAHypothesis.analysis_id == analysis.id)
            .order_by(RCAHypothesis.rank_order.asc())
            .all()
        )

    def list_evidence_associations(
        self,
        *,
        analysis_id: str,
        owner_id: str,
    ) -> list[RCAEvidenceAssociation]:
        analysis = self.get_analysis_owned(analysis_id, owner_id)
        return (
            self.db.query(RCAEvidenceAssociation)
            .filter(RCAEvidenceAssociation.analysis_id == analysis.id)
            .all()
        )

    def list_review_history(self, *, analysis_id: str, owner_id: str) -> list[RCAReviewHistory]:
        analysis = self.get_analysis_owned(analysis_id, owner_id)
        return (
            self.db.query(RCAReviewHistory)
            .filter(RCAReviewHistory.analysis_id == analysis.id)
            .order_by(RCAReviewHistory.created_at.asc())
            .all()
        )

    def list_defect_drafts(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        application_id: str | None = None,
        review_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[DefectDraft]:
        if execution_id is not None:
            self.require_owned_execution(execution_id, owner_id)
        q = self.db.query(DefectDraft).filter(DefectDraft.owner_id == owner_id)
        if execution_id:
            q = q.filter(DefectDraft.execution_id == execution_id)
        if application_id:
            q = q.filter(DefectDraft.application_id == application_id)
        if review_status:
            q = q.filter(DefectDraft.review_status == review_status)
        return q.order_by(desc(DefectDraft.created_at)).offset(offset).limit(limit).all()

    def get_defect_draft_owned(self, draft_id: str, owner_id: str) -> DefectDraft:
        row = self.db.get(DefectDraft, draft_id)
        if row is None:
            raise NotFoundError(f"Defect draft '{draft_id}' was not found.")
        if row.owner_id != owner_id:
            raise ExecutionAccessDeniedError(row.execution_id)
        return row

    def list_duplicate_candidates(
        self,
        *,
        draft_id: str,
        owner_id: str,
    ) -> list[PotentialDuplicateDefect]:
        draft = self.get_defect_draft_owned(draft_id, owner_id)
        return (
            self.db.query(PotentialDuplicateDefect)
            .filter(PotentialDuplicateDefect.owner_id == owner_id)
            .filter(
                or_(
                    PotentialDuplicateDefect.source_defect_draft_id == draft.id,
                    PotentialDuplicateDefect.candidate_defect_draft_id == draft.id,
                )
            )
            .order_by(desc(PotentialDuplicateDefect.similarity_score))
            .all()
        )
