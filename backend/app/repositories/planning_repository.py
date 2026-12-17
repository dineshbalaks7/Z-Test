"""Repository for persisting and querying Module 4 test plans, versions, approvals, coverage, and LLM metrics."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.planning import (
    ApprovalRecord,
    LLMUsageMetric,
    PlanCoverageReport,
    PlanValidationResult,
    RequirementReference,
    TestCase,
    TestPlan,
    TestPlanVersion,
    TestSuite,
)
from app.repositories.base import BaseRepository
from app.utils.datetime import utc_now


class PlanningRepository(BaseRepository[TestPlan]):
    """Data access methods for TestPlan and related planning/approval artifacts."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, TestPlan)

    def get_plan_full(self, plan_id: str) -> TestPlan | None:
        """Fetch a TestPlan with eager-loaded suites, cases, steps, assertions, and reports."""
        stmt = (
            select(TestPlan)
            .where(TestPlan.id == plan_id)
            .options(
                selectinload(TestPlan.suites),
                selectinload(TestPlan.test_cases).selectinload(TestCase.steps),
                selectinload(TestPlan.test_cases).selectinload(TestCase.assertions),
                selectinload(TestPlan.requirement_references),
                selectinload(TestPlan.approval_records),
                selectinload(TestPlan.validation_results),
                selectinload(TestPlan.coverage_reports),
                selectinload(TestPlan.llm_usage_metrics),
                selectinload(TestPlan.versions),
            )
        )
        return self.session.scalar(stmt)

    def list_plans(
        self,
        *,
        owner_id: str | None = None,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Sequence[TestPlan]:
        """List test plans ordered newest first."""
        stmt = select(TestPlan).order_by(TestPlan.created_at.desc())
        if owner_id:
            stmt = stmt.where(TestPlan.owner_id == owner_id)
        if application_id:
            stmt = stmt.where(TestPlan.application_id == application_id)
        if status:
            stmt = stmt.where(TestPlan.status == status)
        stmt = stmt.offset(offset).limit(limit)
        return self.session.scalars(stmt).all()

    def find_cached_plan(
        self,
        *,
        cache_key: str,
        application_id: str,
        owner_id: str,
    ) -> TestPlan | None:
        """Find a valid cached test plan strictly scoped to the same application and owner."""
        stmt = (
            select(TestPlan)
            .where(
                TestPlan.cache_key == cache_key,
                TestPlan.application_id == application_id,
                TestPlan.owner_id == owner_id,
                TestPlan.status.in_(["pending_review", "approved"]),
            )
            .order_by(TestPlan.created_at.desc())
            .limit(1)
        )
        return self.session.scalar(stmt)

    def get_test_case(self, plan_id: str, case_id: str) -> TestCase | None:
        """Fetch a single TestCase scoped to a TestPlan with steps and assertions."""
        stmt = (
            select(TestCase)
            .where(TestCase.test_plan_id == plan_id, TestCase.id == case_id)
            .options(
                selectinload(TestCase.steps),
                selectinload(TestCase.assertions),
            )
        )
        return self.session.scalar(stmt)

    def list_test_cases(
        self,
        plan_id: str,
        *,
        category: str | None = None,
        risk_level: str | None = None,
        approval_status: str | None = None,
    ) -> Sequence[TestCase]:
        """List test cases for a plan ordered by order_index."""
        stmt = (
            select(TestCase)
            .where(TestCase.test_plan_id == plan_id)
            .options(
                selectinload(TestCase.steps),
                selectinload(TestCase.assertions),
            )
            .order_by(TestCase.order_index.asc())
        )
        if category:
            stmt = stmt.where(TestCase.category == category)
        if risk_level:
            stmt = stmt.where(TestCase.risk_level == risk_level)
        if approval_status:
            stmt = stmt.where(TestCase.approval_status == approval_status)
        return self.session.scalars(stmt).all()

    def get_latest_validation(self, plan_id: str) -> PlanValidationResult | None:
        """Fetch most recent validation result for a plan."""
        stmt = (
            select(PlanValidationResult)
            .where(PlanValidationResult.test_plan_id == plan_id)
            .order_by(PlanValidationResult.validated_at.desc())
            .limit(1)
        )
        return self.session.scalar(stmt)

    def get_latest_coverage(self, plan_id: str) -> PlanCoverageReport | None:
        """Fetch most recent coverage report for a plan."""
        stmt = (
            select(PlanCoverageReport)
            .where(PlanCoverageReport.test_plan_id == plan_id)
            .order_by(PlanCoverageReport.calculated_at.desc())
            .limit(1)
        )
        return self.session.scalar(stmt)

    def list_usage_metrics(self, plan_id: str) -> Sequence[LLMUsageMetric]:
        """List recorded LLM usage metrics for a plan."""
        stmt = (
            select(LLMUsageMetric)
            .where(LLMUsageMetric.test_plan_id == plan_id)
            .order_by(LLMUsageMetric.created_at.asc())
        )
        return self.session.scalars(stmt).all()

    def list_versions(self, plan_id: str) -> Sequence[TestPlanVersion]:
        """List immutable approved versions for a plan."""
        stmt = (
            select(TestPlanVersion)
            .where(TestPlanVersion.test_plan_id == plan_id)
            .order_by(TestPlanVersion.version_number.asc())
        )
        return self.session.scalars(stmt).all()

    def mark_stale_generating_plans_failed(self) -> int:
        """Recover any plans left in 'generating' state after an unexpected restart."""
        stmt = select(TestPlan).where(TestPlan.status == "generating")
        stale = self.session.scalars(stmt).all()
        now = utc_now()
        for plan in stale:
            plan.status = "failed"
            plan.completed_at = now
            plan.error_message = "Plan generation interrupted by backend restart."
            warnings = list(plan.warnings_json or [])
            warnings.append("Generation job was interrupted by a server restart and marked failed.")
            plan.warnings_json = warnings
        if stale:
            self.session.flush()
        return len(stale)
