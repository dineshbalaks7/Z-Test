"""Evaluators for evidence strength, defect severity/priority, and developer recommendations."""

from app.schemas.rca import (
    DefectPriority,
    DefectSeverity,
    EvidenceStrength,
    FailureCategory,
    FailureContextSchema,
    InvestigationRecommendationSchema,
    ObservedFactSchema,
    RootCauseHypothesisSchema,
    SeverityRecommendationSchema,
)


class EvidenceStrengthEvaluator:
    """Computes evidence strength WITHOUT pretending heuristic levels are calibrated probabilities."""

    @staticmethod
    def evaluate(
        *,
        ctx: FailureContextSchema,
        categories: list[FailureCategory],
        observed_facts: list[ObservedFactSchema],
        hypotheses: list[RootCauseHypothesisSchema],
    ) -> EvidenceStrength:
        if ctx.contradictory_evidence or any(h.contradicting_evidence_ids for h in hypotheses):
            return "contradictory"
        if categories == ["unknown_failure"] or (
            not observed_facts and not ctx.failed_assertions and not ctx.relevant_network_events and not ctx.relevant_console_errors
        ):
            return "insufficient"

        distinct_sources = set()
        if any(n.get("status_category") != "success" for n in ctx.relevant_network_events):
            distinct_sources.add("network")
        if any(c.get("event_type") in {"pageerror", "console_error"} for c in ctx.relevant_console_errors):
            distinct_sources.add("console")
        if ctx.failed_assertions:
            distinct_sources.add("assertion")
        if ctx.relevant_dom_observations:
            distinct_sources.add("dom")
        if any(eid.startswith("art_") for eid in ctx.valid_evidence_ids):
            distinct_sources.add("screenshot")

        if len(distinct_sources) >= 2 and not ctx.missing_evidence:
            return "strong"
        if len(distinct_sources) >= 1 and len(observed_facts) >= 1:
            return "moderate"
        return "weak"


class SeverityEvaluator:
    """Computes suggested severity separately from priority with explicit provisional flags."""

    def evaluate(
        self,
        *,
        ctx: FailureContextSchema,
        categories: list[FailureCategory],
        evidence_strength: EvidenceStrength,
    ) -> SeverityRecommendationSchema:
        cat_set = set(categories)
        importance = (ctx.approved_business_importance or "medium").lower()
        is_provisional = True  # Pending reproduction & unverified scope keeps recommendation provisional

        factors = {
            "approved_business_importance": importance,
            "categories": list(categories),
            "evidence_strength": evidence_strength,
            "reproduction_status": "pending_reproduction",
            "isolated_occurrence_only": True,
        }

        if cat_set & {"automation_failure", "unknown_failure"} or evidence_strength == "insufficient":
            return SeverityRecommendationSchema(
                suggested_severity="informational",
                suggested_priority="informational",
                is_provisional=True,
                rationale=(
                    "Automation/inconclusive failure or insufficient evidence does not warrant application defect severity."
                ),
                factors_json=factors,
            )

        if cat_set & {"authentication_failure", "authorisation_failure", "persistence_behaviour_failure"}:
            sev: DefectSeverity = "critical" if importance == "critical" else "high"
            prio: DefectPriority = "p1_immediate" if importance in {"critical", "high"} else "p2_high"
            rationale = (
                "Suggested high/critical severity due to access-control, authentication, or data-persistence implications "
                "(provisional until Module 11 reproduction & business-impact confirmation)."
            )
        elif "backend_api_failure" in cat_set or "integration_failure" in cat_set:
            sev = "high" if importance in {"critical", "high"} else "medium"
            prio = "p2_high" if importance in {"critical", "high"} else "p3_medium"
            rationale = "Unexpected API/integration error disrupts workflow execution; single isolated run observed so far."
        elif cat_set & {"business_logic_failure", "frontend_failure", "validation_failure", "navigation_failure"}:
            sev = "high" if importance == "critical" else "medium"
            prio = "p2_high" if importance == "critical" else "p3_medium"
            rationale = "Functional/UI/validation defect observed cleanly against test assertions; marked provisional pending reproduction."
        else:
            sev = "low"
            prio = "p4_low"
            rationale = "Low-impact or performance/non-blocking issue observed in single execution."

        if importance == "medium" and not ctx.approved_requirement_refs:
            factors["missing_business_impact_metadata"] = True

        return SeverityRecommendationSchema(
            suggested_severity=sev,
            suggested_priority=prio,
            is_provisional=is_provisional,
            rationale=rationale,
            factors_json=factors,
        )


class RecommendationEngine:
    """Combines rule-based and validated LLM recommendations strictly tied to observed evidence."""

    @staticmethod
    def deduplicate_recommendations(
        det_recs: list[InvestigationRecommendationSchema],
        llm_recs: list[InvestigationRecommendationSchema],
        valid_evidence_ids: set[str],
    ) -> list[InvestigationRecommendationSchema]:
        merged: list[InvestigationRecommendationSchema] = []
        seen_titles: set[str] = set()
        for r in det_recs + llm_recs:
            clean_ids = [eid for eid in r.supporting_evidence_ids if eid in valid_evidence_ids]
            key = f"{r.target_layer}:{r.title.lower().strip()}"
            if key in seen_titles:
                continue
            seen_titles.add(key)
            merged.append(
                InvestigationRecommendationSchema(
                    title=r.title,
                    action_description=r.action_description,
                    target_layer=r.target_layer,
                    supporting_evidence_ids=clean_ids,
                    hypothesis_id=r.hypothesis_id,
                )
            )
        return merged[:8]
