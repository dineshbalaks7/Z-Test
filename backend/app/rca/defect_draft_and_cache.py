"""Defect draft generation, versioned RCA cache manager, and zero-denominator-safe metrics."""

import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.evidence.redaction import RedactionService
from app.models.execution import TestStepExecution
from app.models.rca import (
    DefectDraft,
    PotentialDuplicateDefect,
    RCACacheEntry,
    RCALLMUsageMetric,
    RCAHypothesis,
    RootCauseAnalysis,
)
from app.rca.llm_analyzer import RCA_PROMPT_VERSION
from app.rca.rule_engine import RULE_ENGINE_VERSION
from app.schemas.rca import (
    EvidenceStrength,
    FailureCategory,
    FailureContextSchema,
    FailureLayer,
    InvestigationRecommendationSchema,
    ObservedFactSchema,
    RCAEvaluationReportSchema,
    RCAMetricsSchema,
    RootCauseHypothesisSchema,
    SeverityRecommendationSchema,
)

RCA_SCHEMA_VERSION = "10.0.0"


class DefectDraftGenerator:
    """Generates credential-free DefectDrafts ONLY for eligible application defects."""

    def __init__(self, redactor: RedactionService | None = None) -> None:
        self.redactor = redactor or RedactionService()

    def build_draft(
        self,
        db: Session,
        *,
        analysis: RootCauseAnalysis,
        ctx: FailureContextSchema,
        categories: list[FailureCategory],
        suspected_layers: list[FailureLayer],
        observed_facts: list[ObservedFactSchema],
        hypotheses: list[RootCauseHypothesisSchema],
        recommendations: list[InvestigationRecommendationSchema],
        severity_rec: SeverityRecommendationSchema,
        test_plan_id: str | None,
    ) -> DefectDraft | None:
        if not analysis.eligible_for_defect_draft:
            return None

        step_rows = (
            db.query(TestStepExecution)
            .filter(
                TestStepExecution.execution_id == ctx.execution_id,
                TestStepExecution.test_case_id == ctx.test_case_id,
            )
            .order_by(TestStepExecution.step_order.asc())
            .all()
        )
        observed_steps: list[dict[str, Any]] = []
        repro_steps: list[str] = []
        for s in step_rows:
            params, _ = self.redactor.redact_payload(s.sanitised_parameters_json or {})
            observed_steps.append(
                {
                    "step_order": s.step_order,
                    "action": s.action,
                    "status": s.status,
                    "parameters": params,
                }
            )
            target_desc = params.get("url") or params.get("locator") or ""
            # Never embed raw passwords/credentials in reproduction steps!
            repro_steps.append(
                f"Step {s.step_order}: Perform '{s.action}' ({str(target_desc)[:120]}) -> observed status '{s.status}'."
            )

        primary_cat = str(categories[0] if categories else "unknown_failure").replace("_", " ")
        title = f"[{primary_cat.title()}] {ctx.test_case_title or ctx.test_case_id}"[:300]
        description = (
            f"Automated test case '{ctx.test_case_title}' ({ctx.test_case_id}) failed in environment "
            f"'{ctx.environment}' with categories {categories} affecting suspected layers {suspected_layers}. "
            f"Root cause analysis status is provisional pending Module 11 reproduction verification."
        )

        draft = DefectDraft(
            analysis_id=analysis.id,
            application_id=ctx.application_id,
            execution_id=ctx.execution_id,
            test_case_id=ctx.test_case_id,
            test_plan_id=test_plan_id,
            dataset_version_id=ctx.dataset_version_id,
            owner_id=analysis.owner_id,
            title=title,
            description=description,
            affected_functionality=ctx.test_case_title[:256] or ctx.test_case_id,
            environment=ctx.environment,
            application_version=ctx.application_version,
            expected_behaviour=ctx.expected_result or "Approved test expectations succeed.",
            actual_behaviour=ctx.actual_observed_result or "Failure observed during execution.",
            observed_execution_steps=observed_steps,
            reproduction_steps=repro_steps or ["Replay approved test case under the same dataset version."],
            failure_categories=[str(c) for c in categories],
            suspected_failure_layers=[str(lay) for lay in suspected_layers],
            suggested_severity=severity_rec.suggested_severity,
            suggested_priority=severity_rec.suggested_priority,
            observed_facts=[f.model_dump(mode="json") for f in observed_facts],
            root_cause_hypotheses=[h.model_dump(mode="json") for h in hypotheses],
            investigation_recommendations=[r.model_dump(mode="json") for r in recommendations],
            evidence_references=list(analysis.validation_report_json.get("valid_evidence_ids") or [])
            or ctx.valid_evidence_ids[:15],
            known_limitations=list(ctx.known_limitations),
            failure_fingerprint=analysis.failure_fingerprint,
            reproduction_status="pending_reproduction",
            review_status="pending_review",
        )
        db.add(draft)
        db.flush()
        return draft


