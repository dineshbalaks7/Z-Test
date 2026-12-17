"""SQLAlchemy repository for Module 9 evidence sessions, artifacts, telemetry, timelines, bundles, and retention."""

from sqlalchemy.orm import Session

from app.models.evidence import (
    CollectedConsoleEvent,
    CollectedNetworkEvent,
    EvidenceArtifact,
    EvidenceBundleRecord,
    EvidenceCollectionError,
    EvidenceCorrelationLink,
    EvidenceRecord,
    EvidenceRetentionRecord,
    EvidenceSession,
    ExecutionTimelineEvent,
)


class EvidenceRepository:
    """Data-access layer for Module 9 persisted evidence entities."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def list_sessions(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[EvidenceSession]:
        q = self.db.query(EvidenceSession).filter(EvidenceSession.owner_id == owner_id)
        if execution_id:
            q = q.filter(EvidenceSession.execution_id == execution_id)
        if application_id:
            q = q.filter(EvidenceSession.application_id == application_id)
        if status:
            q = q.filter(EvidenceSession.status == status)
        return q.order_by(EvidenceSession.created_at.desc()).offset(offset).limit(limit).all()

    def get_session_by_execution(self, execution_id: str) -> EvidenceSession | None:
        return (
            self.db.query(EvidenceSession)
            .filter(EvidenceSession.execution_id == execution_id)
            .first()
        )

    def get_artifact(self, artifact_id: str) -> EvidenceArtifact | None:
        return self.db.get(EvidenceArtifact, artifact_id)

    def list_artifacts(
        self,
        *,
        execution_id: str,
        artifact_type: str | None = None,
        test_case_id: str | None = None,
        trigger_reason: str | None = None,
        include_deleted: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EvidenceArtifact]:
        q = self.db.query(EvidenceArtifact).filter(EvidenceArtifact.execution_id == execution_id)
        if not include_deleted:
            q = q.filter(EvidenceArtifact.retention_status != "deleted")
        if artifact_type:
            q = q.filter(EvidenceArtifact.artifact_type == artifact_type)
        if test_case_id:
            q = q.filter(EvidenceArtifact.test_case_id == test_case_id)
        if trigger_reason:
            q = q.filter(EvidenceArtifact.trigger_reason == trigger_reason)
        return q.order_by(EvidenceArtifact.created_at.asc()).offset(offset).limit(limit).all()

    def list_network_events(
        self,
        *,
        execution_id: str,
        test_case_id: str | None = None,
        status_category: str | None = None,
        endpoint_contains: str | None = None,
        exclude_polling: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> list[CollectedNetworkEvent]:
        q = self.db.query(CollectedNetworkEvent).filter(
            CollectedNetworkEvent.execution_id == execution_id
        )
        if test_case_id:
            q = q.filter(CollectedNetworkEvent.test_case_id == test_case_id)
        if status_category:
            q = q.filter(CollectedNetworkEvent.status_category == status_category)
        if endpoint_contains:
            q = q.filter(CollectedNetworkEvent.endpoint_path.contains(endpoint_contains))
        if exclude_polling:
            q = q.filter(CollectedNetworkEvent.is_background_polling.is_(False))
        return q.order_by(CollectedNetworkEvent.sequence_id.asc()).offset(offset).limit(limit).all()

    def list_console_events(
        self,
        *,
        execution_id: str,
        test_case_id: str | None = None,
        event_type: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[CollectedConsoleEvent]:
        q = self.db.query(CollectedConsoleEvent).filter(
            CollectedConsoleEvent.execution_id == execution_id
        )
        if test_case_id:
            q = q.filter(CollectedConsoleEvent.test_case_id == test_case_id)
        if event_type:
            q = q.filter(CollectedConsoleEvent.event_type == event_type)
        return q.order_by(CollectedConsoleEvent.sequence_id.asc()).offset(offset).limit(limit).all()

    def list_records(
        self,
        *,
        execution_id: str,
        record_type: str | None = None,
        test_case_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EvidenceRecord]:
        q = self.db.query(EvidenceRecord).filter(EvidenceRecord.execution_id == execution_id)
        if record_type:
            q = q.filter(EvidenceRecord.record_type == record_type)
        if test_case_id:
            q = q.filter(EvidenceRecord.test_case_id == test_case_id)
        return q.order_by(EvidenceRecord.created_at.asc()).offset(offset).limit(limit).all()

    def list_timeline(
        self,
        *,
        execution_id: str,
        event_type: str | None = None,
        test_case_id: str | None = None,
        step_order: int | None = None,
        severity: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[ExecutionTimelineEvent]:
        q = self.db.query(ExecutionTimelineEvent).filter(
            ExecutionTimelineEvent.execution_id == execution_id
        )
        if event_type:
            q = q.filter(ExecutionTimelineEvent.event_type == event_type)
        if test_case_id:
            q = q.filter(ExecutionTimelineEvent.test_case_id == test_case_id)
        if step_order is not None:
            q = q.filter(ExecutionTimelineEvent.step_order == step_order)
        if severity:
            q = q.filter(ExecutionTimelineEvent.severity == severity)
        return q.order_by(ExecutionTimelineEvent.sequence_id.asc()).offset(offset).limit(limit).all()

    def list_correlations(
        self,
        *,
        execution_id: str,
        correlation_type: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[EvidenceCorrelationLink]:
        q = self.db.query(EvidenceCorrelationLink).filter(
            EvidenceCorrelationLink.execution_id == execution_id
        )
        if correlation_type:
            q = q.filter(EvidenceCorrelationLink.correlation_type == correlation_type)
        return q.order_by(EvidenceCorrelationLink.created_at.asc()).offset(offset).limit(limit).all()

    def list_errors(
        self,
        *,
        execution_id: str,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EvidenceCollectionError]:
        return (
            self.db.query(EvidenceCollectionError)
            .filter(EvidenceCollectionError.execution_id == execution_id)
            .order_by(EvidenceCollectionError.created_at.asc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    def list_bundles(
        self,
        *,
        execution_id: str,
        test_case_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[EvidenceBundleRecord]:
        q = self.db.query(EvidenceBundleRecord).filter(
            EvidenceBundleRecord.execution_id == execution_id
        )
        if test_case_id:
            q = q.filter(EvidenceBundleRecord.test_case_id == test_case_id)
        return q.order_by(EvidenceBundleRecord.created_at.desc()).offset(offset).limit(limit).all()

    def list_retention_records(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        limit: int = 100,
    ) -> list[EvidenceRetentionRecord]:
        q = self.db.query(EvidenceRetentionRecord).filter(
            EvidenceRetentionRecord.owner_id == owner_id
        )
        if execution_id:
            q = q.filter(EvidenceRetentionRecord.execution_id == execution_id)
        return q.order_by(EvidenceRetentionRecord.executed_at.desc()).limit(limit).all()
