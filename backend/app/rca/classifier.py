"""Deterministic classification, layer detection, hypothesis generation, and LLM gating."""

from app.core.config import Settings
from app.schemas.rca import (
    FailureCategory,
    FailureContextSchema,
    FailureLayer,
    InvestigationRecommendationSchema,
    MatchedRuleResultSchema,
    ObservedFactSchema,
    RootCauseHypothesisSchema,
)

_VERIFICATION_STEPS_BY_LAYER: dict[str, list[str]] = {
    "backend_api": [
        "Inspect server API logs and stack traces around the failing endpoint and request timestamp.",
        "Replay the request against the API endpoint with the captured parameters in a staging environment.",
    ],
    "database_or_persistence": [
        "Verify database transaction commit behaviour and schema constraints for the affected entity.",
        "Check whether the reload query fetches fresh state without stale read-cache hits.",
    ],
    "frontend_application_logic": [
        "Inspect client-side error handling, state updates, and browser console stack traces.",
        "Check whether failed network responses are silently ignored when rendering UI confirmation banners.",
    ],
    "user_interface": [
        "Inspect rendered DOM attributes, validation feedback bindings, and component visibility conditions.",
    ],
    "network": [
        "Verify DNS resolution, TLS/connection health, reverse proxy timeouts, and CORS headers.",
    ],
    "external_integration": [
        "Check upstream third-party service availability, API credentials/quotas, and timeout handling.",
    ],
    "authentication": [
        "Verify session/token issuance, expiry configuration, cookie attributes, and redirect URI rules.",
    ],
    "authorisation": [
        "Verify role-based access control (RBAC) policies and test-account permissions for this route.",
    ],
    "business_logic": [
        "Compare server/client domain calculation rules against the approved business requirement specification.",
    ],
    "test_automation_infrastructure": [
        "Inspect locator stability and test precondition/session setup without creating an application bug report.",
    ],
    "environment": [
        "Check target server health, local/allowed origin policy, and execution runtime capacity.",
    ],
    "unknown": [
        "Re-run execution with verbose tracing/screenshots enabled to gather diagnostic telemetry.",
    ],
}


class FailureClassifier:
    """Aggregates deterministic rule outputs into structured FailureCategory & FailureLayer sets."""

    def classify(
        self,
        ctx: FailureContextSchema,
        rule_results: list[MatchedRuleResultSchema],
    ) -> dict[str, object]:
        categories: list[FailureCategory] = []
        observed_layers: list[FailureLayer] = []
        suspected_layers: list[FailureLayer] = []
        observed_facts: list[ObservedFactSchema] = []
        known_limitations = list(ctx.known_limitations)

        fact_idx = 0
        for rr in rule_results:
            for c in rr.failure_categories:
                if c not in categories:
                    categories.append(c)
            if rr.observed_location_layer not in observed_layers and rr.observed_location_layer != "unknown":
                observed_layers.append(rr.observed_location_layer)
            for lay in rr.suspected_layers:
                if lay not in suspected_layers:
                    suspected_layers.append(lay)
            for kl in rr.known_limitations:
                if kl not in known_limitations:
                    known_limitations.append(kl)
            for stmt in rr.observed_facts:
                fact_idx += 1
                observed_facts.append(
                    ObservedFactSchema(
                        fact_id=f"fact_{fact_idx}",
                        statement=stmt,
                        observed_layer=rr.observed_location_layer,
                        evidence_ids=list(rr.supporting_evidence_ids[:6]),
                        verified=bool(rr.supporting_evidence_ids),
                    )
                )

        if not categories:
            categories = ["unknown_failure"]
        if not observed_layers:
            observed_layers = ["unknown"]
        if not suspected_layers:
            suspected_layers = ["unknown"]

        is_only_infra = (
            set(categories).issubset({"automation_failure", "environment_failure", "unknown_failure"})
        )
        eligible_for_defect = bool(
            ctx.original_test_outcome == "failed"
            and not is_only_infra
            and len(ctx.failed_assertions) + len([n for n in ctx.relevant_network_events if n.get("status_category") != "success"]) + len(ctx.relevant_console_errors) > 0
        )

        return {
            "categories": categories,
            "observed_layers": observed_layers,
            "suspected_layers": suspected_layers,
            "observed_facts": observed_facts,
            "known_limitations": known_limitations,
            "eligible_for_defect_draft": eligible_for_defect,
        }