class AnalysisCacheManager:
    """Application-scoped versioned RCA cache preventing stale reuse across app versions or contexts."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def compute_cache_key(
        self,
        *,
        owner_id: str,
        ctx: FailureContextSchema,
        failure_fingerprint: str,
    ) -> str:
        components = {
            "application_id": ctx.application_id,
            "owner_id": owner_id,
            "application_version": ctx.application_version or "unspecified",
            "failure_fingerprint": failure_fingerprint,
            "evidence_context_fingerprint": ctx.context_fingerprint,
            "schema_version": RCA_SCHEMA_VERSION,
            "rule_engine_version": RULE_ENGINE_VERSION,
            "prompt_version": RCA_PROMPT_VERSION,
            "llm_model_id": self.settings.GROQ_MODEL,
        }
        return hashlib.sha256(json.dumps(components, sort_keys=True).encode("utf-8")).hexdigest()

    def lookup(
        self,
        db: Session,
        *,
        cache_key: str,
        owner_id: str,
        ctx: FailureContextSchema,
    ) -> RCACacheEntry | None:
        if not self.settings.RCA_CACHE_ENABLED:
            return None
        row = (
            db.query(RCACacheEntry)
            .filter(
                RCACacheEntry.cache_key == cache_key,
                RCACacheEntry.application_id == ctx.application_id,
                RCACacheEntry.owner_id == owner_id,
            )
            .first()
        )
        if row is None:
            return None
        # Reject if contradictory state or app version mismatch crept in
        if (row.application_version or None) != (ctx.application_version or None):
            return None
        if row.evidence_context_fingerprint != ctx.context_fingerprint:
            return None
        row.hit_count += 1
        db.flush()
        return row

    def store(
        self,
        db: Session,
        *,
        cache_key: str,
        owner_id: str,
        ctx: FailureContextSchema,
        failure_fingerprint: str,
        payload: dict[str, Any],
    ) -> RCACacheEntry:
        existing = db.query(RCACacheEntry).filter(RCACacheEntry.cache_key == cache_key).first()
        if existing is not None:
            existing.cached_payload_json = payload
            db.flush()
            return existing
        entry = RCACacheEntry(
            cache_key=cache_key,
            application_id=ctx.application_id,
            owner_id=owner_id,
            application_version=ctx.application_version,
            failure_fingerprint=failure_fingerprint,
            evidence_context_fingerprint=ctx.context_fingerprint,
            schema_version=RCA_SCHEMA_VERSION,
            rule_engine_version=RULE_ENGINE_VERSION,
            prompt_version=RCA_PROMPT_VERSION,
            llm_model_id=self.settings.GROQ_MODEL,
            cached_payload_json=payload,
        )
        db.add(entry)
        db.flush()
        return entry


class RCAMetricsCalculator:
    """Zero-denominator-safe observability metrics for Module 10 Root Cause Analysis."""

    @staticmethod
    def compute(db: Session, *, owner_id: str, execution_id: str | None = None) -> RCAMetricsSchema:
        q = db.query(RootCauseAnalysis).filter(RootCauseAnalysis.owner_id == owner_id)
        tok_q = db.query(RCALLMUsageMetric).filter(RCALLMUsageMetric.owner_id == owner_id)
        dup_q = db.query(PotentialDuplicateDefect).filter(PotentialDuplicateDefect.owner_id == owner_id)
        if execution_id:
            q = q.filter(RootCauseAnalysis.execution_id == execution_id)
            tok_q = tok_q.filter(RCALLMUsageMetric.execution_id == execution_id)

        rows = q.all()
        tok_rows = tok_q.all()
        if execution_id:
            draft_ids = [r.defect_draft.id for r in rows if r.defect_draft is not None]
            dup_count = (
                dup_q.filter(PotentialDuplicateDefect.source_defect_draft_id.in_(draft_ids)).count()
                if draft_ids
                else 0
            )
        else:
            dup_count = dup_q.count()

        completed = [r for r in rows if r.status in {"completed", "deterministic_only"}]
        inconclusive = [r for r in rows if r.status == "inconclusive"]
        failed = [r for r in rows if r.status == "failed"]
        eligible = [r for r in rows if r.status != "skipped_not_eligible"]

        durs = [float(r.duration_ms) for r in rows if r.duration_ms is not None]
        avg_dur = round(sum(durs) / len(durs), 2) if durs else 0.0

        invalid_refs = sum(
            len((r.validation_report_json or {}).get("fabricated_evidence_ids") or [])
            + len((r.validation_report_json or {}).get("cross_execution_rejected_ids") or [])
            for r in rows
        )
        unsupp_claims = sum(
            len((r.validation_report_json or {}).get("unsupported_claims") or [])
            for r in rows
        )

        return RCAMetricsSchema(
            execution_id=execution_id,
            total_eligible_failures=len(eligible),
            total_completed_analyses=len(completed),
            rule_based_analyses=sum(1 for r in completed if not r.llm_used),
            llm_assisted_analyses=sum(1 for r in completed if r.llm_used),
            inconclusive_analyses=len(inconclusive),
            analysis_failures=len(failed),
            average_analysis_duration_ms=avg_dur,
            llm_calls_consumed=sum(1 for t in tok_rows if not t.cached),
            input_tokens=sum(int(t.prompt_tokens or 0) for t in tok_rows),
            output_tokens=sum(int(t.completion_tokens or 0) for t in tok_rows),
            cache_hits=sum(1 for r in rows if r.cache_hit),
            cache_misses=sum(1 for r in rows if not r.cache_hit and r.status != "skipped_not_eligible"),
            invalid_evidence_references=invalid_refs,
            unsupported_claim_count=unsupp_claims,
            potential_duplicate_count=dup_count,
            human_reviewed_analysis_count=sum(
                1 for r in rows if r.review_status in {"approved", "overridden", "rejected", "verified"}
            ),
            verified_root_cause_count=sum(
                1 for r in rows if r.review_status == "verified" or bool(r.verified_causes_json)
            ),
            metric_formulas={
                "average_analysis_duration_ms": "sum(duration_ms) / count (0.0 when count == 0)",
                "evidence_reference_validity": "computed strictly against execution-scoped Module 9 valid_evidence_ids",
            },
        )


def evaluate_labelled_rca_benchmark(
    labelled_cases: list[dict[str, Any]],
) -> RCAEvaluationReportSchema:
    """
    Evaluate classification, layer, grounding, abstention, and duplicate metrics ONLY on
    labelled benchmark test fixtures with verified ground-truth labels.
    """
    n = len(labelled_cases)
    if n == 0:
        return RCAEvaluationReportSchema(
            total_labelled_cases=0,
            category_accuracy=0.0,
            layer_accuracy=0.0,
            evidence_reference_validity_rate=0.0,
            unsupported_claim_rate=0.0,
            appropriate_abstention_rate=0.0,
            duplicate_precision=0.0,
            duplicate_recall=0.0,
        )

    cat_ok = sum(
        1
        for c in labelled_cases
        if c["expected_category"] in c["predicted_categories"]
    )
    layer_ok = sum(
        1
        for c in labelled_cases
        if c["expected_layer"] in c["predicted_layers"]
    )
    abst_cases = [c for c in labelled_cases if c.get("expect_abstention")]
    abst_ok = (
        sum(1 for c in abst_cases if c.get("predicted_inconclusive")) / len(abst_cases)
        if abst_cases
        else 1.0
    )

    total_refs = sum(int(c.get("total_refs", 0)) for c in labelled_cases)
    valid_refs = sum(int(c.get("valid_refs", 0)) for c in labelled_cases)
    ref_rate = round(valid_refs / total_refs, 4) if total_refs > 0 else 1.0

    total_claims = sum(int(c.get("total_claims", 0)) for c in labelled_cases)
    unsupp_claims = sum(int(c.get("unsupported_claims", 0)) for c in labelled_cases)
    unsupp_rate = round(unsupp_claims / total_claims, 4) if total_claims > 0 else 0.0

    tp = sum(int(c.get("dup_tp", 0)) for c in labelled_cases)
    fp = sum(int(c.get("dup_fp", 0)) for c in labelled_cases)
    fn = sum(int(c.get("dup_fn", 0)) for c in labelled_cases)
    prec = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 1.0
    rec = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 1.0

    return RCAEvaluationReportSchema(
        total_labelled_cases=n,
        category_accuracy=round(cat_ok / n, 4),
        layer_accuracy=round(layer_ok / n, 4),
        evidence_reference_validity_rate=ref_rate,
        unsupported_claim_rate=unsupp_rate,
        appropriate_abstention_rate=round(abst_ok, 4),
        duplicate_precision=prec,
        duplicate_recall=rec,
    )
