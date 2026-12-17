"""Service layer for Module 8 healing inspection, approvals, mapping invalidation, metrics, and draft plan revisions."""

import uuid

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    ExecutionAccessDeniedError,
    ExecutionStateError,
    NotFoundError,
    PlanApprovalError,
    ValidationError,
)
from app.models.healing import HealingApprovalRecord, HealingAttempt, VerifiedHealingMapping
from app.models.planning import (
    ApprovalRecord,
    TestAssertion,
    TestCase,
    TestPlan,
    TestStep,
    TestSuite,
)
from app.repositories.healing_repository import HealingRepository
from app.repositories.planning_repository import PlanningRepository
from app.schemas.browser import LocatorSpec
from app.schemas.healing import (
    DraftPlanRevisionFromHealingRequest,
    DraftPlanRevisionResponse,
    HealingApprovalRequest,
    HealingAttemptSchema,
    HealingMappingInvalidationRequest,
    HealingMetricsSchema,
    VerifiedHealingMappingSchema,
)
from app.utils.datetime import utc_now


class HealingService:
    """Authorised API service for reviewing self-healing attempts, memory, metrics, and draft revisions."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.repo = HealingRepository(db)

    def _require_owned_attempt(self, attempt_id: str, owner_id: str) -> HealingAttempt:
        row = self.repo.get_attempt(attempt_id)
        if row is None:
            raise NotFoundError(f"Healing attempt '{attempt_id}' was not found.")
        if row.owner_id != owner_id:
            raise ExecutionAccessDeniedError(attempt_id)
        return row

    def _require_owned_mapping(self, mapping_id: str, owner_id: str) -> VerifiedHealingMapping:
        row = self.repo.get_mapping(mapping_id)
        if row is None:
            raise NotFoundError(f"Healing mapping '{mapping_id}' was not found.")
        if row.owner_id != owner_id:
            raise ExecutionAccessDeniedError(mapping_id)
        return row

    def list_attempts(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[HealingAttemptSchema]:
        rows = self.repo.list_attempts(
            owner_id=owner_id,
            execution_id=execution_id,
            application_id=application_id,
            status=status,
            limit=limit,
            offset=offset,
        )
        return [self._to_attempt_schema(r) for r in rows]

    def get_attempt(self, attempt_id: str, *, owner_id: str) -> HealingAttemptSchema:
        row = self._require_owned_attempt(attempt_id, owner_id)
        return self._to_attempt_schema(row)

    def get_candidate_breakdowns(
        self, attempt_id: str, *, owner_id: str
    ) -> list[dict]:
        self._require_owned_attempt(attempt_id, owner_id)
        rows = self.repo.list_candidates(attempt_id)
        return [
            {
                "id": c.id,
                "candidate_id": c.candidate_id,
                "rank": c.rank,
                "weighted_score": c.weighted_score,
                "hard_gate_passed": c.hard_gate_passed,
                "unique_on_page": c.unique_on_page,
                "is_compatible": c.is_compatible,
                "selected": c.selected,
                "proposed_locator": dict(c.proposed_locator_json or {}),
                "fingerprint": dict(c.fingerprint_json or {}),
                "score_breakdown": dict(c.score_breakdown_json or {}),
                "rejection_reasons": list(c.rejection_reasons_json or []),
            }
            for c in rows
        ]

    def list_mappings(
        self,
        *,
        owner_id: str,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[VerifiedHealingMappingSchema]:
        rows = self.repo.list_mappings(
            owner_id=owner_id,
            application_id=application_id,
            status=status,
            limit=limit,
            offset=offset,
        )
        return [self._to_mapping_schema(r) for r in rows]

    def decide_healing_approval(
        self,
        attempt_id: str,
        payload: HealingApprovalRequest,
        *,
        owner_id: str,
    ) -> HealingAttemptSchema:
        """Approve or reject a pending self-healing suggestion awaiting human review."""
        row = self._require_owned_attempt(attempt_id, owner_id)
        if not row.requires_approval or row.approval_status != "pending":
            raise ExecutionStateError(
                f"Healing attempt '{attempt_id}' is not pending approval (approval_status='{row.approval_status}')."
            )
        if row.proposed_locator_json is None:
            raise ValidationError("Healing attempt has no validated replacement locator to approve.")

        now = utc_now()
        row.approval_status = payload.decision
        row.status = "healed_pending_verification" if payload.decision == "approved" else "rejected"
        appr = self.repo.get_latest_approval(attempt_id)
        if appr is not None:
            appr.status = payload.decision
            appr.decision_by = payload.reviewer
            appr.comment = payload.comment
            appr.decided_at = now
        else:
            self.db.add(
                HealingApprovalRecord(
                    healing_attempt_id=row.id,
                    execution_id=row.execution_id,
                    owner_id=row.owner_id,
                    status=payload.decision,
                    decision_by=payload.reviewer,
                    comment=payload.comment,
                    decided_at=now,
                )
            )
        self.db.commit()
        self.db.refresh(row)
        return self._to_attempt_schema(row)

    def invalidate_mapping(
        self,
        mapping_id: str,
        payload: HealingMappingInvalidationRequest,
        *,
        owner_id: str,
    ) -> VerifiedHealingMappingSchema:
        row = self._require_owned_mapping(mapping_id, owner_id)
        row.status = "invalidated"
        row.invalidation_reason = payload.reason
        self.db.commit()
        self.db.refresh(row)
        return self._to_mapping_schema(row)

    def create_draft_plan_revision(
        self,
        payload: DraftPlanRevisionFromHealingRequest,
        *,
        owner_id: str,
    ) -> DraftPlanRevisionResponse:
        """
        Create a new unapproved draft TestPlan revision incorporating a verified healing locator
        so immutable approved plan versions are never mutated in place.
        """
        attempt = self._require_owned_attempt(payload.healing_attempt_id, owner_id)
        if attempt.status != "verified_healed" or not attempt.proposed_locator_json:
            raise PlanApprovalError(
                f"Healing attempt '{attempt.id}' must be 'verified_healed' with a replacement locator "
                f"(status='{attempt.status}')."
            )

        LocatorSpec(**attempt.proposed_locator_json)  # Validate locator structure

        src_plan = PlanningRepository(self.db).get_plan_full(attempt.test_plan_id)
        if src_plan is None:
            raise NotFoundError(f"Source test plan '{attempt.test_plan_id}' was not found.")
        if src_plan.owner_id != owner_id:
            raise ExecutionAccessDeniedError(src_plan.id)

        # Strip dataset row suffix if case was parameterized (e.g., tc_id__row_0 -> tc_id)
        base_tc_id = attempt.test_case_id.split("__row_", 1)[0]
        draft_plan_id = uuid.uuid4().hex
        draft_name = payload.revision_name or (
            f"{src_plan.name} (Healed Draft v{src_plan.current_version_number + 1})"
        )

        draft = TestPlan(
            id=draft_plan_id,
            application_id=src_plan.application_id,
            discovery_run_id=src_plan.discovery_run_id,
            owner_id=owner_id,
            name=draft_name,
            status="pending_review",
            requirements_text=src_plan.requirements_text,
            cache_key=None,
            current_version_number=1,
            approved_version_number=None,
            warnings_json=list(src_plan.warnings_json or []),
        )
        self.db.add(draft)
        self.db.flush()

        suite_map: dict[str, str] = {}
        for s in src_plan.suites:
            new_s_id = uuid.uuid4().hex
            suite_map[s.id] = new_s_id
            self.db.add(
                TestSuite(
                    id=new_s_id,
                    test_plan_id=draft_plan_id,
                    name=s.name,
                    description=s.description,
                    order_index=s.order_index,
                )
            )
        self.db.flush()

        updated_case_id = base_tc_id
        locator_applied = False
        for tc in src_plan.test_cases:
            new_tc_id = uuid.uuid4().hex
            matches_target = tc.id == base_tc_id
            if matches_target:
                updated_case_id = new_tc_id
            new_tc = TestCase(
                id=new_tc_id,
                test_plan_id=draft_plan_id,
                suite_id=suite_map.get(tc.suite_id) if tc.suite_id else None,
                signature=tc.signature,
                title=tc.title,
                description=tc.description,
                category=tc.category,
                priority=tc.priority,
                generation_source=tc.generation_source,
                risk_level=tc.risk_level,
                requires_approval=tc.requires_approval,
                approval_status="pending",
                preconditions_json=list(tc.preconditions_json or []),
                expected_results_json=list(tc.expected_results_json or []),
                assumptions_json=list(tc.assumptions_json or []),
                cleanup_requirements_json=list(tc.cleanup_requirements_json or []),
                page_ids_json=list(tc.page_ids_json or []),
                element_references_json=list(tc.element_references_json or []),
                requirement_ids_json=list(tc.requirement_ids_json or []),
                risk_reasons_json=list(tc.risk_reasons_json or []),
                evidence_sources_json=list(tc.evidence_sources_json or []),
                test_data_refs_json=list(tc.test_data_refs_json or []),
                needs_clarification=tc.needs_clarification,
                clarification_notes_json=list(tc.clarification_notes_json or []),
                order_index=tc.order_index,
            )
            self.db.add(new_tc)
            self.db.flush()

            for st in tc.steps:
                new_loc = dict(st.locator_json or {}) if st.locator_json else None
                if matches_target and st.step_order == attempt.step_order:
                    new_loc = dict(attempt.proposed_locator_json)
                    locator_applied = True
                self.db.add(
                    TestStep(
                        test_case_id=new_tc_id,
                        step_order=st.step_order,
                        action=st.action,
                        description=st.description,
                        locator_json=new_loc,
                        target_element_id=st.target_element_id,
                        target_page_id=st.target_page_id,
                        url=st.url,
                        input_value=st.input_value,
                        test_data_ref=st.test_data_ref,
                        key=st.key,
                        attribute=st.attribute,
                        scroll_x=st.scroll_x,
                        scroll_y=st.scroll_y,
                        wait_state=st.wait_state,
                        timeout_ms=st.timeout_ms,
                        is_future_capability=st.is_future_capability,
                    )
                )

            for a in tc.assertions:
                self.db.add(
                    TestAssertion(
                        test_case_id=new_tc_id,
                        assertion_order=a.assertion_order,
                        assertion_type=a.assertion_type,
                        target_element_id=a.target_element_id,
                        locator_json=dict(a.locator_json or {}) if a.locator_json else None,
                        expected_value_json=a.expected_value_json,
                        match_mode=a.match_mode,
                        supported_by_current_engine=a.supported_by_current_engine,
                        requires_review=a.requires_review,
                        evidence_source=a.evidence_source,
                    )
                )

        if not locator_applied and not src_plan.test_cases and src_plan.versions:
            snap = src_plan.versions[-1].snapshot_json or {}
            snap_cases = list(snap.get("test_cases") or [])
            for order_idx, stc in enumerate(snap_cases):
                new_tc_id = uuid.uuid4().hex
                matches_target = str(stc.get("id")) == base_tc_id
                if matches_target:
                    updated_case_id = new_tc_id
                sig = str(stc.get("signature") or uuid.uuid4().hex)[:64]
                self.db.add(
                    TestCase(
                        id=new_tc_id,
                        test_plan_id=draft_plan_id,
                        signature=sig,
                        title=str(stc.get("title") or "Test Case"),
                        description=str(stc.get("description") or ""),
                        category=str(stc.get("category") or "functional"),
                        priority=str(stc.get("priority") or "medium"),
                        risk_level=str(stc.get("risk_level") or "low"),
                        requires_approval=bool(stc.get("requires_approval", False)),
                        approval_status="pending",
                        preconditions_json=list(stc.get("preconditions") or []),
                        expected_results_json=list(stc.get("expected_results") or []),
                        assumptions_json=list(stc.get("assumptions") or []),
                        cleanup_requirements_json=list(stc.get("cleanup_steps") or []),
                        order_index=order_idx,
                    )
                )
                self.db.flush()
                for s_item in stc.get("steps") or []:
                    s_order = int(s_item.get("step_order") or 0)
                    new_loc = dict(s_item.get("locator") or {}) if s_item.get("locator") else None
                    if matches_target and s_order == attempt.step_order:
                        new_loc = dict(attempt.proposed_locator_json)
                        locator_applied = True
                    self.db.add(
                        TestStep(
                            test_case_id=new_tc_id,
                            step_order=s_order,
                            action=str(s_item.get("action") or "click"),
                            description=str(s_item.get("description") or ""),
                            locator_json=new_loc,
                            url=s_item.get("url"),
                            input_value=s_item.get("input_value"),
                            test_data_ref=s_item.get("test_data_ref"),
                            key=s_item.get("key"),
                            attribute=s_item.get("attribute"),
                            timeout_ms=s_item.get("timeout_ms"),
                        )
                    )
                for a_idx, a_item in enumerate(stc.get("assertions") or [], start=1):
                    self.db.add(
                        TestAssertion(
                            test_case_id=new_tc_id,
                            assertion_order=int(a_item.get("assertion_order") or a_idx),
                            assertion_type=str(a_item.get("assertion_type") or "text_exact"),
                            locator_json=dict(a_item.get("locator") or {}) if a_item.get("locator") else None,
                            expected_value_json=a_item.get("expected_value_json", a_item.get("expected_value")),
                            match_mode=str(a_item.get("match_mode") or "contains"),
                            supported_by_current_engine=bool(a_item.get("supported_by_current_engine", True)),
                            requires_review=bool(a_item.get("requires_review", False)),
                            evidence_source=str(a_item.get("evidence_source") or "healing_revision"),
                        )
                    )

        if not locator_applied and not src_plan.test_cases and not src_plan.versions:
            raise ValidationError("Source test plan contains no test cases to revise.")

        self.db.add(
            ApprovalRecord(
                test_plan_id=draft_plan_id,
                target_type="plan",
                target_id=draft_plan_id,
                decision="pending_revision_from_healing",
                reviewer=payload.reviewer,
                comment=payload.comment or (
                    f"Draft revision from verified healing attempt '{attempt.id}' "
                    f"on source plan '{src_plan.id}'."
                ),
                plan_version_number=1,
            )
        )
        self.db.commit()

        return DraftPlanRevisionResponse(
            source_plan_id=src_plan.id,
            source_version_number=src_plan.approved_version_number or src_plan.current_version_number,
            draft_plan_id=draft_plan_id,
            draft_plan_status=draft.status,
            updated_test_case_id=updated_case_id,
            updated_step_order=attempt.step_order,
            healing_attempt_id=attempt.id,
            new_locator=dict(attempt.proposed_locator_json),
        )

    def get_metrics(
        self,
        *,
        owner_id: str,
        execution_id: str | None = None,
        application_id: str | None = None,
    ) -> HealingMetricsSchema:
        """Compute zero-denominator-safe Module 8 self-healing success and eligibility metrics."""
        attempts = self.repo.list_attempts(
            owner_id=owner_id,
            execution_id=execution_id,
            application_id=application_id,
            limit=500,
        )
        total_auto_failures, recoverable_failures = self.repo.count_failures(
            owner_id=owner_id,
            execution_id=execution_id,
            application_id=application_id,
        )
        passed_with_heal = self.repo.count_tests_passed_with_healing(
            owner_id=owner_id,
            execution_id=execution_id,
            application_id=application_id,
        )

        attempted = len(attempts)
        verified_ok = sum(1 for a in attempts if a.status == "verified_healed")
        failed = sum(1 for a in attempts if a.status == "failed")
        inconclusive = sum(1 for a in attempts if a.status == "inconclusive")
        blocked = sum(1 for a in attempts if a.status in {"blocked", "rejected"})
        det_rec = sum(
            1
            for a in attempts
            if a.status == "verified_healed"
            and a.healing_level in {"level1_memory", "level1_alternative_locator", "level1_deterministic", "level2_similarity"}
        )
        llm_rec = sum(
            1
            for a in attempts
            if a.status == "verified_healed" and a.healing_level == "level3_llm_assisted"
        )
        mem_hits = sum(1 for a in attempts if a.healing_level == "level1_memory")
        mem_ok = sum(
            1
            for a in attempts
            if a.healing_level == "level1_memory" and a.status == "verified_healed"
        )
        incorrect_replacements = sum(
            1
            for a in attempts
            if a.status == "failed" and a.proposed_locator_json is not None
        )
        avg_dur = round(sum(a.duration_ms for a in attempts) / attempted, 2) if attempted > 0 else 0.0
        llm_calls = sum(a.llm_calls_used for a in attempts)

        success_rate = round(verified_ok / attempted, 4) if attempted > 0 else 0.0
        elig_coverage = (
            round(recoverable_failures / total_auto_failures, 4)
            if total_auto_failures > 0
            else 0.0
        )

        return HealingMetricsSchema(
            execution_id=execution_id,
            application_id=application_id,
            total_automation_failures=total_auto_failures,
            recoverable_failures=recoverable_failures,
            recovery_attempts=attempted,
            verified_successful_recoveries=verified_ok,
            failed_recoveries=failed,
            inconclusive_recoveries=inconclusive,
            blocked_recoveries=blocked,
            deterministic_recoveries=det_rec,
            llm_assisted_recoveries=llm_rec,
            healing_memory_hits=mem_hits,
            successful_memory_reuse=mem_ok,
            incorrect_replacements=incorrect_replacements,
            average_recovery_duration_ms=avg_dur,
            llm_calls_consumed=llm_calls,
            tests_passed_with_healing=passed_with_heal,
            recovery_success_rate=success_rate,
            recovery_eligibility_coverage=elig_coverage,
        )

    @staticmethod
    def _to_attempt_schema(row: HealingAttempt) -> HealingAttemptSchema:
        return HealingAttemptSchema(
            id=row.id,
            execution_id=row.execution_id,
            application_id=row.application_id,
            test_plan_id=row.test_plan_id,
            approved_version_id=row.approved_version_id,
            test_case_id=row.test_case_id,
            step_order=row.step_order,
            action=row.action,
            owner_id=row.owner_id,
            failure_category=row.failure_category,
            healing_level=row.healing_level,  # type: ignore[arg-type]
            strategy_name=row.strategy_name,
            decision_category=row.decision_category,  # type: ignore[arg-type]
            status=row.status,  # type: ignore[arg-type]
            confidence_score=row.confidence_score,
            score_margin=row.score_margin,
            llm_used=row.llm_used,
            llm_tokens_used=row.llm_tokens_used,
            llm_recommendation=row.llm_recommendation_json,
            original_locator=dict(row.original_locator_json or {}),
            proposed_locator=row.proposed_locator_json,
            original_fingerprint=dict(row.original_fingerprint_json or {}),
            selected_fingerprint=row.selected_fingerprint_json,
            evidence=dict(row.evidence_json or {}),
            requires_approval=row.requires_approval,
            approval_status=row.approval_status,
            verification_status=row.verification_status,
            duration_ms=row.duration_ms,
            message=row.message,
            candidates=[
                {
                    "id": c.id,
                    "candidate_id": c.candidate_id,
                    "rank": c.rank,
                    "weighted_score": c.weighted_score,
                    "hard_gate_passed": c.hard_gate_passed,
                    "unique_on_page": c.unique_on_page,
                    "is_compatible": c.is_compatible,
                    "selected": c.selected,
                    "proposed_locator": dict(c.proposed_locator_json or {}),
                    "score_breakdown": dict(c.score_breakdown_json or {}),
                    "rejection_reasons": list(c.rejection_reasons_json or []),
                }
                for c in (row.candidates or [])
            ],
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_mapping_schema(row: VerifiedHealingMapping) -> VerifiedHealingMappingSchema:
        return VerifiedHealingMappingSchema(
            id=row.id,
            application_id=row.application_id,
            owner_id=row.owner_id,
            discovery_run_id=row.discovery_run_id,
            page_fingerprint=row.page_fingerprint,
            page_url_path=row.page_url_path,
            action_intent=row.action_intent,
            original_locator_key=row.original_locator_key,
            original_locator=dict(row.original_locator_json or {}),
            replacement_locator=dict(row.replacement_locator_json or {}),
            original_fingerprint=dict(row.original_fingerprint_json or {}),
            replacement_fingerprint=dict(row.replacement_fingerprint_json or {}),
            recovery_strategy=row.recovery_strategy,
            score_breakdown=dict(row.score_breakdown_json or {}),
            llm_recommendation=row.llm_recommendation_json,
            approval_reference=row.approval_reference,
            verification_result=row.verification_result,
            status=row.status,  # type: ignore[arg-type]
            successful_reuse_count=row.successful_reuse_count,
            failed_reuse_count=row.failed_reuse_count,
            last_verified_at=row.last_verified_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
