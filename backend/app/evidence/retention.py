"""Evidence retention manager guarding active executions while cleaning expired & passed artifacts."""

from datetime import timedelta
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.evidence.storage_manager import ArtifactStorageManager
from app.models.evidence import EvidenceArtifact, EvidenceRetentionRecord, EvidenceSession
from app.models.execution import TestExecution
from app.utils.datetime import utc_now

_ACTIVE_EXECUTION_STATUSES = frozenset({"pending", "running", "awaiting_approval", "paused"})


class RetentionManager:
    """Enforces retention windows, fail-only video cleanup, and active execution safety."""

    def __init__(self, settings: Settings, storage: ArtifactStorageManager) -> None:
        self.settings = settings
        self.storage = storage

    def apply_retention(
        self,
        db: Session,
        *,
        owner_id: str,
        execution_id: str | None = None,
        active_execution_ids: set[str] | None = None,
        dry_run: bool = False,
        purge_passed_videos: bool = True,
        purge_expired: bool = True,
    ) -> list[EvidenceRetentionRecord]:
        """Run retention cleanup without ever deleting evidence belonging to active executions."""
        now = utc_now()
        active_ids = set(active_execution_ids or ())
        records: list[EvidenceRetentionRecord] = []

        # Query non-deleted artifacts belonging to owner
        art_q = db.query(EvidenceArtifact).filter(
            EvidenceArtifact.owner_id == owner_id,
            EvidenceArtifact.retention_status != "deleted",
        )
        if execution_id:
            art_q = art_q.filter(EvidenceArtifact.execution_id == execution_id)

        artifacts = art_q.all()
        exec_cache: dict[str, TestExecution | None] = {}

        for art in artifacts:
            if art.execution_id not in exec_cache:
                exec_cache[art.execution_id] = db.get(TestExecution, art.execution_id)
            ex_row = exec_cache[art.execution_id]

            is_active = (
                art.execution_id in active_ids
                or (ex_row is not None and ex_row.status in _ACTIVE_EXECUTION_STATUSES)
            )
            if is_active:
                rec = EvidenceRetentionRecord(
                    evidence_session_id=art.evidence_session_id,
                    execution_id=art.execution_id,
                    owner_id=owner_id,
                    policy_action="skip_active_execution",
                    artifact_id=art.id,
                    artifact_type=art.artifact_type,
                    bytes_reclaimed=0,
                    status="skipped_active_execution",
                    reason="Evidence belongs to an active/paused execution and cannot be deleted.",
                )
                db.add(rec)
                records.append(rec)
                continue

            has_failures = bool(
                ex_row is not None
                and (
                    ex_row.failed_count > 0
                    or ex_row.automation_error_count > 0
                    or ex_row.blocked_count > 0
                    or ex_row.status in {"failed", "interrupted"}
                )
            )

            # 1. Fail-only video cleanup for passed executions
            if (
                purge_passed_videos
                and art.artifact_type == "video"
                and not has_failures
                and not self.settings.EVIDENCE_VIDEO_RETAIN_ON_PASS
            ):
                reclaimed = art.size_bytes if dry_run else self.storage.delete_relative_path(art.relative_path)
                if not dry_run:
                    art.retention_status = "deleted"
                rec = EvidenceRetentionRecord(
                    evidence_session_id=art.evidence_session_id,
                    execution_id=art.execution_id,
                    owner_id=owner_id,
                    policy_action="cleanup_passed_video",
                    artifact_id=art.id,
                    artifact_type=art.artifact_type,
                    bytes_reclaimed=reclaimed,
                    status="applied" if not dry_run else "dry_run",
                    reason="Passed-execution video purged per fail-only retention policy.",
                )
                db.add(rec)
                records.append(rec)
                continue

            # 2. Expired artifact cleanup
            expires_at = art.expires_at
            if expires_at is not None and expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=now.tzinfo)
            if purge_expired and expires_at is not None and expires_at <= now:
                reclaimed = art.size_bytes if dry_run else self.storage.delete_relative_path(art.relative_path)
                if not dry_run:
                    art.retention_status = "deleted"
                rec = EvidenceRetentionRecord(
                    evidence_session_id=art.evidence_session_id,
                    execution_id=art.execution_id,
                    owner_id=owner_id,
                    policy_action="cleanup_expired",
                    artifact_id=art.id,
                    artifact_type=art.artifact_type,
                    bytes_reclaimed=reclaimed,
                    status="applied" if not dry_run else "dry_run",
                    reason=f"Artifact expired at {expires_at.isoformat()}.",
                )
                db.add(rec)
                records.append(rec)

        db.flush()
        return records

    def default_expiry(self, *, is_failure_related: bool) -> timedelta:
        days = (
            self.settings.EVIDENCE_RETENTION_FAILED_DAYS
            if is_failure_related
            else self.settings.EVIDENCE_RETENTION_DAYS
        )
        return timedelta(days=days)
