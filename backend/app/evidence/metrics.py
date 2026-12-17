"""Zero-denominator-safe evidence observability metrics calculator."""

from sqlalchemy.orm import Session

from app.models.evidence import (
    CollectedConsoleEvent,
    CollectedNetworkEvent,
    EvidenceArtifact,
    EvidenceCollectionError,
    EvidenceSession,
    ExecutionTimelineEvent,
)
from app.models.execution import TestCaseExecution
from app.schemas.evidence import EvidenceMetricsSchema


class EvidenceMetricsCalculator:
    """Computes zero-denominator-safe evidence coverage, storage usage, and collection error metrics."""

    @staticmethod
    def compute(db: Session, *, owner_id: str, execution_id: str | None = None) -> EvidenceMetricsSchema:
        sess_q = db.query(EvidenceSession).filter(EvidenceSession.owner_id == owner_id)
        art_q = db.query(EvidenceArtifact).filter(
            EvidenceArtifact.owner_id == owner_id,
            EvidenceArtifact.retention_status != "deleted",
        )
        net_q = db.query(CollectedNetworkEvent).filter(CollectedNetworkEvent.owner_id == owner_id)
        con_q = db.query(CollectedConsoleEvent).filter(CollectedConsoleEvent.owner_id == owner_id)
        tl_q = db.query(ExecutionTimelineEvent).filter(ExecutionTimelineEvent.owner_id == owner_id)
        err_q = db.query(EvidenceCollectionError).filter(EvidenceCollectionError.owner_id == owner_id)

        if execution_id:
            sess_q = sess_q.filter(EvidenceSession.execution_id == execution_id)
            art_q = art_q.filter(EvidenceArtifact.execution_id == execution_id)
            net_q = net_q.filter(CollectedNetworkEvent.execution_id == execution_id)
            con_q = con_q.filter(CollectedConsoleEvent.execution_id == execution_id)
            tl_q = tl_q.filter(ExecutionTimelineEvent.execution_id == execution_id)
            err_q = err_q.filter(EvidenceCollectionError.execution_id == execution_id)

        sessions = sess_q.all()
        artifacts = art_q.all()
        net_events = net_q.all()
        con_events = con_q.all()
        tl_count = tl_q.count()
        err_count = err_q.count()

        if execution_id:
            cases = (
                db.query(TestCaseExecution)
                .filter(TestCaseExecution.execution_id == execution_id)
                .all()
            )
        else:
            exec_ids = [s.execution_id for s in sessions]
            cases = (
                db.query(TestCaseExecution)
                .filter(TestCaseExecution.execution_id.in_(exec_ids))
                .all()
                if exec_ids
                else []
            )

        fail_cases = [
            c for c in cases if c.outcome in {"failed", "automation_error", "blocked", "inconclusive"}
        ]
        fail_case_ids = {c.test_case_id for c in fail_cases}
        shot_case_ids = {
            a.test_case_id
            for a in artifacts
            if a.artifact_type == "screenshot" and a.test_case_id is not None
        }
        covered_fail_cases = len(fail_case_ids.intersection(shot_case_ids))
        fail_coverage = (
            round(covered_fail_cases / len(fail_cases), 4)
            if len(fail_cases) > 0
            else 0.0
        )

        total_attempts = len(artifacts) + err_count
        err_rate = round(err_count / total_attempts, 4) if total_attempts > 0 else 0.0

        return EvidenceMetricsSchema(
            execution_id=execution_id,
            total_sessions=len(sessions),
            total_test_cases_evaluated=len(cases),
            cases_with_failure_or_error=len(fail_cases),
            failure_cases_with_screenshot=covered_fail_cases,
            failure_screenshot_coverage_rate=fail_coverage,
            total_artifacts=len(artifacts),
            total_storage_bytes=sum(int(a.size_bytes or 0) for a in artifacts),
            screenshot_count=sum(1 for a in artifacts if a.artifact_type == "screenshot"),
            video_count=sum(1 for a in artifacts if a.artifact_type == "video"),
            trace_count=sum(1 for a in artifacts if a.artifact_type == "trace"),
            dom_snapshot_count=sum(1 for a in artifacts if a.artifact_type == "dom_snapshot"),
            network_event_count=len(net_events),
            unexpected_http_error_count=sum(
                1 for e in net_events if e.status_category == "unexpected_http_error"
            ),
            console_error_count=sum(
                int(c.occurrence_count or 1)
                for c in con_events
                if c.event_type in {"pageerror", "console_error"}
            ),
            timeline_event_count=tl_count,
            collection_error_count=err_count,
            collection_error_rate=err_rate,
            quota_breached_sessions=sum(1 for s in sessions if s.quota_breached),
            metric_formulas={
                "failure_screenshot_coverage_rate": (
                    "failure_cases_with_screenshot / cases_with_failure_or_error "
                    "(0.0 when cases_with_failure_or_error == 0)"
                ),
                "collection_error_rate": (
                    "collection_error_count / (total_artifacts + collection_error_count) "
                    "(0.0 when denominator == 0)"
                ),
            },
        )
