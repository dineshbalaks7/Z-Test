"""Main Module 10 RCAService coordinating context building, deterministic rules, bounded LLM, validation, caching, and defect drafts."""

import logging
import time
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ExecutionAccessDeniedError, NotFoundError, ValidationError
from app.llm.service import LLMCallBudget, LLMService
from app.models.execution import TestCaseExecution, TestExecution
from app.models.rca import (
    DefectDraft,
    FailureContextRecord,
    FailureFingerprintRecord,
    PotentialDuplicateDefect,
    RCAAnalysisRequest,
    RCAEvidenceAssociation,
    RCAHypothesis,
    RCALLMUsageMetric,
    RCAReviewHistory,
    RootCauseAnalysis,
    SeverityRecommendation,
)
from app.rca.classifier import FailureClassifier, HypothesisGenerator
from app.rca.context_builder import FailureContextBuilder
from app.rca.defect_draft_and_cache import (
    AnalysisCacheManager,
    DefectDraftGenerator,
    RCAMetricsCalculator,
)
from app.rca.evaluators import (
    EvidenceStrengthEvaluator,
    RecommendationEngine,
    SeverityEvaluator,
)
from app.rca.fingerprint_and_duplicates import (
    FailureFingerprintGenerator,
    PotentialDuplicateDetector,
)
from app.rca.llm_analyzer import LLMAnalysisService, RCA_PROMPT_VERSION
from app.rca.rule_engine import DeterministicRuleEngine, RULE_ENGINE_VERSION
from app.rca.validator import EvidenceValidator
from app.schemas.rca import (
    DefectDraftSchema,
    DuplicateCandidateSchema,
    EvidenceValidationReportSchema,
    InvestigationRecommendationSchema,
    ObservedFactSchema,
    RCAMetricsSchema,
    RCAReviewHistorySchema,
    ReviewAnalysisRequest,
    ReviewSeverityRequest,
    RootCauseAnalysisSchema,
    RootCauseHypothesisSchema,
    SeverityRecommendationSchema,
)
from app.utils.datetime import utc_now

logger = logging.getLogger("ztest.rca.service")


def to_hypothesis_schema(row: RCAHypothesis) -> RootCauseHypothesisSchema:
    """Serialize an RCAHypothesis ORM row to RootCauseHypothesisSchema."""
    return RootCauseHypothesisSchema(
        hypothesis_id=row.hypothesis_id,
        description=row.description,
        suspected_failure_layer=row.suspected_failure_layer,  # type: ignore[arg-type]
        supporting_evidence_ids=list(row.supporting_evidence_ids_json or []),
        contradicting_evidence_ids=list(row.contradicting_evidence_ids_json or []),
        missing_evidence=list(row.missing_evidence_json or []),
        evidence_strength=row.evidence_strength,  # type: ignore[arg-type]
        recommended_verification_steps=list(row.recommended_verification_steps_json or []),
        origin=row.origin,  # type: ignore[arg-type]
        validated=bool(row.validated),
        rank_order=int(row.rank_order),
    )


