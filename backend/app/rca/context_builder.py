"""Compact, redacted failure context builder consuming Module 5-9 execution and evidence records."""

import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.evidence.redaction import RedactionService
from app.models.evidence import (
    CollectedConsoleEvent,
    CollectedNetworkEvent,
    EvidenceArtifact,
    EvidenceCollectionError,
    EvidenceRecord,
    EvidenceSession,
    ExecutionTimelineEvent,
)
from app.models.execution import (
    FailureClassification,
    TestAssertionExecution,
    TestCaseExecution,
    TestExecution,
    TestStepExecution,
)
from app.models.healing import HealingAttempt
from app.models.planning import TestCase, TestPlan, TestPlanVersion
from app.schemas.rca import FailureContextSchema, RCAEvidenceItemSchema


class FailureContextBuilder:
    """
    Constructs a bounded, strictly redacted FailureContextSchema from persisted Module 5-9 state.

    Guarantees:
    - Excludes videos, Playwright trace ZIPs, raw HTML, cookies, Authorization headers, and secrets.
    - Separates expected negative HTTP errors (e.g., 400/401/403/422) from unexpected HTTP errors.
    - Filters unrelated background polling and info/log console messages while preserving contradictions.
    """

    def __init__(self, settings: Settings, redactor: RedactionService | None = None) -> None:
        self.settings = settings
        self.redactor = redactor or RedactionService()

    def build(
        self,
        db: Session,
        *,
        execution_id: str,
        test_case_id: str,
        owner_id: str,
        application_version: str | None = None,
    ) -> FailureContextSchema:
        exec_row = db.get(TestExecution, execution_id)
        if exec_row is None:
            raise ValueError(f"Execution '{execution_id}' not found.")
        if exec_row.owner_id != owner_id:
            raise PermissionError(f"Owner '{owner_id}' is not authorised for execution '{execution_id}'.")

        case_row = (
            db.query(TestCaseExecution)
            .filter(
                TestCaseExecution.execution_id == execution_id,
                TestCaseExecution.test_case_id == test_case_id,
            )
            .first()
        )
        if case_row is None:
            raise ValueError(f"TestCaseExecution '{test_case_id}' not found in execution '{execution_id}'.")

        # Load test case definition & approved business requirement references from Module 4 snapshot
        base_tc_id = test_case_id.split("__row_", 1)[0]
        plan_ver = db.get(TestPlanVersion, exec_row.approved_version_id)
        plan_row = db.get(TestPlan, exec_row.test_plan_id)
        planned_tc: dict[str, Any] = {}
        if plan_ver and isinstance(plan_ver.snapshot_json, dict):
            for c in plan_ver.snapshot_json.get("test_cases") or []:
                if str(c.get("id")) == base_tc_id or str(c.get("id")) == test_case_id:
                    planned_tc = dict(c)
                    break

        orm_tc = db.get(TestCase, base_tc_id)
        objective = str(
            planned_tc.get("description")
            or (orm_tc.description if orm_tc else "")
            or case_row.title
        )
        req_refs = [
            str(r)
            for r in (
                planned_tc.get("requirement_ids")
                or (orm_tc.requirement_ids_json if orm_tc else [])
                or []
            )
        ]
        if not req_refs and plan_row and plan_row.requirements_text:
            req_refs = [self.redactor.redact_text(plan_row.requirements_text)[0][:180]]
        priority_val = str(
            planned_tc.get("priority") or (orm_tc.priority if orm_tc else "medium") or "medium"
        )
        expected_summary = "; ".join(
            str(x) for x in (planned_tc.get("expected_results") or [])[:4]
        )

        step_rows = (
            db.query(TestStepExecution)
            .filter(
                TestStepExecution.execution_id == execution_id,
                TestStepExecution.test_case_id == test_case_id,
            )
            .order_by(TestStepExecution.step_order.asc())
            .all()
        )
        assert_rows = (
            db.query(TestAssertionExecution)
            .filter(
                TestAssertionExecution.execution_id == execution_id,
                TestAssertionExecution.test_case_id == test_case_id,
            )
            .all()
        )
        fail_cls_rows = (
            db.query(FailureClassification)
            .filter(
                FailureClassification.execution_id == execution_id,
                FailureClassification.test_case_execution_id == case_row.id,
            )
            .order_by(FailureClassification.created_at.desc())
            .all()
        )
        heal_rows = (
            db.query(HealingAttempt)
            .filter(
                HealingAttempt.execution_id == execution_id,
                HealingAttempt.test_case_id == test_case_id,
            )
            .order_by(HealingAttempt.created_at.asc())
            .all()
        )

        ev_session = (
            db.query(EvidenceSession)
            .filter(EvidenceSession.execution_id == execution_id)
            .first()
        )
        net_rows = (
            db.query(CollectedNetworkEvent)
            .filter(
                CollectedNetworkEvent.execution_id == execution_id,
                CollectedNetworkEvent.test_case_id == test_case_id,
            )
            .order_by(CollectedNetworkEvent.sequence_id.asc())
            .all()
        )
        con_rows = (
            db.query(CollectedConsoleEvent)
            .filter(
                CollectedConsoleEvent.execution_id == execution_id,
                CollectedConsoleEvent.test_case_id == test_case_id,
            )
            .order_by(CollectedConsoleEvent.sequence_id.asc())
            .all()
        )
        art_rows = (
            db.query(EvidenceArtifact)
            .filter(
                EvidenceArtifact.execution_id == execution_id,
                EvidenceArtifact.retention_status != "deleted",
            )
            .all()
        )
        rec_rows = (
            db.query(EvidenceRecord)
            .filter(
                EvidenceRecord.execution_id == execution_id,
                EvidenceRecord.test_case_id == test_case_id,
            )
            .order_by(EvidenceRecord.created_at.asc())
            .all()
        )
        tl_rows = (
            db.query(ExecutionTimelineEvent)
            .filter(
                ExecutionTimelineEvent.execution_id == execution_id,
                ExecutionTimelineEvent.test_case_id == test_case_id,
            )
            .order_by(ExecutionTimelineEvent.sequence_id.asc())
            .all()
        )
        err_rows = (
            db.query(EvidenceCollectionError)
            .filter(EvidenceCollectionError.execution_id == execution_id)
            .all()
        )

        evidence_items: dict[str, RCAEvidenceItemSchema] = {}
        planned_assert_by_id = {
            str(a.get("id")): a for a in (planned_tc.get("assertions") or []) if a.get("id")
        }

        # Steps & failed steps
        failed_steps: list[dict[str, Any]] = []
        failed_step_orders: set[int] = set()
        for s in step_rows:
            step_eid = f"step_{s.id}"
            clean_params, _ = self.redactor.redact_payload(s.sanitised_parameters_json or {})
            clean_err, _ = self.redactor.redact_text(s.error_message)
            step_dict = {
                "evidence_id": step_eid,
                "step_order": s.step_order,
                "action": s.action,
                "status": s.status,
                "error_code": s.error_code,
                "error_message": clean_err or None,
                "parameters": clean_params,
                "duration_ms": s.duration_ms,
            }
            evidence_items[step_eid] = RCAEvidenceItemSchema(
                evidence_id=step_eid,
                evidence_kind="step",
                summary=f"Step {s.step_order} ({s.action}) -> {s.status}"
                + (f": {clean_err[:160]}" if clean_err else ""),
                timestamp=s.executed_at.isoformat() if s.executed_at else None,
                attributes={
                    "step_order": s.step_order,
                    "action": s.action,
                    "status": s.status,
                    "error_code": s.error_code,
                    "failure_category": (
                        fail_cls_rows[0].category if fail_cls_rows else None
                    ),
                },
            )
            if s.status != "success":
                failed_steps.append(step_dict)
                failed_step_orders.add(s.step_order)

        # Attach Module 5 FailureClassification info if no step failed explicitly
        for fc in fail_cls_rows:
            fc_eid = f"fcls_{fc.id}"
            clean_fc_msg, _ = self.redactor.redact_text(fc.message)
            evidence_items[fc_eid] = RCAEvidenceItemSchema(
                evidence_id=fc_eid,
                evidence_kind="step",
                summary=f"Execution failure category '{fc.category}': {clean_fc_msg[:180]}",
                attributes={
                    "failure_category": fc.category,
                    "is_application_defect": fc.is_application_defect,
                    "recoverable": fc.recoverable,
                    "step_order": fc.step_order,
                },
            )
            if fc.step_order is not None and fc.step_order not in failed_step_orders:
                failed_step_orders.add(fc.step_order)
                failed_steps.append(
                    {
                        "evidence_id": fc_eid,
                        "step_order": fc.step_order,
                        "action": str((fc.details_json or {}).get("action") or "unknown"),
                        "status": "failed",
                        "error_code": (fc.details_json or {}).get("error_code"),
                        "error_message": clean_fc_msg,
                        "failure_category": fc.category,
                    }
                )

        # Failed assertions & expected vs actual behaviours
        failed_assertions: list[dict[str, Any]] = []
        expected_parts: list[str] = []
        actual_parts: list[str] = []
        for a in assert_rows:
            a_eid = f"assert_{a.id}"
            planned_meta = planned_assert_by_id.get(a.assertion_id, {})
            exp_clean, _ = self.redactor.redact_payload(a.expected_value_json)
            act_clean, _ = self.redactor.redact_payload(a.actual_value_json)
            reason_clean, _ = self.redactor.redact_text(a.failure_reason)
            a_dict = {
                "evidence_id": a_eid,
                "assertion_id": a.assertion_id,
                "assertion_type": a.assertion_type,
                "status": a.status,
                "critical": a.critical,
                "expected_value": exp_clean,
                "actual_value": act_clean,
                "failure_reason": reason_clean or None,
                "validation_layer": a.validation_layer,
                "expected_endpoint": planned_meta.get("expected_endpoint"),
                "expected_status": planned_meta.get("expected_status"),
                "expected_method": planned_meta.get("expected_method"),
            }
            evidence_items[a_eid] = RCAEvidenceItemSchema(
                evidence_id=a_eid,
                evidence_kind="assertion",
                summary=f"Assertion {a.assertion_type} -> {a.status} (expected={exp_clean}, actual={act_clean})",
                timestamp=a.created_at.isoformat() if a.created_at else None,
                attributes={
                    "assertion_type": a.assertion_type,
                    "status": a.status,
                    "expected_value": exp_clean,
                    "actual_value": act_clean,
                    "expected_endpoint": planned_meta.get("expected_endpoint"),
                    "expected_status": planned_meta.get("expected_status"),
                    "validation_layer": a.validation_layer,
                },
            )
            if a.status in {"failed", "error", "inconclusive", "unsupported"}:
                failed_assertions.append(a_dict)
                expected_parts.append(f"{a.assertion_type} expected {exp_clean}")
                actual_parts.append(f"observed {act_clean} ({reason_clean or a.status})")

        # Module 9 network events (filtering unrelated background polling unless error)
        relevant_net: list[dict[str, Any]] = []
        expected_http_errors: list[dict[str, Any]] = []
        polling_filtered = 0
        for n in net_rows:
            if n.is_background_polling and n.status_category in {"success", "redirect"}:
                polling_filtered += 1
                continue
            n_eid = f"net_{n.id}"
            clean_url, _ = self.redactor.redact_url(n.sanitised_url)
            clean_reason, _ = self.redactor.redact_text(n.failure_reason)
            n_dict = {
                "evidence_id": n_eid,
                "request_id": n.request_id,
                "step_order": n.step_order,
                "method": n.method,
                "sanitised_url": clean_url,
                "endpoint_path": n.endpoint_path,
                "resource_type": n.resource_type,
                "status_code": n.status_code,
                "status_category": n.status_category,
                "expected_error": n.expected_error,
                "duration_ms": n.duration_ms,
                "failure_reason": clean_reason or None,
            }
            evidence_items[n_eid] = RCAEvidenceItemSchema(
                evidence_id=n_eid,
                evidence_kind="network_event",
                summary=f"{n.method} {n.endpoint_path} -> {n.status_code or n.status_category}",
                timestamp=n.timestamp.isoformat() if n.timestamp else None,
                attributes={
                    "method": n.method,
                    "endpoint_path": n.endpoint_path,
                    "status_code": n.status_code,
                    "status_category": n.status_category,
                    "expected_error": n.expected_error,
                    "duration_ms": n.duration_ms,
                    "step_order": n.step_order,
                },
            )
            if n.status_category == "expected_http_error" or n.expected_error:
                expected_http_errors.append(n_dict)
            else:
                relevant_net.append(n_dict)

        # Console events: exclude harmless info/log noise unless failing error
        relevant_con: list[dict[str, Any]] = []
        unrelated_con = 0
        for c in con_rows:
            if c.event_type in {"console_log", "console_info"}:
                unrelated_con += 1
                continue
            # Treat warnings outside failed step boundaries with zero JS assertion as lower noise if benign
            clean_msg, _ = self.redactor.redact_text(c.message)
            clean_src, _ = self.redactor.redact_url(c.source)
            c_eid = f"con_{c.id}"
            in_failed_step = c.step_order is None or c.step_order in failed_step_orders
            if c.event_type == "console_warning" and not in_failed_step:
                unrelated_con += 1
                continue
            evidence_items[c_eid] = RCAEvidenceItemSchema(
                evidence_id=c_eid,
                evidence_kind="console_event",
                summary=f"{c.event_type}: {clean_msg[:180]}",
                timestamp=c.last_seen_at.isoformat() if c.last_seen_at else None,
                attributes={
                    "event_type": c.event_type,
                    "source": clean_src or None,
                    "occurrence_count": c.occurrence_count,
                    "step_order": c.step_order,
                },
            )
            relevant_con.append(
                {
                    "evidence_id": c_eid,
                    "event_type": c.event_type,
                    "message": clean_msg[:500],
                    "source": clean_src or None,
                    "occurrence_count": c.occurrence_count,
                    "step_order": c.step_order,
                }
            )

        # DOM observations & artifacts (excluding restricted video/trace payloads!)
        relevant_dom: list[dict[str, Any]] = []
        for r in rec_rows:
            if r.record_type == "dom_snapshot":
                rec_eid = f"dom_{r.id}"
                clean_sum, _ = self.redactor.redact_payload(r.summary_json or {})
                evidence_items[rec_eid] = RCAEvidenceItemSchema(
                    evidence_id=rec_eid,
                    evidence_kind="dom_snapshot",
                    summary=f"DOM snapshot at step {r.step_order} (url={clean_sum.get('url')})",
                    timestamp=r.created_at.isoformat() if r.created_at else None,
                    attributes={"url": clean_sum.get("url"), "step_order": r.step_order},
                )
                relevant_dom.append({"evidence_id": rec_eid, "step_order": r.step_order, **clean_sum})

        for art in art_rows:
            if art.sensitivity_level == "restricted":
                continue  # Never send restricted artifacts (video/trace) to external LLMs
            if art.test_case_id not in {test_case_id, None}:
                continue
            if art.artifact_type == "bundle_zip":
                continue
            art_eid = f"art_{art.id}"
            evidence_items[art_eid] = RCAEvidenceItemSchema(
                evidence_id=art_eid,
                evidence_kind="artifact",
                summary=f"{art.artifact_type} ({art.trigger_reason}): {art.filename}",
                timestamp=art.created_at.isoformat() if art.created_at else None,
                attributes={
                    "artifact_type": art.artifact_type,
                    "trigger_reason": art.trigger_reason,
                    "masked": art.masked,
                },
            )

        # Self-healing history
        healing_list: list[dict[str, Any]] = []
        for h in heal_rows:
            h_eid = f"heal_{h.id}"
            evidence_items[h_eid] = RCAEvidenceItemSchema(
                evidence_id=h_eid,
                evidence_kind="healing_attempt",
                summary=f"Healing {h.healing_level}/{h.strategy_name} step {h.step_order} -> {h.status} ({h.verification_status})",
                timestamp=h.created_at.isoformat() if h.created_at else None,
                attributes={
                    "failure_category": h.failure_category,
                    "status": h.status,
                    "verification_status": h.verification_status,
                    "confidence_score": h.confidence_score,
                },
            )
            healing_list.append(
                {
                    "evidence_id": h_eid,
                    "step_order": h.step_order,
                    "failure_category": h.failure_category,
                    "strategy_name": h.strategy_name,
                    "status": h.status,
                    "verification_status": h.verification_status,
                    "confidence_score": h.confidence_score,
                }
            )

        # Chronological timeline excerpt
        relevant_tl: list[dict[str, Any]] = []
        for t in tl_rows[-25:]:
            t_eid = f"tl_{t.id}"
            clean_t, _ = self.redactor.redact_text(t.summary)
            evidence_items[t_eid] = RCAEvidenceItemSchema(
                evidence_id=t_eid,
                evidence_kind="timeline_event",
                summary=f"[{t.severity}] {t.event_type}: {clean_t[:160]}",
                timestamp=t.timestamp_utc.isoformat() if t.timestamp_utc else None,
                attributes={"event_type": t.event_type, "severity": t.severity, "step_order": t.step_order},
            )
            relevant_tl.append(
                {
                    "evidence_id": t_eid,
                    "sequence_id": t.sequence_id,
                    "event_type": t.event_type,
                    "severity": t.severity,
                    "step_order": t.step_order,
                    "summary": clean_t[:220],
                }
            )

        contradictory = list((case_row.metrics_json or {}).get("contradictory_evidence") or [])
        passed_ui_asserts = [
            a for a in assert_rows
            if a.status == "passed" and (a.validation_layer == "ui" or a.assertion_type in {"text_visible", "element_visible"})
        ]
        unexpected_net_errs = [
            n for n in relevant_net if n.get("status_category") in {"unexpected_http_error", "transport_failure"}
        ]
        if passed_ui_asserts and unexpected_net_errs and not contradictory:
            contradictory.append(
                f"Contradictory evidence: UI assertion(s) passed ({passed_ui_asserts[0].assertion_type}) while unexpected network error(s) occurred ({unexpected_net_errs[0].get('endpoint_path')} -> {unexpected_net_errs[0].get('status_code') or unexpected_net_errs[0].get('status_category')})."
            )
        missing_evidence: list[str] = []
        known_limitations: list[str] = [
            "Backend application logs, source code internals, and direct database rows were not directly accessible during black-box browser execution."
        ]
        if ev_session is None:
            missing_evidence.append("No Module 9 EvidenceSession was active during execution.")
        elif ev_session.status in {"partial", "failed", "cancelled"} or ev_session.quota_breached:
            missing_evidence.append(f"Evidence session ended with status='{ev_session.status}' (quota_breached={ev_session.quota_breached}).")
        if err_rows:
            missing_evidence.append(f"{len(err_rows)} non-fatal evidence collection error(s) occurred.")
        if not relevant_dom and case_row.outcome in {"failed", "automation_error"}:
            missing_evidence.append("No DOM failure snapshot was captured for this failure.")
        if not relevant_net and not expected_http_errors and not relevant_con and not failed_assertions and not failed_steps:
            missing_evidence.append("No failing assertions, failing steps, network errors, or JS console errors were recorded.")

        if not expected_parts:
            expected_parts.append(expected_summary or f"Test case '{case_row.title}' completes cleanly.")
        if not actual_parts:
            actual_parts.append(
                self.redactor.redact_text(case_row.error_message)[0]
                or f"Execution finished with outcome '{case_row.outcome}'."
            )

        ctx = FailureContextSchema(
            application_id=exec_row.application_id,
            application_version=application_version,
            environment=self.settings.APP_ENV,
            execution_id=execution_id,
            test_case_id=test_case_id,
            test_case_title=case_row.title,
            dataset_version_id=case_row.dataset_version_id or exec_row.dataset_version_id,
            original_test_outcome=case_row.outcome,
            original_test_objective=self.redactor.redact_text(objective)[0][:500],
            approved_requirement_refs=req_refs[:10],
            approved_business_importance=priority_val,
            failed_steps=failed_steps[:15],
            failed_assertions=failed_assertions[:20],
            expected_result="; ".join(expected_parts)[:800],
            actual_observed_result="; ".join(actual_parts)[:800],
            relevant_network_events=relevant_net[:30],
            expected_http_errors=expected_http_errors[:15],
            relevant_console_errors=relevant_con[:25],
            unrelated_console_count=unrelated_con,
            background_polling_filtered_count=polling_filtered,
            relevant_dom_observations=relevant_dom[:8],
            relevant_timeline=relevant_tl[:25],
            healing_attempts=healing_list[:10],
            contradictory_evidence=[self.redactor.redact_text(c)[0] for c in contradictory][:15],
            evidence_items=evidence_items,
            valid_evidence_ids=sorted(evidence_items.keys()),
            missing_evidence=missing_evidence,
            known_limitations=known_limitations,
        )
        return self._enforce_context_size(ctx)

    def _enforce_context_size(self, ctx: FailureContextSchema) -> FailureContextSchema:
        cap = self.settings.RCA_MAX_CONTEXT_CHARS
        truncated = False

        def _serialised_len(c: FailureContextSchema) -> int:
            return len(
                json.dumps(
                    c.model_dump(exclude={"evidence_items", "context_fingerprint", "context_char_count"}),
                    default=str,
                )
            )

        # Iteratively trim lower-priority arrays first while preserving failed assertions/steps/contradictions
        while _serialised_len(ctx) > cap:
            truncated = True
            if len(ctx.relevant_timeline) > 5:
                ctx.relevant_timeline = ctx.relevant_timeline[-5:]
            elif len(ctx.relevant_dom_observations) > 2:
                ctx.relevant_dom_observations = ctx.relevant_dom_observations[:2]
            elif len(ctx.relevant_network_events) > 10:
                # Keep errors first when trimming network list
                errs = [n for n in ctx.relevant_network_events if n.get("status_category") != "success"]
                ok = [n for n in ctx.relevant_network_events if n.get("status_category") == "success"]
                ctx.relevant_network_events = (errs + ok)[:10]
            elif len(ctx.relevant_console_errors) > 10:
                ctx.relevant_console_errors = ctx.relevant_console_errors[:10]
            elif len(ctx.relevant_timeline) > 0:
                ctx.relevant_timeline = []
            elif len(ctx.relevant_dom_observations) > 0:
                ctx.relevant_dom_observations = []
            else:
                break

        ctx.truncated = truncated
        char_len = _serialised_len(ctx)
        ctx.context_char_count = char_len

        fp_basis = {
            "application_id": ctx.application_id,
            "environment": ctx.environment,
            "application_version": ctx.application_version,
            "outcome": ctx.original_test_outcome,
            "failed_steps": [(s.get("step_order"), s.get("action"), s.get("error_code")) for s in ctx.failed_steps],
            "failed_assertions": [(a.get("assertion_type"), a.get("expected_value"), a.get("actual_value")) for a in ctx.failed_assertions],
            "network_errors": [
                (n.get("method"), n.get("endpoint_path"), n.get("status_code"), n.get("status_category"))
                for n in ctx.relevant_network_events
                if n.get("status_category") != "success"
            ],
            "console_errors": [
                (c.get("event_type"), c.get("message")[:120]) for c in ctx.relevant_console_errors
            ],
            "contradictions": ctx.contradictory_evidence,
        }
        ctx.context_fingerprint = hashlib.sha256(
            json.dumps(fp_basis, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        return ctx
