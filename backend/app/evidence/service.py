"""Top-level Module 9 EvidenceService orchestrating collectors, correlation, timeline, bundles, and retention."""

import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.database.session import SessionLocal
from app.evidence.bundle import EvidenceBundleBuilder
from app.evidence.collectors import (
    CollectedArtifactDescriptor,
    ConsoleCollector,
    DomSnapshotCollector,
    NetworkCollector,
    ScreenshotCollector,
    TraceCollector,
    VideoCollector,
)
from app.evidence.correlator import EventCorrelator
from app.evidence.filter import EvidenceFilter
from app.evidence.metrics import EvidenceMetricsCalculator
from app.evidence.redaction import RedactionService
from app.evidence.retention import RetentionManager
from app.evidence.session_manager import ActiveEvidenceSession, EvidenceSessionManager
from app.evidence.storage_manager import ArtifactStorageManager, EvidenceQuotaExceededError
from app.evidence.timeline import TimelineBuilder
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
from app.schemas.evidence import EvidenceMetricsSchema, EvidenceSessionPolicy
from app.utils.datetime import utc_now

logger = logging.getLogger("ztest.evidence.service")


class EvidenceService:
    """
    Coordinates resilient, redacted, quota-bounded evidence collection across Modules 2-8.

    Invariants:
    - Collection failures NEVER corrupt or flip actual test pass/fail verdicts.
    - Video & trace capture remain disabled unless explicitly enabled by configuration/request.
    - Zero LLM calls are made inside Module 9.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.redactor = RedactionService()
        self.storage = ArtifactStorageManager(settings)
        self.session_manager = EvidenceSessionManager(settings, self.redactor)
        self.screenshots = ScreenshotCollector(settings, self.storage, self.redactor)
        self.videos = VideoCollector(settings, self.storage)
        self.traces = TraceCollector(settings, self.storage)
        self.console = ConsoleCollector(settings, self.redactor)
        self.network = NetworkCollector(settings, self.redactor)
        self.dom = DomSnapshotCollector(settings, self.storage, self.redactor)
        self.correlator = EventCorrelator()
        self.filter = EvidenceFilter()
        self.bundle_builder = EvidenceBundleBuilder(settings, self.storage, self.redactor)
        self.retention = RetentionManager(settings, self.storage)
        self.metrics = EvidenceMetricsCalculator()

    def start_execution_session(
        self,
        *,
        execution_id: str,
        application_id: str,
        owner_id: str,
        dataset_version_id: str | None = None,
        policy_overrides: dict[str, Any] | None = None,
    ) -> tuple[str, EvidenceSessionPolicy]:
        """Initialize DB + runtime evidence session before browser session creation."""
        policy = self.session_manager.resolve_policy(policy_overrides)
        exec_dir = self.storage.execution_dir(application_id=application_id, execution_id=execution_id)
        trace_path = (exec_dir / "traces" / f"trace_{execution_id}.zip") if policy.trace_enabled else None

        with SessionLocal() as db:
            existing = (
                db.query(EvidenceSession)
                .filter(EvidenceSession.execution_id == execution_id)
                .first()
            )
            if existing is not None:
                active = self.session_manager.get(execution_id)
                if active is None:
                    active = ActiveEvidenceSession(
                        evidence_session_id=existing.id,
                        execution_id=execution_id,
                        application_id=application_id,
                        owner_id=owner_id,
                        policy=policy,
                        timeline=TimelineBuilder(self.settings, self.redactor),
                        browser_session_id=existing.browser_session_id,
                        trace_output_path=trace_path,
                        current_storage_bytes=existing.total_storage_bytes,
                        quota_breached=existing.quota_breached,
                    )
                    self.session_manager.register(active)
                return existing.id, policy

            row = EvidenceSession(
                execution_id=execution_id,
                application_id=application_id,
                owner_id=owner_id,
                dataset_version_id=dataset_version_id,
                status="active",
                video_enabled=policy.video_enabled,
                trace_enabled=policy.trace_enabled,
                screenshot_mode=policy.screenshot_mode,
                capture_network_bodies=policy.capture_network_bodies,
                retention_policy="fail_only_video" if not policy.video_retain_on_pass else "standard",
            )
            db.add(row)
            db.commit()
            db.refresh(row)

            active = ActiveEvidenceSession(
                evidence_session_id=row.id,
                execution_id=execution_id,
                application_id=application_id,
                owner_id=owner_id,
                policy=policy,
                timeline=TimelineBuilder(self.settings, self.redactor),
                trace_output_path=trace_path,
            )
            self.session_manager.register(active)
            return row.id, policy

    def bind_browser_session(self, execution_id: str, browser_session_id: str) -> None:
        active = self.session_manager.get(execution_id)
        if active is not None:
            active.browser_session_id = browser_session_id
        with SessionLocal() as db:
            row = (
                db.query(EvidenceSession)
                .filter(EvidenceSession.execution_id == execution_id)
                .first()
            )
            if row is not None:
                row.browser_session_id = browser_session_id
                db.commit()

    def record_timeline_event(
        self,
        *,
        execution_id: str,
        event_type: str,
        summary: str,
        severity: str = "info",
        association_type: str = "direct",
        test_case_id: str | None = None,
        step_order: int | None = None,
        assertion_id: str | None = None,
        healing_attempt_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        active = self.session_manager.get(execution_id)
        if active is None:
            return
        entry = active.timeline.build_entry(
            event_type=event_type,
            summary=summary,
            severity=severity,
            association_type=association_type,
            test_case_id=test_case_id,
            step_order=step_order,
            assertion_id=assertion_id,
            healing_attempt_id=healing_attempt_id,
            metadata=metadata,
        )
        with SessionLocal() as db:
            if len(active.pending_timeline_events) >= self.settings.EVIDENCE_TIMELINE_MAX_EVENTS:
                return
            active.pending_timeline_events.append(entry)
            db.add(
                ExecutionTimelineEvent(
                    evidence_session_id=active.evidence_session_id,
                    execution_id=execution_id,
                    application_id=active.application_id,
                    owner_id=active.owner_id,
                    test_case_id=entry["test_case_id"],
                    step_order=entry["step_order"],
                    assertion_id=entry["assertion_id"],
                    healing_attempt_id=entry["healing_attempt_id"],
                    event_type=entry["event_type"],
                    severity=entry["severity"],
                    summary=entry["summary"],
                    association_type=entry["association_type"],
                    timestamp_utc=entry["timestamp_utc"],
                    monotonic_ns=entry["monotonic_ns"],
                    sequence_id=entry["sequence_id"],
                    metadata_json=entry["metadata_json"],
                )
            )
            db.commit()

    def record_step_boundary(
        self,
        *,
        execution_id: str,
        test_case_id: str,
        step_order: int,
        action: str,
        net_seq_start: int,
        net_seq_end: int,
        console_seq_start: int,
        console_seq_end: int,
    ) -> None:
        active = self.session_manager.get(execution_id)
        if active is None:
            return
        windows = active.step_windows_by_case.setdefault(test_case_id, [])
        windows.append(
            {
                "step_order": step_order,
                "action": action,
                "net_seq_start": net_seq_start,
                "net_seq_end": net_seq_end,
                "console_seq_start": console_seq_start,
                "console_seq_end": console_seq_end,
            }
        )

    def _persist_error(
        self,
        *,
        execution_id: str,
        collector_name: str,
        error_code: str,
        message: str,
        test_case_id: str | None = None,
        step_order: int | None = None,
        non_fatal: bool = True,
    ) -> None:
        active = self.session_manager.get(execution_id)
        if active is None:
            return
        clean_msg, _ = self.redactor.redact_text(message)
        with SessionLocal() as db:
            sess = db.get(EvidenceSession, active.evidence_session_id)
            if sess is not None:
                sess.error_count += 1
                if error_code == "EVIDENCE_QUOTA_EXCEEDED":
                    sess.quota_breached = True
            db.add(
                EvidenceCollectionError(
                    evidence_session_id=active.evidence_session_id,
                    execution_id=execution_id,
                    owner_id=active.owner_id,
                    collector_name=collector_name,
                    test_case_id=test_case_id,
                    step_order=step_order,
                    error_code=error_code,
                    message=clean_msg[:1000],
                    non_fatal=non_fatal,
                )
            )
            db.commit()

    def _persist_artifact(
        self,
        *,
        active: ActiveEvidenceSession,
        desc: CollectedArtifactDescriptor,
        is_failure_related: bool,
    ) -> str | None:
        expires_at = utc_now() + self.retention.default_expiry(is_failure_related=is_failure_related)
        with SessionLocal() as db:
            sess = db.get(EvidenceSession, active.evidence_session_id)
            row = EvidenceArtifact(
                evidence_session_id=active.evidence_session_id,
                execution_id=active.execution_id,
                application_id=active.application_id,
                owner_id=active.owner_id,
                test_case_id=desc.test_case_id,
                step_order=desc.step_order,
                assertion_id=desc.assertion_id,
                healing_attempt_id=desc.healing_attempt_id,
                artifact_type=desc.artifact_type,
                trigger_reason=desc.trigger_reason,
                relative_path=desc.relative_path,
                filename=desc.filename,
                mime_type=desc.mime_type,
                size_bytes=desc.size_bytes,
                sha256_checksum=desc.sha256_checksum,
                redacted=desc.redacted,
                masked=desc.masked,
                sensitivity_level=desc.sensitivity_level,
                retention_status="retained_failure" if is_failure_related else "active",
                expires_at=expires_at,
                metadata_json=desc.metadata,
            )
            db.add(row)
            if sess is not None:
                sess.total_artifacts += 1
                sess.total_storage_bytes += desc.size_bytes
            active.current_storage_bytes += desc.size_bytes
            db.commit()
            return row.id

    async def capture_screenshot_artifact(
        self,
        *,
        browser_adapter: Any,
        browser_session_id: str | None,
        execution_id: str,
        owner_id: str,
        trigger_reason: str,
        screenshot_type: str = "viewport",
        locator: dict[str, Any] | None = None,
        test_case_id: str | None = None,
        step_order: int | None = None,
        assertion_id: str | None = None,
        healing_attempt_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Capture screenshot safely, recording collection/quota errors separately without failing tests."""
        active = self.session_manager.get(execution_id)
        if active is None or not browser_session_id or not active.policy.enabled:
            return None
        if not self.screenshots.should_capture(trigger_reason):
            return None
        try:
            desc = await self.screenshots.capture(
                browser_adapter=browser_adapter,
                browser_session_id=browser_session_id,
                owner_id=owner_id,
                application_id=active.application_id,
                execution_id=execution_id,
                trigger_reason=trigger_reason,
                screenshot_type=screenshot_type,
                locator=locator,
                test_case_id=test_case_id,
                step_order=step_order,
                assertion_id=assertion_id,
                healing_attempt_id=healing_attempt_id,
                current_execution_bytes=active.current_storage_bytes,
            )
            is_fail = trigger_reason in {"action_failure", "assertion_failure", "final_state_failure"}
            art_id = self._persist_artifact(active=active, desc=desc, is_failure_related=is_fail)
            self.record_timeline_event(
                execution_id=execution_id,
                event_type="screenshot_captured",
                summary=f"Captured {screenshot_type} screenshot ({trigger_reason}).",
                severity="info",
                test_case_id=test_case_id,
                step_order=step_order,
                assertion_id=assertion_id,
                healing_attempt_id=healing_attempt_id,
                metadata={"artifact_id": art_id, "filename": desc.filename, "masked": desc.masked},
            )
            return {
                "artifact_id": art_id,
                "screenshot_id": desc.metadata.get("screenshot_id"),
                "filename": desc.filename,
                "screenshot_type": screenshot_type,
                "trigger_reason": trigger_reason,
                "size_bytes": desc.size_bytes,
                "sha256_checksum": desc.sha256_checksum,
                "masked": desc.masked,
            }
        except EvidenceQuotaExceededError as exc:
            active.quota_breached = True
            self._persist_error(
                execution_id=execution_id,
                collector_name="screenshot",
                error_code="EVIDENCE_QUOTA_EXCEEDED",
                message=str(exc),
                test_case_id=test_case_id,
                step_order=step_order,
            )
            return None
        except Exception as exc:
            self._persist_error(
                execution_id=execution_id,
                collector_name="screenshot",
                error_code="SCREENSHOT_CAPTURE_FAILED",
                message=str(exc),
                test_case_id=test_case_id,
                step_order=step_order,
            )
            return None

    async def capture_dom_failure_snapshot(
        self,
        *,
        browser_adapter: Any,
        browser_session_id: str | None,
        execution_id: str,
        owner_id: str,
        test_case_id: str | None = None,
        step_order: int | None = None,
        trigger_reason: str = "dom_failure",
    ) -> dict[str, Any] | None:
        active = self.session_manager.get(execution_id)
        if active is None or not browser_session_id or not active.policy.enabled:
            return None
        try:
            snap, art_desc = await self.dom.capture_snapshot(
                browser_adapter=browser_adapter,
                browser_session_id=browser_session_id,
                owner_id=owner_id,
                application_id=active.application_id,
                execution_id=execution_id,
                test_case_id=test_case_id,
                step_order=step_order,
                trigger_reason=trigger_reason,
                current_execution_bytes=active.current_storage_bytes,
            )
            art_id = (
                self._persist_artifact(active=active, desc=art_desc, is_failure_related=True)
                if art_desc
                else None
            )
            with SessionLocal() as db:
                db.add(
                    EvidenceRecord(
                        evidence_session_id=active.evidence_session_id,
                        execution_id=execution_id,
                        application_id=active.application_id,
                        owner_id=owner_id,
                        test_case_id=test_case_id,
                        step_order=step_order,
                        record_type="dom_snapshot",
                        redaction_applied=True,
                        redaction_note="Sensitive values, hidden secrets, and raw HTML excluded.",
                        summary_json={
                            "artifact_id": art_id,
                            "url": snap.get("url"),
                            "title": snap.get("title"),
                            "element_count": snap.get("element_count"),
                            "truncated": snap.get("truncated"),
                            "headings": snap.get("headings", [])[:5],
                        },
                    )
                )
                db.commit()
            self.record_timeline_event(
                execution_id=execution_id,
                event_type="dom_snapshot_captured",
                summary=f"Captured compact DOM snapshot ({trigger_reason}).",
                severity="info",
                test_case_id=test_case_id,
                step_order=step_order,
                metadata={"artifact_id": art_id, "url": snap.get("url")},
            )
            return {"artifact_id": art_id, "url": snap.get("url"), "element_count": snap.get("element_count")}
        except EvidenceQuotaExceededError as exc:
            active.quota_breached = True
            self._persist_error(
                execution_id=execution_id,
                collector_name="dom_snapshot",
                error_code="EVIDENCE_QUOTA_EXCEEDED",
                message=str(exc),
                test_case_id=test_case_id,
                step_order=step_order,
            )
            return None
        except Exception as exc:
            self._persist_error(
                execution_id=execution_id,
                collector_name="dom_snapshot",
                error_code="DOM_SNAPSHOT_FAILED",
                message=str(exc),
                test_case_id=test_case_id,
                step_order=step_order,
            )
            return None

    def flush_case_telemetry(
        self,
        *,
        execution_id: str,
        test_case_id: str,
        raw_network_events: list[dict[str, Any]],
        raw_console_events: list[dict[str, Any]],
        assertions: list[dict[str, Any]] | None = None,
        planned_assertions: list[dict[str, Any]] | None = None,
        contradictory_evidence: list[str] | None = None,
    ) -> dict[str, Any]:
        """Correlate, filter (preserving contradictory evidence), and persist case telemetry cleanly."""
        active = self.session_manager.get(execution_id)
        if active is None:
            return {}

        exp_err_pairs: set[tuple[str, int]] = set()
        contra_eps: set[str] = set()
        failed_assert_ids = {
            str(a.get("assertion_id") or "")
            for a in (assertions or [])
            if a.get("status") == "failed"
        }
        for a in list(assertions or []) + list(planned_assertions or []):
            ep = str(a.get("expected_endpoint") or "")
            st = a.get("expected_status")
            if st is None and isinstance(a.get("expected_value"), int):
                st = a.get("expected_value")
            if ep and isinstance(st, int) and st >= 400:
                exp_err_pairs.add((ep, st))
            a_id = str(a.get("assertion_id") or a.get("id") or "")
            if ep and (a.get("status") == "failed" or (a_id and a_id in failed_assert_ids)):
                contra_eps.add(ep)

        net_items = self.network.collect_since(
            raw_network_events,
            since_seq=active.last_net_seq,
            expected_error_endpoints=exp_err_pairs,
        )
        con_items = self.console.collect_since(
            raw_console_events,
            since_seq=active.last_console_seq,
        )
        if net_items:
            active.last_net_seq = max(int(e.get("sequence_id") or 0) for e in net_items)
        if con_items:
            active.last_console_seq = max(int(c.get("sequence_id") or 0) for c in con_items)

        step_windows = active.step_windows_by_case.get(test_case_id, [])
        corr_net, net_links = self.correlator.correlate_network_events_to_steps(
            network_events=net_items,
            step_windows=step_windows,
            test_case_id=test_case_id,
        )
        corr_con, con_links = self.correlator.correlate_console_events_to_steps(
            console_events=con_items,
            step_windows=step_windows,
            test_case_id=test_case_id,
        )
        filtered_net, net_filter_dec = self.filter.filter_network_events(
            corr_net,
            exclude_background_polling=False,  # Persist all collected metadata while tagging polling
            contradictory_endpoints=contra_eps,
        )

        with SessionLocal() as db:
            for item in filtered_net:
                db.add(
                    CollectedNetworkEvent(
                        evidence_session_id=active.evidence_session_id,
                        execution_id=execution_id,
                        application_id=active.application_id,
                        owner_id=active.owner_id,
                        test_case_id=test_case_id,
                        step_order=item.get("step_order"),
                        request_id=item.get("request_id"),
                        method=item["method"],
                        sanitised_url=item["sanitised_url"],
                        endpoint_path=item["endpoint_path"],
                        resource_type=item["resource_type"],
                        status_code=item.get("status_code"),
                        status_category=item["status_category"],
                        expected_error=bool(item.get("expected_error", False)),
                        is_background_polling=bool(item.get("is_background_polling", False)),
                        redirect_from_url=item.get("redirect_from_url"),
                        redirect_to_url=item.get("redirect_to_url"),
                        page_url=item.get("page_url"),
                        duration_ms=item.get("duration_ms"),
                        failure_reason=item.get("failure_reason"),
                        response_body_preview=item.get("response_body_preview"),
                        sequence_id=item.get("sequence_id"),
                    )
                )
            for item in corr_con:
                db.add(
                    CollectedConsoleEvent(
                        evidence_session_id=active.evidence_session_id,
                        execution_id=execution_id,
                        application_id=active.application_id,
                        owner_id=active.owner_id,
                        test_case_id=test_case_id,
                        step_order=item.get("step_order"),
                        event_type=item["event_type"],
                        message=item["message"],
                        source=item.get("source"),
                        line_number=item.get("line_number"),
                        page_url=item.get("page_url"),
                        occurrence_count=int(item.get("occurrence_count") or 1),
                        sequence_id=item.get("sequence_id"),
                    )
                )
            for link in net_links + con_links:
                db.add(
                    EvidenceCorrelationLink(
                        evidence_session_id=active.evidence_session_id,
                        execution_id=execution_id,
                        owner_id=active.owner_id,
                        source_kind=link["source_kind"],
                        source_id=link["source_id"],
                        target_kind=link["target_kind"],
                        target_id=link["target_id"],
                        correlation_type=link["correlation_type"],
                        confidence_label=link["confidence_label"],
                        reason=link["reason"],
                    )
                )
            db.add(
                EvidenceRecord(
                    evidence_session_id=active.evidence_session_id,
                    execution_id=execution_id,
                    application_id=active.application_id,
                    owner_id=active.owner_id,
                    test_case_id=test_case_id,
                    record_type="filter_decision",
                    redaction_applied=True,
                    summary_json=net_filter_dec.model_dump(mode="json"),
                )
            )
            if contradictory_evidence:
                db.add(
                    EvidenceRecord(
                        evidence_session_id=active.evidence_session_id,
                        execution_id=execution_id,
                        application_id=active.application_id,
                        owner_id=active.owner_id,
                        test_case_id=test_case_id,
                        record_type="assertion_evidence",
                        redaction_applied=True,
                        summary_json={
                            "contradictory_evidence": list(contradictory_evidence),
                            "failed_assertions": [
                                a for a in (assertions or []) if a.get("status") != "passed"
                            ],
                        },
                    )
                )
            db.commit()

        for item in filtered_net:
            if item["status_category"] in {"unexpected_http_error", "transport_failure", "incomplete"}:
                self.record_timeline_event(
                    execution_id=execution_id,
                    event_type="network_error_observed",
                    summary=f"{item['method']} {item['endpoint_path']} -> {item['status_code'] or item['status_category']}",
                    severity="warning" if item["status_category"] == "unexpected_http_error" else "error",
                    association_type="direct" if item.get("step_order") else "unassigned",
                    test_case_id=test_case_id,
                    step_order=item.get("step_order"),
                    metadata={"status_category": item["status_category"], "request_id": item.get("request_id")},
                )
        for item in corr_con:
            if item["event_type"] in {"pageerror", "console_error"}:
                self.record_timeline_event(
                    execution_id=execution_id,
                    event_type="console_warning_or_error",
                    summary=f"{item['event_type']}: {item['message'][:200]}",
                    severity="error",
                    association_type="direct" if item.get("step_order") else "unassigned",
                    test_case_id=test_case_id,
                    step_order=item.get("step_order"),
                    metadata={"occurrence_count": item.get("occurrence_count", 1)},
                )
        return {
            "network_persisted": len(filtered_net),
            "console_persisted": len(corr_con),
            "correlation_links": len(net_links) + len(con_links),
        }

    def finalize_execution_session(
        self,
        *,
        execution_id: str,
        final_status: str,
        has_failures: bool,
        trace_path: Path | None = None,
        video_path: Path | None = None,
        remaining_network_events: list[dict[str, Any]] | None = None,
        remaining_console_events: list[dict[str, Any]] | None = None,
        browser_errors: list[str] | None = None,
    ) -> None:
        """Finalize trace/video artifacts, flush incomplete telemetry, build execution bundle, and mark status."""
        active = self.session_manager.get(execution_id)
        if active is None:
            return

        for msg in browser_errors or []:
            self._persist_error(
                execution_id=execution_id,
                collector_name="browser_lifecycle",
                error_code="BROWSER_TEARDOWN_WARNING",
                message=msg,
            )

        if remaining_network_events or remaining_console_events:
            self.flush_case_telemetry(
                execution_id=execution_id,
                test_case_id="execution_teardown",
                raw_network_events=remaining_network_events or [],
                raw_console_events=remaining_console_events or [],
            )

        try:
            trace_desc = self.traces.handle_finalized_trace(
                trace_path=trace_path or active.trace_output_path,
                application_id=active.application_id,
                execution_id=execution_id,
                current_execution_bytes=active.current_storage_bytes,
            )
            if trace_desc is not None:
                self._persist_artifact(active=active, desc=trace_desc, is_failure_related=True)
        except EvidenceQuotaExceededError as exc:
            active.quota_breached = True
            self._persist_error(
                execution_id=execution_id,
                collector_name="trace",
                error_code="EVIDENCE_QUOTA_EXCEEDED",
                message=str(exc),
            )
        except Exception as exc:
            self._persist_error(
                execution_id=execution_id,
                collector_name="trace",
                error_code="TRACE_STORE_FAILED",
                message=str(exc),
            )

        try:
            video_desc, reclaimed_bytes = self.videos.handle_finalized_video(
                video_path=video_path,
                application_id=active.application_id,
                execution_id=execution_id,
                has_failures=has_failures,
                current_execution_bytes=active.current_storage_bytes,
            )
            if video_desc is not None:
                self._persist_artifact(active=active, desc=video_desc, is_failure_related=has_failures)
            elif reclaimed_bytes > 0:
                with SessionLocal() as db:
                    db.add(
                        EvidenceRetentionRecord(
                            evidence_session_id=active.evidence_session_id,
                            execution_id=execution_id,
                            owner_id=active.owner_id,
                            policy_action="cleanup_passed_video",
                            artifact_type="video",
                            bytes_reclaimed=reclaimed_bytes,
                            status="applied",
                            reason="Passed-execution video removed immediately per fail-only retention.",
                        )
                    )
                    db.commit()
        except EvidenceQuotaExceededError as exc:
            active.quota_breached = True
            self._persist_error(
                execution_id=execution_id,
                collector_name="video",
                error_code="EVIDENCE_QUOTA_EXCEEDED",
                message=str(exc),
            )
        except Exception as exc:
            self._persist_error(
                execution_id=execution_id,
                collector_name="video",
                error_code="VIDEO_STORE_FAILED",
                message=str(exc),
            )

        self.record_timeline_event(
            execution_id=execution_id,
            event_type="browser_resources_released",
            summary=f"Execution evidence finalized with terminal status '{final_status}'.",
            severity="info" if final_status == "completed" else "warning",
        )

        with SessionLocal() as db:
            sess = db.get(EvidenceSession, active.evidence_session_id)
            if sess is not None:
                if final_status == "cancelled":
                    sess.status = "cancelled"
                elif sess.quota_breached or sess.error_count > 0:
                    sess.status = "partial"
                elif final_status in {"failed", "interrupted"}:
                    sess.status = "partial" if sess.total_artifacts == 0 else "completed"
                else:
                    sess.status = "completed"
                sess.completed_at = utc_now()
                try:
                    self.bundle_builder.build_bundle(
                        db,
                        session_row=sess,
                        include_restricted=False,
                        export_zip=False,
                    )
                except Exception as exc:
                    logger.warning("Auto-bundle manifest build failed", extra={"error": str(exc)})
                db.commit()

        self.session_manager.unregister(execution_id)

    def build_and_store_bundle(
        self,
        db: Session,
        *,
        execution_id: str,
        owner_id: str,
        test_case_id: str | None = None,
        include_restricted: bool = False,
        export_zip: bool = True,
    ) -> EvidenceBundleRecord:
        sess = (
            db.query(EvidenceSession)
            .filter(EvidenceSession.execution_id == execution_id, EvidenceSession.owner_id == owner_id)
            .first()
        )
        if sess is None:
            raise ValueError(f"Evidence session for execution '{execution_id}' not found.")
        return self.bundle_builder.build_bundle(
            db,
            session_row=sess,
            test_case_id=test_case_id,
            include_restricted=include_restricted,
            export_zip=export_zip,
        )

    def run_retention(
        self,
        db: Session,
        *,
        owner_id: str,
        execution_id: str | None = None,
        extra_active_ids: set[str] | None = None,
        dry_run: bool = False,
        purge_passed_videos: bool = True,
        purge_expired: bool = True,
    ) -> list[EvidenceRetentionRecord]:
        active_ids = self.session_manager.active_execution_ids() | set(extra_active_ids or ())
        return self.retention.apply_retention(
            db,
            owner_id=owner_id,
            execution_id=execution_id,
            active_execution_ids=active_ids,
            dry_run=dry_run,
            purge_passed_videos=purge_passed_videos,
            purge_expired=purge_expired,
        )

    def compute_metrics(
        self,
        db: Session,
        *,
        owner_id: str,
        execution_id: str | None = None,
    ) -> EvidenceMetricsSchema:
        return self.metrics.compute(db, owner_id=owner_id, execution_id=execution_id)
