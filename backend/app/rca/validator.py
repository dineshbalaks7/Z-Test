"""Deterministic evidence-grounding validator rejecting fabricated IDs and unverified claims."""

import re

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence import CollectedConsoleEvent, CollectedNetworkEvent, EvidenceArtifact
from app.schemas.rca import (
    EvidenceValidationReportSchema,
    FailureContextSchema,
    InvestigationRecommendationSchema,
    LLMRCAAnalysisOutput,
    ObservedFactSchema,
    RootCauseHypothesisSchema,
)

_INTERNALS_CLAIM_RE = re.compile(
    r"\b(?:sql syntax|nullpointer|traceback line \d+|src/|\.py line \d+|exception in controller)\b",
    re.I,
)


class EvidenceValidator:
    """
    Validates every AI-generated claim against the authorised execution's evidence index
    plus semantic checks on cited HTTP status codes, endpoints, event types, and internal claims.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def validate_llm_output(
        self,
        db: Session | None,
        *,
        ctx: FailureContextSchema,
        llm_out: LLMRCAAnalysisOutput,
        initial_fact_count: int = 0,
        initial_hyp_count: int = 0,
    ) -> tuple[
        list[ObservedFactSchema],
        list[RootCauseHypothesisSchema],
        list[InvestigationRecommendationSchema],
        EvidenceValidationReportSchema,
    ]:
        valid_ids = set(ctx.valid_evidence_ids)
        fabricated: list[str] = []
        cross_exec: list[str] = []
        semantic_mismatches: list[str] = []
        unsupported_claims: list[str] = []
        downgraded_claims: list[str] = []
        validated_ids_seen: set[str] = set()

        def _classify_ids(raw_ids: list[str]) -> tuple[list[str], list[str]]:
            ok: list[str] = []
            bad: list[str] = []
            for eid in raw_ids:
                if eid in valid_ids:
                    ok.append(eid)
                    validated_ids_seen.add(eid)
                else:
                    bad.append(eid)
                    if db is not None and self._exists_in_other_execution(db, eid, ctx.execution_id):
                        if eid not in cross_exec:
                            cross_exec.append(eid)
                    else:
                        if eid not in fabricated:
                            fabricated.append(eid)
            return ok, bad

        clean_facts: list[ObservedFactSchema] = []
        clean_hyps: list[RootCauseHypothesisSchema] = []
        clean_recs: list[InvestigationRecommendationSchema] = []

        # 1. Validate LLM observed facts (identifier + semantic consistency checks)
        for idx, fact in enumerate(llm_out.observed_facts, start=1):
            ok_ids, bad_ids = _classify_ids(list(fact.evidence_ids))
            if bad_ids:
                unsupported_claims.append(
                    f"Fact '{fact.statement[:100]}' cited invalid/unauthorised IDs: {bad_ids}."
                )
            if self.settings.RCA_REQUIRE_EVIDENCE_REFERENCES and not ok_ids:
                unsupported_claims.append(
                    f"Observed fact omitted valid evidence_id references: '{fact.statement[:100]}'."
                )
                downgraded_claims.append(fact.statement[:180])
                clean_hyps.append(
                    RootCauseHypothesisSchema(
                        hypothesis_id=f"hyp_llm_{initial_hyp_count + len(clean_hyps) + 1}",
                        description=f"[Downgraded unverified LLM claim] {fact.statement}",
                        suspected_failure_layer=fact.observed_layer,
                        supporting_evidence_ids=[],
                        missing_evidence=["Verified supporting evidence ID was absent."],
                        evidence_strength="weak",
                        recommended_verification_steps=[
                            "Verify this claim directly in execution telemetry before acting."
                        ],
                        origin="llm_assisted",
                        validated=False,
                        rank_order=initial_hyp_count + len(clean_hyps) + 1,
                    )
                )
                continue

            # Downgrade claims asserting unobservable internal backend code/SQL exceptions
            if _INTERNALS_CLAIM_RE.search(fact.statement):
                downgraded_claims.append(fact.statement[:180])
                clean_hyps.append(
                    RootCauseHypothesisSchema(
                        hypothesis_id=f"hyp_llm_{initial_hyp_count + len(clean_hyps) + 1}",
                        description=f"[Suspected internal cause downgraded from fact] {fact.statement}",
                        suspected_failure_layer=fact.observed_layer,
                        supporting_evidence_ids=ok_ids,
                        missing_evidence=["Direct server source code and DB query logs are unavailable."],
                        evidence_strength="weak",
                        recommended_verification_steps=[
                            "Inspect backend logs/source around the cited endpoint to confirm or refute."
                        ],
                        origin="llm_assisted",
                        validated=False,
                        rank_order=initial_hyp_count + len(clean_hyps) + 1,
                    )
                )
                continue

            # Semantic cross-check for HTTP status, endpoint_path, or event_type
            sem_errs: list[str] = []
            cited_items = [ctx.evidence_items[eid] for eid in ok_ids if eid in ctx.evidence_items]
            if fact.cited_http_status is not None:
                if not any(it.attributes.get("status_code") == fact.cited_http_status for it in cited_items):
                    sem_errs.append(
                        f"Fact claimed HTTP {fact.cited_http_status}, but cited evidence {ok_ids} does not contain that status."
                    )
            if fact.cited_endpoint_path is not None:
                target_ep = fact.cited_endpoint_path.strip()
                if not any(
                    target_ep in str(it.attributes.get("endpoint_path") or "")
                    or target_ep in str(it.attributes.get("expected_endpoint") or "")
                    or target_ep in it.summary
                    for it in cited_items
                ):
                    sem_errs.append(
                        f"Fact claimed endpoint '{target_ep}', which does not match cited evidence {ok_ids}."
                    )
            if fact.cited_event_type is not None:
                ev_t = fact.cited_event_type.strip().lower()
                if not any(
                    ev_t == str(it.attributes.get("event_type") or "").lower()
                    or ev_t == str(it.attributes.get("assertion_type") or "").lower()
                    or ev_t == it.evidence_kind.lower()
                    for it in cited_items
                ):
                    sem_errs.append(
                        f"Fact claimed event_type '{fact.cited_event_type}', unsupported by {ok_ids}."
                    )

            if sem_errs:
                semantic_mismatches.extend(sem_errs)
                unsupported_claims.extend(sem_errs)
                continue  # Reject semantically contradicted factual assertion!

            clean_facts.append(
                ObservedFactSchema(
                    fact_id=f"fact_{initial_fact_count + idx}",
                    statement=fact.statement,
                    observed_layer=fact.observed_layer,
                    evidence_ids=ok_ids,
                    verified=True,
                )
            )

        # 2. Validate LLM hypotheses
        for h in llm_out.hypotheses:
            if len(clean_hyps) >= self.settings.RCA_MAX_HYPOTHESES:
                break
            ok_supp, bad_supp = _classify_ids(list(h.supporting_evidence_ids))
            ok_contra, bad_contra = _classify_ids(list(h.contradicting_evidence_ids))
            if bad_supp or bad_contra:
                unsupported_claims.append(
                    f"Hypothesis '{h.description[:80]}' referenced unknown evidence IDs: {bad_supp + bad_contra}."
                )
            if self.settings.RCA_REQUIRE_EVIDENCE_REFERENCES and not ok_supp and not ok_contra:
                unsupported_claims.append(
                    f"Dropped ungrounded LLM hypothesis without valid evidence references: '{h.description[:80]}'."
                )
                continue
            clean_hyps.append(
                RootCauseHypothesisSchema(
                    hypothesis_id=f"hyp_llm_{initial_hyp_count + len(clean_hyps) + 1}",
                    description=h.description,
                    suspected_failure_layer=h.suspected_failure_layer,
                    supporting_evidence_ids=ok_supp,
                    contradicting_evidence_ids=ok_contra,
                    missing_evidence=list(h.missing_evidence),
                    evidence_strength="contradictory" if ok_contra else ("moderate" if len(ok_supp) >= 2 else "weak"),
                    recommended_verification_steps=list(h.recommended_verification_steps) or [
                        "Verify hypothesis using application telemetry or server logs."
                    ],
                    origin="llm_assisted",
                    validated=(len(bad_supp) == 0 and len(bad_contra) == 0 and len(ok_supp) > 0),
                    rank_order=initial_hyp_count + len(clean_hyps) + 1,
                )
            )

        # 3. Validate LLM recommendations
        for rec in llm_out.investigation_recommendations:
            ok_ids, bad_ids = _classify_ids(list(rec.supporting_evidence_ids))
            if self.settings.RCA_REQUIRE_EVIDENCE_REFERENCES and not ok_ids:
                continue
            clean_recs.append(
                InvestigationRecommendationSchema(
                    title=rec.title,
                    action_description=rec.action_description,
                    target_layer=rec.target_layer,
                    supporting_evidence_ids=ok_ids,
                )
            )

        needs_review = bool(
            fabricated or cross_exec or semantic_mismatches or unsupported_claims or downgraded_claims
        )
        report = EvidenceValidationReportSchema(
            passed=not needs_review,
            valid_evidence_ids=sorted(validated_ids_seen),
            fabricated_evidence_ids=fabricated,
            cross_execution_rejected_ids=cross_exec,
            semantic_mismatches=semantic_mismatches,
            unsupported_claims=unsupported_claims,
            downgraded_claims=downgraded_claims,
            requires_human_review=needs_review,
        )
        return clean_facts, clean_hyps, clean_recs, report

    @staticmethod
    def _exists_in_other_execution(db: Session, evidence_id: str, current_execution_id: str) -> bool:
        if "_" not in evidence_id:
            return False
        prefix, raw_id = evidence_id.split("_", 1)
        if prefix == "net":
            row = db.get(CollectedNetworkEvent, raw_id)
            return row is not None and row.execution_id != current_execution_id
        if prefix == "con":
            row = db.get(CollectedConsoleEvent, raw_id)
            return row is not None and row.execution_id != current_execution_id
        if prefix == "art":
            row = db.get(EvidenceArtifact, raw_id)
            return row is not None and row.execution_id != current_execution_id
        return False