def to_analysis_schema(row: RootCauseAnalysis) -> RootCauseAnalysisSchema:
    """Serialize a RootCauseAnalysis ORM row and nested relations safely to Pydantic."""
    return RootCauseAnalysisSchema(
        id=row.id,
        execution_id=row.execution_id,
        test_case_id=row.test_case_id,
        application_id=row.application_id,
        application_version=row.application_version,
        version_number=int(row.version_number),
        status=row.status,  # type: ignore[arg-type]
        analysis_mode=row.analysis_mode,
        eligible_for_defect_draft=bool(row.eligible_for_defect_draft),
        original_test_outcome=row.original_test_outcome,
        failure_categories_json=list(row.failure_categories_json or []),
        observed_layers_json=list(row.observed_layers_json or []),
        suspected_layers_json=list(row.suspected_layers_json or []),
        observed_facts_json=list(row.observed_facts_json or []),
        suspected_causes_json=list(row.suspected_causes_json or []),
        verified_causes_json=list(row.verified_causes_json or []),
        rule_findings_json=list(row.rule_findings_json or []),
        contradictory_evidence_json=list(row.contradictory_evidence_json or []),
        missing_evidence_json=list(row.missing_evidence_json or []),
        known_limitations_json=list(row.known_limitations_json or []),
        evidence_strength=row.evidence_strength,  # type: ignore[arg-type]
        validation_report_json=dict(row.validation_report_json or {}),
        investigation_recommendations_json=list(row.investigation_recommendations_json or []),
        failure_fingerprint=row.failure_fingerprint,
        cache_hit=bool(row.cache_hit),
        llm_used=bool(row.llm_used),
        llm_calls_used=int(row.llm_calls_used or 0),
        prompt_tokens=int(row.prompt_tokens or 0),
        completion_tokens=int(row.completion_tokens or 0),
        total_tokens=int(row.total_tokens or 0),
        duration_ms=float(row.duration_ms or 0.0),
        review_status=row.review_status,
        reviewed_by=row.reviewed_by,
        review_comment=row.review_comment,
        error_message=row.error_message,
        created_at=row.created_at,
        hypotheses=[to_hypothesis_schema(h) for h in (row.hypotheses or [])],
        defect_draft=(
            DefectDraftSchema.model_validate(row.defect_draft) if row.defect_draft is not None else None
        ),
        severity_recommendation=(
            SeverityRecommendationSchema.model_validate(row.severity_recommendation)
            if row.severity_recommendation is not None
            else None
        ),
    )


