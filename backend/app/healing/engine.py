"""Module 8 three-level AI-powered self-healing orchestrator integrated with BaseRecoveryStrategy."""

import time
from typing import Any
import uuid

from sqlalchemy.orm import Session

from app.agents.recovery import BaseRecoveryStrategy, DeterministicRecoveryStrategy, RecoveryDecision
from app.core.config import Settings
from app.database.session import SessionLocal
from app.healing.candidate_generator import CandidateGenerator
from app.healing.deterministic_recovery import DeterministicLocatorRecovery
from app.healing.failure_analyzer import FailureAnalyzer
from app.healing.fingerprinter import ElementFingerprinter, locator_key
from app.healing.llm_selector import LLMCandidateSelector
from app.healing.memory import HealingMemoryService
from app.healing.ranker import CandidateRanker
from app.healing.similarity import SimilarityEngine
from app.healing.validator import HealingValidator
from app.llm.service import LLMCallBudget, LLMService
from app.models.healing import (
    ExecutionLocatorOverride,
    HealingApprovalRecord,
    HealingAttempt,
    HealingCandidateRecord,
)
from app.schemas.browser import LocatorSpec
from app.schemas.healing import HealingCandidate, HealingEvidenceBundle


class SelfHealingEngine(BaseRecoveryStrategy):
    """
    Bounded three-level self-healing engine:
      Level 1: Verified Healing Memory -> Alt Locators -> Fresh Deterministic Recovery
      Level 2: Candidate Generation + RapidFuzz Multi-Feature Similarity + Ranking
      Level 3: Optional Bounded Groq Candidate Selection
    """

    def __init__(
        self,
        settings: Settings,
        *,
        llm_service: LLMService | None = None,
    ) -> None:
        self.settings = settings
        self.llm_service = llm_service
        self.fingerprinter = ElementFingerprinter()
        self.analyzer = FailureAnalyzer()
        self.det_recovery = DeterministicLocatorRecovery(self.fingerprinter)
        self.candidate_gen = CandidateGenerator(self.fingerprinter)
        self.similarity = SimilarityEngine()
        self.ranker = CandidateRanker(settings)
        self.llm_selector = LLMCandidateSelector(settings, llm_service)
        self.validator = HealingValidator(settings)
        self._fallback = DeterministicRecoveryStrategy()

    async def attempt_recovery(
        self,
        *,
        browser_adapter: Any,
        owner_id: str,
        browser_session_id: str | None,
        failure_category: str,
        step: dict[str, Any],
    ) -> RecoveryDecision:
        """Backward-compatible BaseRecoveryStrategy interface delegating with default metadata."""
        return await self.attempt_healing(
            browser_adapter=browser_adapter,
            owner_id=owner_id,
            browser_session_id=browser_session_id,
            failure_category=failure_category,
            step=step,
        )

    async def attempt_healing(
        self,
        *,
        browser_adapter: Any,
        owner_id: str,
        browser_session_id: str | None,
        failure_category: str,
        step: dict[str, Any],
        execution_id: str = "",
        application_id: str = "",
        test_plan_id: str = "",
        approved_version_id: str = "",
        test_case_id: str = "",
        test_case_risk_level: str = "low",
        latest_action_result: dict[str, Any] | None = None,
        prior_observation: dict[str, Any] | None = None,
        discovered_elements: dict[str, dict[str, Any]] | None = None,
        page_fingerprint: str | None = None,
        discovery_run_id: str | None = None,
        recent_network_events: list[dict[str, Any]] | None = None,
        action_healing_attempts: int = 0,
        test_healing_attempts: int = 0,
        execution_healing_attempts: int = 0,
        execution_llm_calls: int = 0,
        healing_enabled_override: bool | None = None,
        healing_llm_override: bool | None = None,
        attempt_number: int = 1,
    ) -> RecoveryDecision:
        """Run bounded three-level self-healing and persist attempt/candidates/evidence cleanly."""
        enabled = self.settings.HEALING_ENABLED if healing_enabled_override is None else healing_enabled_override
        if not enabled:
            base = await self._fallback.attempt_recovery(
                browser_adapter=browser_adapter,
                owner_id=owner_id,
                browser_session_id=browser_session_id,
                failure_category=failure_category,
                step=step,
            )
            return base

        t0 = time.perf_counter()
        action = str(step.get("action") or "")
        step_order = int(step.get("step_order") or 0)
        original_loc = dict(step.get("locator") or {})
        orig_fp = self.fingerprinter.from_step_and_context(
            step=step,
            discovered_elements=discovered_elements,
            prior_observation=prior_observation,
            page_url=(prior_observation or {}).get("url"),
        )

        # 0. Policy limits check
        if (
            action_healing_attempts >= self.settings.HEALING_MAX_ATTEMPTS_PER_ACTION
            or test_healing_attempts >= self.settings.HEALING_MAX_ATTEMPTS_PER_TEST
            or execution_healing_attempts >= self.settings.HEALING_MAX_ATTEMPTS_PER_EXECUTION
        ):
            return self._record_and_return(
                execution_id=execution_id,
                application_id=application_id,
                test_plan_id=test_plan_id,
                approved_version_id=approved_version_id,
                owner_id=owner_id,
                test_case_id=test_case_id,
                step_order=step_order,
                attempt_number=attempt_number,
                action=action,
                failure_category=failure_category,
                healing_level="none",
                strategy_name="healing_limit_reached",
                decision_category="candidate_rejected",
                status="blocked",
                original_locator=original_loc,
                proposed_locator=None,
                orig_fp=orig_fp,
                selected_fp=None,
                candidates=[],
                evidence=HealingEvidenceBundle(
                    failure_category=failure_category,
                    error_code=(latest_action_result or {}).get("error_code"),
                    failure_message="Self-healing attempt limit reached.",
                    original_locator=original_loc,
                ),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                recovered=False,
                should_retry=False,
                message="Self-healing limit reached (action/test/execution bound).",
            )

        # 1. Failure eligibility & uncertain-mutation safety gate
        analysis = self.analyzer.analyze(
            failure_category=failure_category,
            step=step,
            latest_action_result=latest_action_result,
            recent_network_events=recent_network_events,
            require_approval_for_state_changes=self.settings.HEALING_REQUIRE_APPROVAL_FOR_STATE_CHANGES,
        )

        if failure_category == "browser_crash" or not browser_session_id:
            mutating_http = [
                ev
                for ev in (recent_network_events or [])
                if str(ev.get("method") or "").upper() in {"POST", "PUT", "PATCH", "DELETE"}
            ]
            if analysis.uncertain_side_effect and mutating_http:
                return self._record_and_return(
                    execution_id=execution_id,
                    application_id=application_id,
                    test_plan_id=test_plan_id,
                    approved_version_id=approved_version_id,
                    owner_id=owner_id,
                    test_case_id=test_case_id,
                    step_order=step_order,
                    attempt_number=attempt_number,
                    action=action,
                    failure_category=failure_category,
                    healing_level="none",
                    strategy_name="uncertain_side_effect_guard",
                    decision_category="human_review_required",
                    status="inconclusive",
                    original_locator=original_loc,
                    proposed_locator=None,
                    orig_fp=orig_fp,
                    selected_fp=None,
                    candidates=[],
                    evidence=HealingEvidenceBundle(
                        failure_category=failure_category,
                        error_code=(latest_action_result or {}).get("error_code"),
                        failure_message=analysis.reason,
                        original_locator=original_loc,
                    ),
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                    recovered=False,
                    should_retry=False,
                    message=analysis.reason,
                )
            base = await self._fallback.attempt_recovery(
                browser_adapter=browser_adapter,
                owner_id=owner_id,
                browser_session_id=browser_session_id,
                failure_category=failure_category,
                step=step,
            )
            return base

        if not analysis.eligible:
            status_val = (
                "inconclusive"
                if analysis.uncertain_side_effect
                else ("not_recoverable" if failure_category == "assertion_failure" else "blocked")
            )
            return self._record_and_return(
                execution_id=execution_id,
                application_id=application_id,
                test_plan_id=test_plan_id,
                approved_version_id=approved_version_id,
                owner_id=owner_id,
                test_case_id=test_case_id,
                step_order=step_order,
                attempt_number=attempt_number,
                action=action,
                failure_category=failure_category,
                healing_level="none",
                strategy_name="non_healable_guard",
                decision_category="candidate_rejected",
                status=status_val,
                original_locator=original_loc,
                proposed_locator=None,
                orig_fp=orig_fp,
                selected_fp=None,
                candidates=[],
                evidence=HealingEvidenceBundle(
                    failure_category=failure_category,
                    error_code=(latest_action_result or {}).get("error_code"),
                    failure_message=analysis.reason,
                    original_locator=original_loc,
                ),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                recovered=False,
                should_retry=False,
                message=analysis.reason,
            )

        # 2. Capture before screenshot & fresh page observation
        before_shot: dict[str, Any] | None = None
        if hasattr(browser_adapter, "capture_screenshot"):
            try:
                before_shot = await browser_adapter.capture_screenshot(
                    browser_session_id, owner_id=owner_id, screenshot_type="viewport"
                )
            except Exception:
                before_shot = None

        live_obs = await browser_adapter.observe(browser_session_id, owner_id=owner_id)
        curr_url = live_obs.get("url")
        curr_title = live_obs.get("title")

        # Refresh page_url context on fingerprint if unset
        if not orig_fp.page_url and curr_url:
            orig_fp = orig_fp.model_copy(update={"page_url": curr_url})

        # 3. Level 1a: Verified Healing Memory lookup + live revalidation
        if self.settings.HEALING_MEMORY_ENABLED and application_id:
            with SessionLocal() as db:
                mem_svc = HealingMemoryService(db, self.settings)
                mem_map, mem_spec, mem_notes = await mem_svc.lookup_and_revalidate(
                    browser_adapter=browser_adapter,
                    browser_session_id=browser_session_id,
                    owner_id=owner_id,
                    application_id=application_id,
                    original_locator=original_loc,
                    original_fingerprint=orig_fp,
                    action=action,
                    current_page_url=curr_url,
                    page_fingerprint=page_fingerprint,
                )
                db.commit()
                if mem_map is not None and mem_spec is not None:
                    prop_loc = mem_spec.model_dump(exclude_none=True)
                    sel_fp_dict = dict(mem_map.replacement_fingerprint_json or {})
                    return self._record_and_return(
                        execution_id=execution_id,
                        application_id=application_id,
                        test_plan_id=test_plan_id,
                        approved_version_id=approved_version_id,
                        owner_id=owner_id,
                        test_case_id=test_case_id,
                        step_order=step_order,
                        attempt_number=attempt_number,
                        action=action,
                        failure_category=failure_category,
                        healing_level="level1_memory",
                        strategy_name="verified_healing_memory",
                        decision_category="auto_eligible",
                        status="healed_pending_verification",
                        original_locator=original_loc,
                        proposed_locator=prop_loc,
                        orig_fp=orig_fp,
                        selected_fp=sel_fp_dict,
                        candidates=[],
                        evidence=HealingEvidenceBundle(
                            failure_category=failure_category,
                            error_code=(latest_action_result or {}).get("error_code"),
                            failure_message=(latest_action_result or {}).get("error_message") or "Locator failure",
                            page_url=curr_url,
                            page_title=curr_title,
                            original_locator=original_loc,
                            proposed_locator=prop_loc,
                            before_screenshot=before_shot,
                            validation_passed=True,
                        ),
                        confidence_score=0.98,
                        memory_mapping_id=mem_map.id,
                        duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                        recovered=True,
                        should_retry=True,
                        requires_approval=self._needs_hitl_approval(
                            step=step,
                            risk_level=test_case_risk_level,
                            decision_category="auto_eligible",
                            confidence=0.98,
                        ),
                        message=f"Reused verified healing memory mapping '{mem_map.id}'.",
                    )

        # 4. Level 1b: Alternative locators + Fresh deterministic locator recovery
        det_hit = await self.det_recovery.attempt(
            browser_adapter=browser_adapter,
            browser_session_id=browser_session_id,
            owner_id=owner_id,
            step=step,
            fingerprint=orig_fp,
            failure_category=failure_category,
        )
        if det_hit is not None:
            prop_loc = dict(det_hit["locator"])
            prop_spec = LocatorSpec(**prop_loc)
            val = await self.validator.validate_before_execution(
                browser_adapter=browser_adapter,
                browser_session_id=browser_session_id,
                owner_id=owner_id,
                proposed_locator=prop_spec,
                original_fingerprint=orig_fp,
                candidate_fingerprint=None,
                action=action,
                current_page_url=curr_url,
            )
            if val.valid:
                conf = float(det_hit["confidence"])
                req_appr = self._needs_hitl_approval(
                    step=step,
                    risk_level=test_case_risk_level,
                    decision_category="auto_eligible",
                    confidence=conf,
                )
                sel_fp = self.fingerprinter.from_observed_element(
                    {
                        **val.element_state,
                        "tag": val.element_state.get("tag") or orig_fp.html_tag,
                        "role": orig_fp.semantic_role,
                        "accessible_name": orig_fp.accessible_name,
                        "label": orig_fp.associated_label,
                        "form_context": orig_fp.form_context,
                        "value_redacted": orig_fp.is_sensitive,
                    },
                    page_url=curr_url,
                    action_intent=orig_fp.original_action_intent,
                ).model_dump(mode="json")
                return self._record_and_return(
                    execution_id=execution_id,
                    application_id=application_id,
                    test_plan_id=test_plan_id,
                    approved_version_id=approved_version_id,
                    owner_id=owner_id,
                    test_case_id=test_case_id,
                    step_order=step_order,
                    attempt_number=attempt_number,
                    action=action,
                    failure_category=failure_category,
                    healing_level=str(det_hit["healing_level"]),
                    strategy_name=str(det_hit["strategy_name"]),
                    decision_category="auto_eligible",
                    status="awaiting_approval" if req_appr else "healed_pending_verification",
                    original_locator=original_loc,
                    proposed_locator=prop_loc,
                    orig_fp=orig_fp,
                    selected_fp=sel_fp,
                    candidates=[],
                    evidence=HealingEvidenceBundle(
                        failure_category=failure_category,
                        error_code=(latest_action_result or {}).get("error_code"),
                        failure_message=(latest_action_result or {}).get("error_message") or "Locator failure",
                        page_url=curr_url,
                        page_title=curr_title,
                        original_locator=original_loc,
                        proposed_locator=prop_loc,
                        before_screenshot=before_shot,
                        validation_passed=True,
                    ),
                    confidence_score=conf,
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                    recovered=True,
                    should_retry=(not req_appr),
                    requires_approval=req_appr,
                    message=str(det_hit["message"]),
                )

        # Enforce max recovery duration before heavy candidate scoring / LLM
        if (time.perf_counter() - t0) >= self.settings.HEALING_MAX_DURATION_SECONDS:
            return self._timeout_decision(
                execution_id=execution_id,
                application_id=application_id,
                test_plan_id=test_plan_id,
                approved_version_id=approved_version_id,
                owner_id=owner_id,
                test_case_id=test_case_id,
                step_order=step_order,
                attempt_number=attempt_number,
                action=action,
                failure_category=failure_category,
                original_loc=original_loc,
                orig_fp=orig_fp,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        # 5. Level 2: Candidate Generation + Multi-feature RapidFuzz Similarity + Ranking
        raw_cands = await self.candidate_gen.generate_candidates(
            browser_adapter=browser_adapter,
            browser_session_id=browser_session_id,
            owner_id=owner_id,
            observation=live_obs,
            original_fingerprint=orig_fp,
            action=action,
            max_candidates=self.settings.HEALING_MAX_CANDIDATES,
        )
        scored_candidates: list[HealingCandidate] = []
        for idx, c in enumerate(raw_cands, start=1):
            fp = c["fingerprint"]
            rejs = list(c.get("rejection_reasons") or [])
            bd = self.similarity.score_candidate(
                original=orig_fp,
                candidate=fp,
                cand_unique=bool(c.get("unique_on_page")),
                cand_rejections=rejs,
            )
            scored_candidates.append(
                HealingCandidate(
                    candidate_id=c["candidate_id"],
                    fingerprint=fp,
                    proposed_locator=c["proposed_locator"],
                    score_breakdown=bd,
                    rank=idx,
                    unique_on_page=bool(c.get("unique_on_page")),
                    is_compatible=bd.hard_gate_passed,
                    rejection_reasons=rejs,
                )
            )

        llm_enabled = (
            self.settings.HEALING_LLM_ENABLED if healing_llm_override is None else healing_llm_override
        ) and self.llm_service is not None
        ranked = self.ranker.rank_and_evaluate(scored_candidates, llm_enabled=llm_enabled)
        ranked_cands = ranked.ranked_candidates

        # 6. Level 3: Optional Bounded LLM-Assisted Disambiguation if required
        llm_calls_delta = 0
        llm_tokens_delta = 0
        llm_rec_dict: dict[str, Any] | None = None
        final_candidate = ranked.selected_candidate
        final_category = ranked.decision_category
        final_level = "level2_similarity"
        final_strategy = "rapidfuzz_similarity_ranking"
        final_message = ranked.reason

        if (
            ranked.decision_category == "llm_recommendation_required"
            and llm_enabled
            and (time.perf_counter() - t0) < self.settings.HEALING_MAX_DURATION_SECONDS
        ):
            rem_healing_calls = max(0, self.settings.HEALING_MAX_LLM_CALLS - execution_llm_calls)
            rem_agent_calls = max(0, self.settings.AGENT_MAX_LLM_CALLS - execution_llm_calls)
            allowed_calls = min(rem_healing_calls, rem_agent_calls)
            if allowed_calls > 0:
                budget = LLMCallBudget(max_calls=allowed_calls)
                llm_out, matched_cand, llm_calls_delta, llm_tokens_delta, _ = await self.llm_selector.select_candidate(
                    original_fingerprint=orig_fp,
                    action=action,
                    page_context={"url": curr_url, "title": curr_title},
                    candidates=ranked_cands,
                    budget=budget,
                )
                llm_rec_dict = llm_out.model_dump(mode="json")
                if llm_out.decision == "select_candidate" and matched_cand is not None:
                    final_candidate = matched_cand
                    final_level = "level3_llm_assisted"
                    final_strategy = "llm_candidate_selection"
                    final_message = f"LLM selected candidate '{matched_cand.candidate_id}': {llm_out.rationale}"
                    final_category = (
                        "human_review_required"
                        if self._needs_hitl_approval(
                            step=step,
                            risk_level=test_case_risk_level,
                            decision_category="additional_validation_required",
                            confidence=matched_cand.score_breakdown.weighted_score,
                        )
                        else "additional_validation_required"
                    )
                elif llm_out.decision in {"recommend_human_review", "request_clarification"}:
                    final_candidate = matched_cand or (ranked_cands[0] if ranked_cands and ranked_cands[0].is_compatible else None)
                    final_level = "level3_llm_assisted"
                    final_strategy = "llm_human_review"
                    final_category = "human_review_required"
                    final_message = f"LLM recommended review ({llm_out.decision}): {llm_out.rationale}"
                else:
                    final_candidate = None
                    final_level = "level3_llm_assisted"
                    final_strategy = "llm_abstained"
                    final_category = "candidate_rejected"
                    final_message = f"LLM abstained: {llm_out.rationale}"

        # 7. Reject or pause when no validated automatic candidate exists
        if final_category == "candidate_rejected" or final_candidate is None:
            return self._record_and_return(
                execution_id=execution_id,
                application_id=application_id,
                test_plan_id=test_plan_id,
                approved_version_id=approved_version_id,
                owner_id=owner_id,
                test_case_id=test_case_id,
                step_order=step_order,
                attempt_number=attempt_number,
                action=action,
                failure_category=failure_category,
                healing_level=final_level if llm_rec_dict else "level2_similarity",
                strategy_name=final_strategy,
                decision_category="candidate_rejected",
                status="inconclusive" if ranked.ambiguous_tie else "failed",
                original_locator=original_loc,
                proposed_locator=None,
                orig_fp=orig_fp,
                selected_fp=None,
                candidates=ranked_cands,
                evidence=HealingEvidenceBundle(
                    failure_category=failure_category,
                    error_code=(latest_action_result or {}).get("error_code"),
                    failure_message=(latest_action_result or {}).get("error_message") or final_message,
                    page_url=curr_url,
                    page_title=curr_title,
                    original_locator=original_loc,
                    before_screenshot=before_shot,
                    candidate_count=len(ranked_cands),
                    validation_passed=False,
                    validation_errors=[final_message],
                ),
                confidence_score=ranked.top_score if ranked_cands else 0.0,
                score_margin=ranked.score_margin,
                llm_used=(llm_rec_dict is not None),
                llm_calls_used=llm_calls_delta,
                llm_tokens_used=llm_tokens_delta,
                llm_recommendation=llm_rec_dict,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                recovered=False,
                should_retry=False,
                message=final_message,
            )

        # 8. Deterministic live pre-execution healing validation
        prop_spec = final_candidate.proposed_locator
        prop_loc = prop_spec.model_dump(exclude_none=True)
        val_res = await self.validator.validate_before_execution(
            browser_adapter=browser_adapter,
            browser_session_id=browser_session_id,
            owner_id=owner_id,
            proposed_locator=prop_spec,
            original_fingerprint=orig_fp,
            candidate_fingerprint=final_candidate.fingerprint,
            action=action,
            current_page_url=curr_url,
        )
        if not val_res.valid:
            return self._record_and_return(
                execution_id=execution_id,
                application_id=application_id,
                test_plan_id=test_plan_id,
                approved_version_id=approved_version_id,
                owner_id=owner_id,
                test_case_id=test_case_id,
                step_order=step_order,
                attempt_number=attempt_number,
                action=action,
                failure_category=failure_category,
                healing_level=final_level,
                strategy_name=final_strategy,
                decision_category="candidate_rejected",
                status="blocked",
                original_locator=original_loc,
                proposed_locator=prop_loc,
                orig_fp=orig_fp,
                selected_fp=final_candidate.fingerprint.model_dump(mode="json"),
                candidates=ranked_cands,
                evidence=HealingEvidenceBundle(
                    failure_category=failure_category,
                    error_code=(latest_action_result or {}).get("error_code"),
                    failure_message="; ".join(val_res.errors),
                    page_url=curr_url,
                    page_title=curr_title,
                    original_locator=original_loc,
                    proposed_locator=prop_loc,
                    before_screenshot=before_shot,
                    candidate_count=len(ranked_cands),
                    validation_passed=False,
                    validation_errors=val_res.errors,
                ),
                confidence_score=final_candidate.score_breakdown.weighted_score,
                score_margin=ranked.score_margin,
                llm_used=(llm_rec_dict is not None),
                llm_calls_used=llm_calls_delta,
                llm_tokens_used=llm_tokens_delta,
                llm_recommendation=llm_rec_dict,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                recovered=False,
                should_retry=False,
                message=f"Healing validation failed: {'; '.join(val_res.errors)}",
            )

        needs_approval = (
            final_category == "human_review_required"
            or self._needs_hitl_approval(
                step=step,
                risk_level=test_case_risk_level,
                decision_category=final_category,
                confidence=final_candidate.score_breakdown.weighted_score,
            )
        )

        return self._record_and_return(
            execution_id=execution_id,
            application_id=application_id,
            test_plan_id=test_plan_id,
            approved_version_id=approved_version_id,
            owner_id=owner_id,
            test_case_id=test_case_id,
            step_order=step_order,
            attempt_number=attempt_number,
            action=action,
            failure_category=failure_category,
            healing_level=final_level,
            strategy_name=final_strategy,
            decision_category=final_category,
            status="awaiting_approval" if needs_approval else "healed_pending_verification",
            original_locator=original_loc,
            proposed_locator=prop_loc,
            orig_fp=orig_fp,
            selected_fp=final_candidate.fingerprint.model_dump(mode="json"),
            candidates=ranked_cands,
            evidence=HealingEvidenceBundle(
                failure_category=failure_category,
                error_code=(latest_action_result or {}).get("error_code"),
                failure_message=(latest_action_result or {}).get("error_message") or "Locator failure",
                page_url=curr_url,
                page_title=curr_title,
                original_locator=original_loc,
                proposed_locator=prop_loc,
                before_screenshot=before_shot,
                candidate_count=len(ranked_cands),
                validation_passed=True,
            ),
            confidence_score=final_candidate.score_breakdown.weighted_score,
            score_margin=ranked.score_margin,
            llm_used=(llm_rec_dict is not None),
            llm_calls_used=llm_calls_delta,
            llm_tokens_used=llm_tokens_delta,
            llm_recommendation=llm_rec_dict,
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            recovered=True,
            should_retry=(not needs_approval),
            requires_approval=needs_approval,
            message=final_message,
        )

    def _needs_hitl_approval(
        self,
        *,
        step: dict[str, Any],
        risk_level: str,
        decision_category: str,
        confidence: float,
    ) -> bool:
        if decision_category == "human_review_required":
            return True
        if not self.settings.HEALING_REQUIRE_APPROVAL_FOR_STATE_CHANGES:
            return False
        if not self.analyzer.is_state_changing_action(step):
            return False
        if risk_level in {"high", "restricted"}:
            return True
        # Require human approval on low-confidence heuristic state-changing substitutions (< LLM band or below auto when explicitly not auto/LLM)
        if confidence < self.settings.HEALING_LLM_THRESHOLD:
            return True
        return False

    def _timeout_decision(self, **kwargs: Any) -> RecoveryDecision:
        return self._record_and_return(
            execution_id=kwargs["execution_id"],
            application_id=kwargs["application_id"],
            test_plan_id=kwargs["test_plan_id"],
            approved_version_id=kwargs["approved_version_id"],
            owner_id=kwargs["owner_id"],
            test_case_id=kwargs["test_case_id"],
            step_order=kwargs["step_order"],
            attempt_number=kwargs["attempt_number"],
            action=kwargs["action"],
            failure_category=kwargs["failure_category"],
            healing_level="none",
            strategy_name="healing_timeout",
            decision_category="candidate_rejected",
            status="inconclusive",
            original_locator=kwargs["original_loc"],
            proposed_locator=None,
            orig_fp=kwargs["orig_fp"],
            selected_fp=None,
            candidates=[],
            evidence=HealingEvidenceBundle(
                failure_category=kwargs["failure_category"],
                failure_message="Self-healing duration limit exceeded.",
                original_locator=kwargs["original_loc"],
            ),
            duration_ms=kwargs["duration_ms"],
            recovered=False,
            should_retry=False,
            message="Self-healing duration limit exceeded.",
        )

    def _record_and_return(
        self,
        *,
        execution_id: str,
        application_id: str,
        test_plan_id: str,
        approved_version_id: str,
        owner_id: str,
        test_case_id: str,
        step_order: int,
        attempt_number: int,
        action: str,
        failure_category: str,
        healing_level: str,
        strategy_name: str,
        decision_category: str,
        status: str,
        original_locator: dict[str, Any],
        proposed_locator: dict[str, Any] | None,
        orig_fp: Any,
        selected_fp: dict[str, Any] | None,
        candidates: list[HealingCandidate],
        evidence: HealingEvidenceBundle,
        duration_ms: float,
        recovered: bool,
        should_retry: bool,
        requires_approval: bool = False,
        confidence_score: float | None = None,
        score_margin: float | None = None,
        llm_used: bool = False,
        llm_calls_used: int = 0,
        llm_tokens_used: int = 0,
        llm_recommendation: dict[str, Any] | None = None,
        memory_mapping_id: str | None = None,
        message: str = "",
    ) -> RecoveryDecision:
        attempt_id: str | None = None
        if execution_id:
            idem_key = f"{test_case_id}:{step_order}:heal:{attempt_number}"
            with SessionLocal() as db:
                existing = (
                    db.query(HealingAttempt)
                    .filter(
                        HealingAttempt.execution_id == execution_id,
                        HealingAttempt.idempotency_key == idem_key,
                    )
                    .first()
                )
                if existing is not None:
                    attempt_id = existing.id
                else:
                    attempt_id = uuid.uuid4().hex
                    row = HealingAttempt(
                        id=attempt_id,
                        execution_id=execution_id,
                        application_id=application_id or "unknown",
                        test_plan_id=test_plan_id or "unknown",
                        approved_version_id=approved_version_id or "unknown",
                        owner_id=owner_id,
                        test_case_id=test_case_id or "unknown",
                        step_order=step_order,
                        idempotency_key=idem_key,
                        action=action,
                        failure_category=failure_category,
                        healing_level=healing_level,
                        strategy_name=strategy_name,
                        decision_category=decision_category,
                        status=status,
                        confidence_score=confidence_score,
                        score_margin=score_margin,
                        llm_used=llm_used,
                        llm_calls_used=llm_calls_used,
                        llm_tokens_used=llm_tokens_used,
                        llm_recommendation_json=llm_recommendation,
                        memory_mapping_id=memory_mapping_id,
                        original_locator_key=locator_key(original_locator),
                        original_locator_json=original_locator,
                        proposed_locator_json=proposed_locator,
                        original_fingerprint_json=orig_fp.model_dump(mode="json"),
                        selected_fingerprint_json=selected_fp,
                        evidence_json=evidence.model_dump(mode="json"),
                        requires_approval=requires_approval,
                        approval_status="pending" if requires_approval else "not_required",
                        verification_status="pending" if recovered else "unverified",
                        duration_ms=duration_ms,
                        message=message,
                    )
                    db.add(row)
                    db.flush()

                    for c in candidates:
                        is_sel = bool(
                            proposed_locator
                            and c.proposed_locator.model_dump(exclude_none=True) == proposed_locator
                        )
                        db.add(
                            HealingCandidateRecord(
                                healing_attempt_id=attempt_id,
                                candidate_id=c.candidate_id,
                                rank=c.rank,
                                weighted_score=c.score_breakdown.weighted_score,
                                hard_gate_passed=c.score_breakdown.hard_gate_passed,
                                unique_on_page=c.unique_on_page,
                                is_compatible=c.is_compatible,
                                selected=is_sel,
                                proposed_locator_json=c.proposed_locator.model_dump(exclude_none=True),
                                fingerprint_json=c.fingerprint.model_dump(mode="json"),
                                score_breakdown_json=c.score_breakdown.model_dump(mode="json"),
                                rejection_reasons_json=list(c.rejection_reasons),
                            )
                        )

                    if proposed_locator is not None and not requires_approval:
                        # Record temporary execution-scoped override without touching immutable TestPlanVersion
                        existing_ov = (
                            db.query(ExecutionLocatorOverride)
                            .filter(
                                ExecutionLocatorOverride.execution_id == execution_id,
                                ExecutionLocatorOverride.test_case_id == test_case_id,
                                ExecutionLocatorOverride.step_order == step_order,
                            )
                            .first()
                        )
                        if existing_ov is not None:
                            existing_ov.healing_attempt_id = attempt_id
                            existing_ov.override_locator_json = proposed_locator
                            existing_ov.verified = False
                        else:
                            db.add(
                                ExecutionLocatorOverride(
                                    execution_id=execution_id,
                                    healing_attempt_id=attempt_id,
                                    approved_version_id=approved_version_id or "unknown",
                                    test_case_id=test_case_id or "unknown",
                                    step_order=step_order,
                                    original_locator_json=original_locator,
                                    override_locator_json=proposed_locator,
                                    verified=False,
                                )
                            )

                    if requires_approval and proposed_locator is not None:
                        db.add(
                            HealingApprovalRecord(
                                healing_attempt_id=attempt_id,
                                execution_id=execution_id,
                                owner_id=owner_id,
                                status="pending",
                            )
                        )

                    db.commit()

        return RecoveryDecision(
            strategy_name=strategy_name,
            recovered=recovered,
            should_retry_step=should_retry,
            message=message,
            healing_attempt_id=attempt_id,
            override_locator=proposed_locator,
            requires_approval=requires_approval,
            decision_category=decision_category,
            healing_level=healing_level,
            llm_calls_used=llm_calls_used,
            llm_tokens_used=llm_tokens_used,
            confidence_score=confidence_score,
            score_margin=score_margin,
            evidence=evidence.model_dump(mode="json"),
            outcome_status=status,
        )