class HypothesisGenerator:
    """Generates bounded, falsifiable deterministic root cause hypotheses and investigation steps."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def generate_deterministic(
        self,
        ctx: FailureContextSchema,
        rule_results: list[MatchedRuleResultSchema],
    ) -> tuple[list[RootCauseHypothesisSchema], list[InvestigationRecommendationSchema]]:
        hypotheses: list[RootCauseHypothesisSchema] = []
        recommendations: list[InvestigationRecommendationSchema] = []
        seen_layers: set[str] = set()

        for rr in rule_results:
            if rr.rule_id == "rule_insufficient_evidence":
                continue
            for lay in rr.suspected_layers:
                if len(hypotheses) >= self.settings.RCA_MAX_HYPOTHESES:
                    break
                if lay in seen_layers and len(rr.suspected_layers) > 1:
                    continue
                seen_layers.add(lay)
                h_id = f"hyp_det_{len(hypotheses) + 1}"
                verify_steps = list(_VERIFICATION_STEPS_BY_LAYER.get(lay, _VERIFICATION_STEPS_BY_LAYER["unknown"]))
                strength = (
                    "contradictory"
                    if rr.contradicting_evidence_ids
                    else ("strong" if len(rr.supporting_evidence_ids) >= 2 else ("moderate" if rr.supporting_evidence_ids else "weak"))
                )
                hypotheses.append(
                    RootCauseHypothesisSchema(
                        hypothesis_id=h_id,
                        description=f"[{rr.rule_name}] Suspected {lay.replace('_', ' ')} issue: {rr.summary}",
                        suspected_failure_layer=lay,
                        supporting_evidence_ids=list(rr.supporting_evidence_ids[:8]),
                        contradicting_evidence_ids=list(rr.contradicting_evidence_ids[:4]),
                        missing_evidence=list(ctx.missing_evidence[:4]),
                        evidence_strength=strength,  # type: ignore[arg-type]
                        recommended_verification_steps=verify_steps,
                        origin="deterministic",
                        validated=True,
                        rank_order=len(hypotheses) + 1,
                    )
                )
                if rr.supporting_evidence_ids:
                    recommendations.append(
                        InvestigationRecommendationSchema(
                            title=f"Investigate {lay.replace('_', ' ')}",
                            action_description=verify_steps[0],
                            target_layer=lay,
                            supporting_evidence_ids=list(rr.supporting_evidence_ids[:5]),
                            hypothesis_id=h_id,
                        )
                    )

        return hypotheses, recommendations

    def should_invoke_llm(
        self,
        *,
        ctx: FailureContextSchema,
        rule_results: list[MatchedRuleResultSchema],
        suspected_layers: list[FailureLayer],
        eligible_for_defect_draft: bool,
        allow_llm: bool,
    ) -> tuple[bool, str]:
        """Decide deterministically whether bounded Groq invocation adds genuine diagnostic value."""
        if not allow_llm or not self.settings.RCA_LLM_ENABLED:
            return False, "LLM analysis disabled by policy/configuration."
        if ctx.original_test_outcome in {"automation_error", "blocked", "skipped", "cancelled"}:
            return False, f"Execution outcome '{ctx.original_test_outcome}' does not warrant LLM defect analysis."
        if not ctx.failed_assertions and not ctx.relevant_network_events and not ctx.relevant_console_errors and not ctx.failed_steps:
            return False, "Insufficient raw evidence (abstain deterministically without spending LLM tokens)."
        if not eligible_for_defect_draft and not any(r.rule_id == "rule_insufficient_evidence" for r in rule_results):
            return False, "Rule engine conclusively categorized non-defect outcome."

        if ctx.contradictory_evidence:
            return True, "Contradictory UI vs backend/network evidence requires disambiguation."
        if len(suspected_layers) >= 2:
            return True, "Multiple plausible failure layers detected."
        if any(r.requires_llm_disambiguation for r in rule_results):
            return True, "Rule flagged complex assertion or API/business ambiguity."
        if any(r.rule_id == "rule_insufficient_evidence" for r in rule_results) and ctx.valid_evidence_ids:
            return True, "Deterministic rules inconclusive despite available telemetry."
        return False, "Deterministic rule engine produced unambiguous classification."