class RCAService:
    """
    Coordinates end-to-end evidence-grounded Root Cause Analysis without duplicating Module 5/9.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        llm_service: LLMService | None = None,
    ) -> None:
        self.settings = settings
        self.context_builder = FailureContextBuilder(settings)
        self.rule_engine = DeterministicRuleEngine(settings)
        self.classifier = FailureClassifier()
        self.hyp_gen = HypothesisGenerator(settings)
        self.llm_analyzer = LLMAnalysisService(settings, llm_service=llm_service)
        self.validator = EvidenceValidator(settings)
        self.strength_eval = EvidenceStrengthEvaluator()
        self.severity_eval = SeverityEvaluator()
        self.fp_gen = FailureFingerprintGenerator()
        self.dup_detector = PotentialDuplicateDetector(settings)
        self.draft_gen = DefectDraftGenerator()
        self.cache_mgr = AnalysisCacheManager(settings)
        self.metrics_calc = RCAMetricsCalculator()

    def _require_owned_execution(self, db: Session, execution_id: str, owner_id: str) -> TestExecution:
        ex = db.get(TestExecution, execution_id)
        if ex is None:
            raise NotFoundError(f"Execution '{execution_id}' was not found.")
        if ex.owner_id != owner_id:
            raise ExecutionAccessDeniedError(execution_id)
        return ex

    async def analyze_test_case_failure(
        self,
        db: Session,
        *,
        execution_id: str,
        test_case_id: str,
        owner_id: str,
        trigger_source: str = "api",
        application_version: str | None = None,
        allow_llm: bool | None = None,
        bypass_cache: bool = False,
        global_remaining_llm_budget: int | None = None,
        execution_llm_budget_used: int = 0,
    ) -> RootCauseAnalysis:
        """Execute deterministic + optionally LLM-assisted RCA idempotently for one test case."""
        t0 = time.perf_counter()
        exec_row = self._require_owned_execution(db, execution_id, owner_id)

        existing_v1 = (
            db.query(RootCauseAnalysis)
            .filter(RootCauseAnalysis.idempotency_key == f"{execution_id}:{test_case_id}:v1")
            .first()
        )
        version_changed = existing_v1 is not None and (
            application_version is not None
            and (existing_v1.application_version or None) != (application_version or None)
        )
        create_new_version = bypass_cache or trigger_source == "reanalysis" or version_changed

        if not create_new_version and existing_v1 is not None:
            return existing_v1

        existing_versions = (
            db.query(RootCauseAnalysis)
            .filter(
                RootCauseAnalysis.execution_id == execution_id,
                RootCauseAnalysis.test_case_id == test_case_id,
            )
            .count()
        )
        idem_key = f"{execution_id}:{test_case_id}:v{existing_versions + 1}"

        max_ver = (
            db.query(RootCauseAnalysis)
            .filter(
                RootCauseAnalysis.execution_id == execution_id,
                RootCauseAnalysis.test_case_id == test_case_id,
            )
            .count()
        )
        next_version = max_ver + 1

        req_row = RCAAnalysisRequest(
            execution_id=execution_id,
            application_id=exec_row.application_id,
            test_case_id=test_case_id,
            owner_id=owner_id,
            trigger_source=trigger_source,
            allow_llm=self.settings.RCA_LLM_ENABLED if allow_llm is None else bool(allow_llm),
            force_reanalyze=bypass_cache,
            status="running",
        )
        db.add(req_row)
        db.flush()

        ctx = self.context_builder.build(
            db,
            execution_id=execution_id,
            test_case_id=test_case_id,
            owner_id=owner_id,
            application_version=application_version,
        )
        ctx_row = FailureContextRecord(
            execution_id=execution_id,
            test_case_id=test_case_id,
            application_id=ctx.application_id,
            owner_id=owner_id,
            context_fingerprint=ctx.context_fingerprint,
            valid_evidence_ids_json=ctx.valid_evidence_ids,
            context_json=ctx.model_dump(exclude={"evidence_items"}, mode="json"),
            char_count=ctx.context_char_count,
        )
        db.add(ctx_row)
        db.flush()

        # Skip cleanly if test case actually passed without requiring RCA
        if ctx.original_test_outcome == "passed":
            row = RootCauseAnalysis(
                request_id=req_row.id,
                failure_context_id=ctx_row.id,
                execution_id=execution_id,
                test_case_id=test_case_id,
                application_id=ctx.application_id,
                application_version=application_version,
                owner_id=owner_id,
                version_number=next_version,
                idempotency_key=idem_key,
                status="skipped_not_eligible",
                analysis_mode="deterministic",
                eligible_for_defect_draft=False,
                original_test_outcome=ctx.original_test_outcome,
                evidence_strength="strong",
                failure_fingerprint="passed",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
            req_row.status = "completed"
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

        # 1. Deterministic rule engine & classification
        rule_results = self.rule_engine.evaluate(ctx)
        cls_out = self.classifier.classify(ctx, rule_results)
        categories: list[Any] = list(cls_out["categories"])  # type: ignore[arg-type]
        observed_layers: list[Any] = list(cls_out["observed_layers"])  # type: ignore[arg-type]
        suspected_layers: list[Any] = list(cls_out["suspected_layers"])  # type: ignore[arg-type]
        observed_facts: list[ObservedFactSchema] = list(cls_out["observed_facts"])  # type: ignore[arg-type]
        known_limitations: list[str] = list(cls_out["known_limitations"])  # type: ignore[arg-type]
        eligible_for_draft: bool = bool(cls_out["eligible_for_defect_draft"])

        det_hyps, det_recs = self.hyp_gen.generate_deterministic(ctx, rule_results)
        fp_info = self.fp_gen.build_fingerprint(ctx=ctx, categories=categories)
        fp_hash = str(fp_info["fingerprint_hash"])

        cache_key = self.cache_mgr.compute_cache_key(
            owner_id=owner_id,
            ctx=ctx,
            failure_fingerprint=fp_hash,
        )
        cache_entry = (
            None
            if bypass_cache
            else self.cache_mgr.lookup(db, cache_key=cache_key, owner_id=owner_id, ctx=ctx)
        )

        llm_used = False
        cache_hit = False
        llm_calls_used = 0
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        analysis_mode = "deterministic"
        validation_report = EvidenceValidationReportSchema(
            passed=True,
            valid_evidence_ids=sorted(
                {eid for f in observed_facts for eid in f.evidence_ids}
            ),
        )
        all_hyps = list(det_hyps)
        all_recs = list(det_recs)
        missing_evidence = list(ctx.missing_evidence)
        status_val = "inconclusive" if categories == ["unknown_failure"] else "completed"

        effective_allow_llm = (
            self.settings.RCA_LLM_ENABLED if allow_llm is None else bool(allow_llm)
        )

        if cache_entry is not None:
            cache_hit = True
            analysis_mode = "cached"
            cached = dict(cache_entry.cached_payload_json or {})
            categories = list(cached.get("categories") or categories)
            suspected_layers = list(cached.get("suspected_layers") or suspected_layers)
            # Re-bind hypotheses & recommendations to current execution valid evidence where deterministic
            for ch in cached.get("llm_hypotheses") or []:
                if len(all_hyps) >= self.settings.RCA_MAX_HYPOTHESES:
                    break
                all_hyps.append(
                    RootCauseHypothesisSchema(
                        hypothesis_id=f"hyp_cache_{len(all_hyps) + 1}",
                        description=ch["description"],
                        suspected_failure_layer=ch["suspected_failure_layer"],
                        supporting_evidence_ids=list(det_hyps[0].supporting_evidence_ids if det_hyps else []),
                        contradicting_evidence_ids=[],
                        missing_evidence=list(ch.get("missing_evidence") or []),
                        evidence_strength=ch.get("evidence_strength", "moderate"),
                        recommended_verification_steps=list(ch.get("recommended_verification_steps") or []),
                        origin="llm_assisted",
                        validated=True,
                        rank_order=len(all_hyps) + 1,
                    )
                )
        else:
            should_llm, llm_gate_reason = self.hyp_gen.should_invoke_llm(
                ctx=ctx,
                rule_results=rule_results,
                suspected_layers=suspected_layers,
                eligible_for_defect_draft=eligible_for_draft,
                allow_llm=effective_allow_llm,
            )
            # Enforce BOTH execution RCA cap AND remaining global agent LLM cap!
            exec_rem = max(0, self.settings.RCA_MAX_LLM_CALLS_PER_EXECUTION - execution_llm_budget_used)
            global_rem = (
                exec_rem
                if global_remaining_llm_budget is None
                else min(exec_rem, max(0, global_remaining_llm_budget))
            )
            per_fail_cap = min(self.settings.RCA_MAX_LLM_CALLS_PER_FAILURE, global_rem)

            if should_llm and per_fail_cap >= 1:
                budget = LLMCallBudget(max_calls=per_fail_cap)
                llm_out, usage, llm_err = await self.llm_analyzer.analyze(
                    ctx=ctx,
                    rule_results=rule_results,
                    budget=budget,
                )
                if llm_out is not None:
                    llm_used = True
                    llm_calls_used = int(usage.get("calls_used", 1))
                    prompt_tokens = int(usage.get("prompt_tokens", 0))
                    completion_tokens = int(usage.get("completion_tokens", 0))
                    total_tokens = int(usage.get("total_tokens", 0))
                    db.add(
                        RCALLMUsageMetric(
                            execution_id=execution_id,
                            owner_id=owner_id,
                            provider=str(usage.get("provider") or "groq"),
                            model_name=str(usage.get("model_name") or self.settings.GROQ_MODEL),
                            purpose="rca_failure_analysis",
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=total_tokens,
                            latency_ms=float(usage.get("latency_ms") or 0.0),
                            cached=False,
                        )
                    )
                    if llm_out.abstain:
                        analysis_mode = "llm_abstained"
                        status_val = "inconclusive"
                        if llm_out.abstention_reason:
                            known_limitations.append(f"LLM abstained: {llm_out.abstention_reason}")
                    else:
                        analysis_mode = "llm_assisted"
                        llm_facts, llm_hyps, llm_recs, validation_report = self.validator.validate_llm_output(
                            db,
                            ctx=ctx,
                            llm_out=llm_out,
                            initial_fact_count=len(observed_facts),
                            initial_hyp_count=len(all_hyps),
                        )
                        observed_facts.extend(llm_facts)
                        for h in llm_hyps:
                            if len(all_hyps) < self.settings.RCA_MAX_HYPOTHESES:
                                all_hyps.append(h)
                        for c in llm_out.failure_categories:
                            if c not in categories and c != "unknown_failure":
                                categories.append(c)
                        for lay in llm_out.suspected_layers:
                            if lay not in suspected_layers and lay != "unknown":
                                suspected_layers.append(lay)
                        for m in llm_out.missing_evidence:
                            if m not in missing_evidence:
                                missing_evidence.append(m)
                        all_recs = RecommendationEngine.deduplicate_recommendations(
                            det_recs, llm_recs, set(ctx.valid_evidence_ids)
                        )
                        # Store validated LLM outcome into application-scoped cache
                        self.cache_mgr.store(
                            db,
                            cache_key=cache_key,
                            owner_id=owner_id,
                            ctx=ctx,
                            failure_fingerprint=fp_hash,
                            payload={
                                "categories": [str(c) for c in categories],
                                "suspected_layers": [str(l) for l in suspected_layers],
                                "llm_hypotheses": [h.model_dump(mode="json") for h in llm_hyps],
                            },
                        )
                else:
                    # Graceful deterministic fallback on LLM timeout, rate limit, or invalid JSON!
                    analysis_mode = "deterministic_fallback"
                    status_val = "deterministic_only" if det_hyps else "inconclusive"
                    known_limitations.append(f"LLM unavailable ({llm_err}); fell back to deterministic RCA.")
            elif should_llm and per_fail_cap < 1:
                known_limitations.append("RCA LLM budget exhausted; fell back to deterministic analysis.")
                analysis_mode = "deterministic_only"
            else:
                known_limitations.append(f"Deterministic decision: {llm_gate_reason}")

        if self.settings.RCA_REQUIRE_EVIDENCE_REFERENCES:
            for h in all_hyps:
                if not h.supporting_evidence_ids:
                    h.validated = False
                    validation_report.requires_human_review = True

        evidence_strength = self.strength_eval.evaluate(
            ctx=ctx,
            categories=categories,
            observed_facts=observed_facts,
            hypotheses=all_hyps,
        )
        if evidence_strength == "insufficient":
            status_val = "inconclusive"
            eligible_for_draft = False

        suspected_causes = [
            {
                "hypothesis_id": h.hypothesis_id,
                "layer": h.suspected_failure_layer,
                "description": h.description,
                "evidence_strength": h.evidence_strength,
            }
            for h in all_hyps
        ]

        dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        analysis = RootCauseAnalysis(
            request_id=req_row.id,
            failure_context_id=ctx_row.id,
            execution_id=execution_id,
            test_case_id=test_case_id,
            application_id=ctx.application_id,
            application_version=application_version,
            owner_id=owner_id,
            version_number=next_version,
            idempotency_key=idem_key,
            status=status_val,
            analysis_mode=analysis_mode,
            eligible_for_defect_draft=eligible_for_draft,
            original_test_outcome=ctx.original_test_outcome,
            failure_categories_json=[str(c) for c in categories],
            observed_layers_json=[str(l) for l in observed_layers],
            suspected_layers_json=[str(l) for l in suspected_layers],
            observed_facts_json=[f.model_dump(mode="json") for f in observed_facts],
            suspected_causes_json=suspected_causes,
            verified_causes_json=[],  # Strictly empty until human/authorised verification confirms!
            rule_findings_json=[r.model_dump(mode="json") for r in rule_results],
            contradictory_evidence_json=list(ctx.contradictory_evidence),
            missing_evidence_json=missing_evidence,
            known_limitations_json=known_limitations,
            evidence_strength=evidence_strength,
            validation_report_json=validation_report.model_dump(mode="json"),
            investigation_recommendations_json=[r.model_dump(mode="json") for r in all_recs],
            failure_fingerprint=fp_hash,
            cache_hit=cache_hit,
            llm_used=llm_used,
            llm_calls_used=llm_calls_used,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            duration_ms=dur_ms,
            review_status="pending_review",
        )
        db.add(analysis)
        db.flush()

        for h in all_hyps:
            db.add(
                RCAHypothesis(
                    analysis_id=analysis.id,
                    hypothesis_id=h.hypothesis_id,
                    description=h.description,
                    suspected_failure_layer=h.suspected_failure_layer,
                    supporting_evidence_ids_json=list(h.supporting_evidence_ids),
                    contradicting_evidence_ids_json=list(h.contradicting_evidence_ids),
                    missing_evidence_json=list(h.missing_evidence),
                    evidence_strength=h.evidence_strength,
                    recommended_verification_steps_json=list(h.recommended_verification_steps),
                    origin=h.origin,
                    validated=h.validated,
                    rank_order=h.rank_order,
                )
            )

        for eid in validation_report.valid_evidence_ids:
            item = ctx.evidence_items.get(eid)
            if item is not None:
                db.add(
                    RCAEvidenceAssociation(
                        analysis_id=analysis.id,
                        execution_id=execution_id,
                        evidence_id=eid,
                        evidence_kind=item.evidence_kind,
                        role="supporting",
                        validated=True,
                        summary=item.summary,
                    )
                )

        sev_rec = self.severity_eval.evaluate(
            ctx=ctx,
            categories=categories,
            evidence_strength=evidence_strength,
        )
        db.add(
            SeverityRecommendation(
                analysis_id=analysis.id,
                suggested_severity=sev_rec.suggested_severity,
                suggested_priority=sev_rec.suggested_priority,
                is_provisional=sev_rec.is_provisional,
                rationale=sev_rec.rationale,
                factors_json=sev_rec.factors_json,
            )
        )

        db.add(
            FailureFingerprintRecord(
                fingerprint_hash=fp_hash,
                application_id=ctx.application_id,
                owner_id=owner_id,
                environment=ctx.environment,
                application_version=ctx.application_version,
                http_method=fp_info["http_method"],  # type: ignore[arg-type]
                normalised_endpoint=fp_info["normalised_endpoint"],  # type: ignore[arg-type]
                http_status=fp_info["http_status"],  # type: ignore[arg-type]
                failure_category=str(fp_info["failure_category"]),
                assertion_type=fp_info["assertion_type"],  # type: ignore[arg-type]
                requirement_ref=fp_info["requirement_ref"],  # type: ignore[arg-type]
                normalised_error_signature=str(fp_info["normalised_error_signature"]),
                test_intent=str(fp_info["test_intent"]),
            )
        )

        draft = self.draft_gen.build_draft(
            db,
            analysis=analysis,
            ctx=ctx,
            categories=categories,
            suspected_layers=suspected_layers,
            observed_facts=observed_facts,
            hypotheses=all_hyps,
            recommendations=all_recs,
            severity_rec=sev_rec,
            test_plan_id=exec_row.test_plan_id,
        )
        if draft is not None:
            self.dup_detector.detect_candidates(
                db,
                source_draft=draft,
                source_fp=fp_info,
                owner_id=owner_id,
            )

        req_row.status = "completed"
        db.commit()
        db.refresh(analysis)
        return analysis

    async def analyze_execution_failures(
        self,
        db: Session,
        *,
        execution_id: str,
        owner_id: str,
        test_case_id: str | None = None,
        application_version: str | None = None,
        allow_llm: bool | None = None,
        force_reanalyze: bool = False,
        trigger_source: str = "api",
    ) -> list[RootCauseAnalysis]:
        self._require_owned_execution(db, execution_id, owner_id)
        q = db.query(TestCaseExecution).filter(TestCaseExecution.execution_id == execution_id)
        if test_case_id:
            q = q.filter(TestCaseExecution.test_case_id == test_case_id)
        else:
            q = q.filter(
                TestCaseExecution.outcome.in_(
                    {"failed", "automation_error", "blocked", "inconclusive"}
                )
            )
        cases = q.order_by(TestCaseExecution.order_index.asc()).all()
        analyses: list[RootCauseAnalysis] = []
        llm_calls_so_far = 0
        for tc in cases:
            row = await self.analyze_test_case_failure(
                db,
                execution_id=execution_id,
                test_case_id=tc.test_case_id,
                owner_id=owner_id,
                trigger_source=trigger_source,
                application_version=application_version,
                allow_llm=allow_llm,
                bypass_cache=force_reanalyze,
                execution_llm_budget_used=llm_calls_so_far,
            )
            llm_calls_so_far += int(row.llm_calls_used or 0)
            analyses.append(row)
        return analyses

    def review_severity(
        self,
        db: Session,
        *,
        analysis_id: str,
        payload: ReviewSeverityRequest,
        owner_id: str,
    ) -> SeverityRecommendationSchema:
        if not self.settings.RCA_HUMAN_REVIEW_ENABLED:
            raise ValidationError("RCA human review is disabled by configuration.")
        row = self._require_owned_analysis(db, analysis_id, owner_id)
        sev = row.severity_recommendation
        if sev is None:
            raise NotFoundError(f"Severity recommendation for analysis '{analysis_id}' not found.")

        prev_sev = sev.override_severity or sev.suggested_severity
        sev.override_severity = payload.severity
        sev.override_priority = payload.priority or sev.suggested_priority
        sev.overridden_by = payload.reviewer
        sev.override_reason = payload.reason
        sev.overridden_at = utc_now()
        sev.is_provisional = False
        if row.defect_draft is not None:
            row.defect_draft.suggested_severity = payload.severity
            if payload.priority:
                row.defect_draft.suggested_priority = payload.priority

        db.add(
            RCAReviewHistory(
                analysis_id=row.id,
                owner_id=owner_id,
                action="severity_override",
                previous_status=prev_sev,
                new_status=payload.severity,
                reviewer=payload.reviewer,
                comment=payload.reason,
                details_json={"priority": sev.override_priority},
            )
        )
        db.commit()
        db.refresh(sev)
        return SeverityRecommendationSchema.model_validate(sev)

    def review_analysis(
        self,
        db: Session,
        *,
        analysis_id: str,
        payload: ReviewAnalysisRequest,
        owner_id: str,
    ) -> RootCauseAnalysisSchema:
        if not self.settings.RCA_HUMAN_REVIEW_ENABLED:
            raise ValidationError("RCA human review is disabled by configuration.")
        row = self._require_owned_analysis(db, analysis_id, owner_id)
        prev = row.review_status
        row.review_status = payload.decision
        row.reviewed_by = payload.reviewer
        row.review_comment = payload.comment

        if payload.decision == "verified" and payload.verified_cause_description:
            verified = list(row.verified_causes_json or [])
            verified.append(
                {
                    "description": payload.verified_cause_description,
                    "verified_by": payload.reviewer,
                    "verified_at": utc_now().isoformat(),
                }
            )
            row.verified_causes_json = verified
        if row.defect_draft is not None:
            row.defect_draft.review_status = (
                "approved" if payload.decision in {"approved", "verified"} else "rejected"
            )

        db.add(
            RCAReviewHistory(
                analysis_id=row.id,
                owner_id=owner_id,
                action="analysis_review",
                previous_status=prev,
                new_status=payload.decision,
                reviewer=payload.reviewer,
                comment=payload.comment,
                details_json={
                    "verified_cause": payload.verified_cause_description,
                },
            )
        )
        db.commit()
        db.refresh(row)
        return to_analysis_schema(row)

    def _require_owned_analysis(self, db: Session, analysis_id: str, owner_id: str) -> RootCauseAnalysis:
        row = db.get(RootCauseAnalysis, analysis_id)
        if row is None:
            raise NotFoundError(f"RCA analysis '{analysis_id}' was not found.")
        if row.owner_id != owner_id:
            raise ExecutionAccessDeniedError(row.execution_id)
        return row
