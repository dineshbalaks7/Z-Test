"""Evidence bundle builder, secure ZIP exporter, and Module 10 RCA context packager."""

import io
import json
from pathlib import Path
from typing import Any
import uuid
import zipfile

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.evidence.filter import EvidenceFilter
from app.evidence.redaction import RedactionService
from app.evidence.storage_manager import ArtifactStorageManager, EvidenceQuotaExceededError
from app.models.evidence import (
    CollectedConsoleEvent,
    CollectedNetworkEvent,
    EvidenceArtifact,
    EvidenceBundleRecord,
    EvidenceCollectionError,
    EvidenceRecord,
    EvidenceSession,
    ExecutionTimelineEvent,
)
from app.models.execution import (
    TestAssertionExecution,
    TestCaseExecution,
    TestExecution,
    TestStepExecution,
)
from app.models.healing import HealingAttempt
from app.schemas.evidence import RCAContextPreparation, RedactionSummary
from app.utils.datetime import utc_now

_MAX_RCA_TIMELINE_EXCERPT = 50


class EvidenceBundleBuilder:
    """Packages execution or test-case evidence into structured JSON & secure export ZIPs."""

    def __init__(
        self,
        settings: Settings,
        storage: ArtifactStorageManager,
        redactor: RedactionService,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.redactor = redactor
        self.ev_filter = EvidenceFilter()

    def build_bundle(
        self,
        db: Session,
        *,
        session_row: EvidenceSession,
        test_case_id: str | None = None,
        include_restricted: bool = False,
        export_zip: bool = True,
    ) -> EvidenceBundleRecord:
        """Assemble redacted manifest, Module 10 RCA context package, and optional ZIP archive."""
        allow_restricted = bool(include_restricted and self.settings.EVIDENCE_EXPORT_INCLUDE_RESTRICTED)
        exec_row = db.get(TestExecution, session_row.execution_id)
        scope = "test_case" if test_case_id else "execution"

        # Query evidence scoped to execution (and optional test_case_id)
        art_q = db.query(EvidenceArtifact).filter(
            EvidenceArtifact.evidence_session_id == session_row.id,
            EvidenceArtifact.retention_status != "deleted",
        )
        net_q = db.query(CollectedNetworkEvent).filter(
            CollectedNetworkEvent.evidence_session_id == session_row.id
        )
        con_q = db.query(CollectedConsoleEvent).filter(
            CollectedConsoleEvent.evidence_session_id == session_row.id
        )
        rec_q = db.query(EvidenceRecord).filter(
            EvidenceRecord.evidence_session_id == session_row.id
        )
        tl_q = db.query(ExecutionTimelineEvent).filter(
            ExecutionTimelineEvent.evidence_session_id == session_row.id
        )
        err_q = db.query(EvidenceCollectionError).filter(
            EvidenceCollectionError.evidence_session_id == session_row.id
        )
        case_q = db.query(TestCaseExecution).filter(
            TestCaseExecution.execution_id == session_row.execution_id
        )
        step_q = db.query(TestStepExecution).filter(
            TestStepExecution.execution_id == session_row.execution_id
        )
        assert_q = db.query(TestAssertionExecution).filter(
            TestAssertionExecution.execution_id == session_row.execution_id
        )
        heal_q = db.query(HealingAttempt).filter(
            HealingAttempt.execution_id == session_row.execution_id
        )

        if test_case_id:
            art_q = art_q.filter(EvidenceArtifact.test_case_id == test_case_id)
            net_q = net_q.filter(CollectedNetworkEvent.test_case_id == test_case_id)
            con_q = con_q.filter(CollectedConsoleEvent.test_case_id == test_case_id)
            rec_q = rec_q.filter(EvidenceRecord.test_case_id == test_case_id)
            tl_q = tl_q.filter(ExecutionTimelineEvent.test_case_id == test_case_id)
            case_q = case_q.filter(TestCaseExecution.test_case_id == test_case_id)
            step_q = step_q.filter(TestStepExecution.test_case_id == test_case_id)
            assert_q = assert_q.filter(TestAssertionExecution.test_case_id == test_case_id)
            heal_q = heal_q.filter(HealingAttempt.test_case_id == test_case_id)

        artifacts = [a for a in art_q.all() if a.artifact_type != "bundle_zip"]
        net_rows = net_q.order_by(CollectedNetworkEvent.sequence_id.asc()).all()
        con_rows = con_q.order_by(CollectedConsoleEvent.sequence_id.asc()).all()
        rec_rows = rec_q.order_by(EvidenceRecord.created_at.asc()).all()
        tl_rows = tl_q.order_by(ExecutionTimelineEvent.sequence_id.asc()).all()
        err_rows = err_q.all()
        case_rows = case_q.all()
        step_rows = step_q.order_by(TestStepExecution.step_order.asc()).all()
        assert_rows = assert_q.all()
        heal_rows = heal_q.all()

        included_artifacts: list[EvidenceArtifact] = []
        skipped_restricted: list[dict[str, Any]] = []
        for art in artifacts:
            if art.sensitivity_level == "restricted" and not allow_restricted:
                skipped_restricted.append(
                    {
                        "id": art.id,
                        "artifact_type": art.artifact_type,
                        "filename": art.filename,
                        "reason": "Restricted artifact omitted because include_restricted=false or disabled by policy.",
                    }
                )
            else:
                included_artifacts.append(art)

        # Build compact redacted RCA context package for Module 10 (no LLM inference here)
        missing_notes: list[str] = []
        if err_rows:
            missing_notes.append(f"{len(err_rows)} non-fatal evidence collection error(s) recorded.")
        if session_row.quota_breached:
            missing_notes.append("Evidence storage quota was breached; some artifacts could not be persisted.")
        if skipped_restricted:
            missing_notes.append(
                f"{len(skipped_restricted)} restricted artifact(s) (video/trace) excluded from bundle."
            )

        contradictory: list[str] = []
        for cr in case_rows:
            cm = dict(cr.metrics_json or {})
            for item in cm.get("contradictory_evidence") or []:
                if str(item) not in contradictory:
                    contradictory.append(str(item))

        failed_steps = [
            self.redactor.redact_payload(
                {
                    "test_case_id": s.test_case_id,
                    "step_order": s.step_order,
                    "action": s.action,
                    "status": s.status,
                    "error_code": s.error_code,
                    "error_message": s.error_message,
                    "duration_ms": s.duration_ms,
                }
            )[0]
            for s in step_rows
            if s.status != "success"
        ]

        failed_assertions = [
            self.redactor.redact_payload(
                {
                    "assertion_id": a.assertion_id,
                    "test_case_id": a.test_case_id,
                    "assertion_type": a.assertion_type,
                    "critical": a.critical,
                    "status": a.status,
                    "expected_value": a.expected_value_json,
                    "actual_value": a.actual_value_json,
                    "failure_reason": a.failure_reason,
                    "evidence_refs": a.evidence_refs_json,
                }
            )[0]
            for a in assert_rows
            if a.status in {"failed", "error", "inconclusive", "unsupported"}
        ]

        unexpected_http: list[dict[str, Any]] = []
        expected_http: list[dict[str, Any]] = []
        transport_or_inc: list[dict[str, Any]] = []
        for n in net_rows:
            entry = {
                "request_id": n.request_id,
                "test_case_id": n.test_case_id,
                "step_order": n.step_order,
                "method": n.method,
                "url": n.sanitised_url,
                "endpoint_path": n.endpoint_path,
                "status_code": n.status_code,
                "status_category": n.status_category,
                "duration_ms": n.duration_ms,
                "failure_reason": n.failure_reason,
            }
            if n.status_category == "expected_http_error":
                expected_http.append(entry)
            elif n.status_category == "unexpected_http_error":
                unexpected_http.append(entry)
            elif n.status_category in {"transport_failure", "incomplete", "cancelled"}:
                transport_or_inc.append(entry)

        console_errs = [
            {
                "event_type": c.event_type,
                "message": c.message,
                "source": c.source,
                "line_number": c.line_number,
                "page_url": c.page_url,
                "occurrence_count": c.occurrence_count,
                "test_case_id": c.test_case_id,
                "step_order": c.step_order,
            }
            for c in con_rows
            if c.event_type in {"pageerror", "console_error", "console_warning"}
        ][:40]

        dom_snaps = [
            {
                "test_case_id": r.test_case_id,
                "step_order": r.step_order,
                "summary": r.summary_json,
            }
            for r in rec_rows
            if r.record_type == "dom_snapshot"
        ][:10]

        healing_summaries = [
            {
                "healing_attempt_id": h.id,
                "test_case_id": h.test_case_id,
                "step_order": h.step_order,
                "failure_category": h.failure_category,
                "healing_level": h.healing_level,
                "strategy_name": h.strategy_name,
                "status": h.status,
                "verification_status": h.verification_status,
                "confidence_score": h.confidence_score,
                "original_locator": h.original_locator_json,
                "proposed_locator": h.proposed_locator_json,
            }
            for h in heal_rows
        ][:20]

        screenshot_ids = [
            a.id for a in included_artifacts if a.artifact_type == "screenshot"
        ][:25]

        timeline_excerpt = [
            {
                "sequence_id": t.sequence_id,
                "timestamp_utc": t.timestamp_utc.isoformat(),
                "event_type": t.event_type,
                "severity": t.severity,
                "test_case_id": t.test_case_id,
                "step_order": t.step_order,
                "summary": t.summary,
                "association_type": t.association_type,
            }
            for t in tl_rows[-_MAX_RCA_TIMELINE_EXCERPT:]
        ]

        completeness = "complete"
        if session_row.status in {"partial", "failed", "cancelled"} or session_row.quota_breached or missing_notes:
            completeness = "partial"
        if not artifacts and not net_rows and not con_rows and not tl_rows:
            completeness = "empty"

        rca_raw = RCAContextPreparation(
            execution_id=session_row.execution_id,
            application_id=session_row.application_id,
            test_case_id=test_case_id,
            dataset_version_id=exec_row.dataset_version_id if exec_row else session_row.dataset_version_id,
            evidence_completeness=completeness,
            missing_evidence_notes=missing_notes,
            failed_steps=failed_steps[:30],
            failed_assertions=failed_assertions[:30],
            contradictory_evidence=contradictory[:20],
            healing_attempts=healing_summaries,
            unexpected_http_errors=unexpected_http[:30],
            expected_http_errors=expected_http[:20],
            transport_or_incomplete_requests=transport_or_inc[:30],
            console_errors_and_exceptions=console_errs,
            dom_failure_snapshots=dom_snaps,
            screenshot_artifact_ids=screenshot_ids,
            timeline_excerpt=timeline_excerpt,
            redaction_summary=RedactionSummary(applied=True),
        )
        rca_dict, rca_red_summary = self.redactor.redact_payload(rca_raw.model_dump(mode="json"))
        rca_dict["redaction_summary"] = rca_red_summary.model_dump(mode="json")
        rca_dict["token_budget_char_estimate"] = len(json.dumps(rca_dict, default=str))

        manifest = {
            "bundle_scope": scope,
            "execution_id": session_row.execution_id,
            "application_id": session_row.application_id,
            "test_case_id": test_case_id,
            "created_at": utc_now().isoformat(),
            "completeness": completeness,
            "include_restricted": allow_restricted,
            "artifact_count": len(included_artifacts),
            "skipped_restricted": skipped_restricted,
            "network_event_count": len(net_rows),
            "console_event_count": len(con_rows),
            "timeline_event_count": len(tl_rows),
            "collection_error_count": len(err_rows),
            "artifacts": [
                {
                    "id": a.id,
                    "artifact_type": a.artifact_type,
                    "trigger_reason": a.trigger_reason,
                    "filename": a.filename,
                    "size_bytes": a.size_bytes,
                    "sha256_checksum": a.sha256_checksum,
                    "sensitivity_level": a.sensitivity_level,
                    "masked": a.masked,
                    "redacted": a.redacted,
                }
                for a in included_artifacts
            ],
        }

        zip_artifact_id: str | None = None
        total_items = len(included_artifacts) + len(net_rows) + len(con_rows) + len(tl_rows)
        total_size_bytes = sum(int(a.size_bytes or 0) for a in included_artifacts)

        if export_zip:
            zip_bytes = self._build_zip_bytes(
                manifest=manifest,
                rca_context=rca_dict,
                timeline_rows=tl_rows,
                network_rows=net_rows,
                console_rows=con_rows,
                artifacts=included_artifacts,
            )
            current_exec_bytes = sum(
                int(a.size_bytes or 0)
                for a in db.query(EvidenceArtifact)
                .filter(
                    EvidenceArtifact.execution_id == session_row.execution_id,
                    EvidenceArtifact.retention_status != "deleted",
                )
                .all()
            )
            try:
                _, rel_path, z_size, z_sha = self.storage.write_bytes_atomic(
                    application_id=session_row.application_id,
                    execution_id=session_row.execution_id,
                    subdir="bundles",
                    filename=f"bundle_{session_row.execution_id}_{test_case_id or 'all'}_{uuid.uuid4().hex[:8]}.zip",
                    data=zip_bytes,
                    current_execution_bytes=current_exec_bytes,
                )
                zip_art = EvidenceArtifact(
                    evidence_session_id=session_row.id,
                    execution_id=session_row.execution_id,
                    application_id=session_row.application_id,
                    owner_id=session_row.owner_id,
                    test_case_id=test_case_id,
                    artifact_type="bundle_zip",
                    trigger_reason="bundle_export",
                    relative_path=rel_path,
                    filename=Path(rel_path).name,
                    mime_type="application/zip",
                    size_bytes=z_size,
                    sha256_checksum=z_sha,
                    redacted=not allow_restricted,
                    masked=True,
                    sensitivity_level="restricted" if allow_restricted else "sensitive",
                    retention_status="active",
                )
                db.add(zip_art)
                db.flush()
                zip_artifact_id = zip_art.id
                total_size_bytes += z_size
                session_row.total_artifacts += 1
                session_row.total_storage_bytes += z_size
            except EvidenceQuotaExceededError as exc:
                session_row.quota_breached = True
                completeness = "partial"
                missing_notes.append(str(exc))
                rca_dict["evidence_completeness"] = "partial"
                rca_dict["missing_evidence_notes"] = missing_notes

        bundle_row = EvidenceBundleRecord(
            evidence_session_id=session_row.id,
            execution_id=session_row.execution_id,
            application_id=session_row.application_id,
            owner_id=session_row.owner_id,
            test_case_id=test_case_id,
            bundle_scope=scope,
            status=completeness if completeness != "empty" else "partial",
            include_restricted=allow_restricted,
            manifest_json=manifest,
            rca_context_json=rca_dict,
            zip_artifact_id=zip_artifact_id,
            total_items=total_items,
            total_size_bytes=total_size_bytes,
        )
        db.add(bundle_row)
        db.flush()
        return bundle_row

    def _build_zip_bytes(
        self,
        *,
        manifest: dict[str, Any],
        rca_context: dict[str, Any],
        timeline_rows: list[ExecutionTimelineEvent],
        network_rows: list[CollectedNetworkEvent],
        console_rows: list[CollectedConsoleEvent],
        artifacts: list[EvidenceArtifact],
    ) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=2, default=str))
            zf.writestr("rca_context.json", json.dumps(rca_context, indent=2, default=str))
            zf.writestr(
                "timeline.json",
                json.dumps(
                    [
                        {
                            "sequence_id": t.sequence_id,
                            "timestamp_utc": t.timestamp_utc.isoformat(),
                            "event_type": t.event_type,
                            "severity": t.severity,
                            "summary": t.summary,
                            "test_case_id": t.test_case_id,
                            "step_order": t.step_order,
                            "association_type": t.association_type,
                        }
                        for t in timeline_rows
                    ],
                    indent=2,
                    default=str,
                ),
            )
            zf.writestr(
                "network_events.json",
                json.dumps(
                    [
                        {
                            "request_id": n.request_id,
                            "method": n.method,
                            "sanitised_url": n.sanitised_url,
                            "endpoint_path": n.endpoint_path,
                            "status_code": n.status_code,
                            "status_category": n.status_category,
                            "duration_ms": n.duration_ms,
                            "failure_reason": n.failure_reason,
                            "test_case_id": n.test_case_id,
                            "step_order": n.step_order,
                        }
                        for n in network_rows
                    ],
                    indent=2,
                    default=str,
                ),
            )
            zf.writestr(
                "console_events.json",
                json.dumps(
                    [
                        {
                            "event_type": c.event_type,
                            "message": c.message,
                            "source": c.source,
                            "occurrence_count": c.occurrence_count,
                            "page_url": c.page_url,
                            "test_case_id": c.test_case_id,
                            "step_order": c.step_order,
                        }
                        for c in console_rows
                    ],
                    indent=2,
                    default=str,
                ),
            )
            for art in artifacts:
                try:
                    file_path = self.storage.resolve_safe_path(art.relative_path)
                    if file_path.is_file():
                        zf.write(
                            file_path,
                            arcname=f"artifacts/{art.artifact_type}/{art.filename}",
                        )
                except Exception:
                    continue
        return buf.getvalue()
