"""Repository for persisting and querying Module 5 test executions, steps, events, and approvals."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.execution import (
    ExecutionApprovalRequest,
    ExecutionEvent,
    FailureClassification,
    RecoveryAttempt,
    TestAssertionExecution,
    TestCaseExecution,
    TestExecution,
    TestStepExecution,
)
from app.repositories.base import BaseRepository
from app.utils.datetime import utc_now


class ExecutionRepository(BaseRepository[TestExecution]):
    """Data access methods for TestExecution and related orchestration entities."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, TestExecution)

    def list_executions(
        self,
        *,
        owner_id: str | None = None,
        test_plan_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Sequence[TestExecution]:
        """List test executions ordered newest first."""
        stmt = select(TestExecution).order_by(TestExecution.created_at.desc())
        if owner_id:
            stmt = stmt.where(TestExecution.owner_id == owner_id)
        if test_plan_id:
            stmt = stmt.where(TestExecution.test_plan_id == test_plan_id)
        if status:
            stmt = stmt.where(TestExecution.status == status)
        stmt = stmt.offset(offset).limit(limit)
        return self.session.scalars(stmt).all()

    def list_case_executions(self, execution_id: str) -> Sequence[TestCaseExecution]:
        """List test case execution results for an execution."""
        stmt = (
            select(TestCaseExecution)
            .where(TestCaseExecution.execution_id == execution_id)
            .order_by(TestCaseExecution.order_index.asc())
        )
        return self.session.scalars(stmt).all()

    def get_case_execution(
        self, execution_id: str, test_case_id: str
    ) -> TestCaseExecution | None:
        """Fetch a single TestCaseExecution by execution_id and test_case_id."""
        stmt = select(TestCaseExecution).where(
            TestCaseExecution.execution_id == execution_id,
            TestCaseExecution.test_case_id == test_case_id,
        )
        return self.session.scalar(stmt)

    def list_assertion_executions(
        self,
        execution_id: str,
        *,
        test_case_id: str | None = None,
        status: str | None = None,
    ) -> Sequence[TestAssertionExecution]:
        """List normalised per-assertion evaluation records for an execution."""
        stmt = (
            select(TestAssertionExecution)
            .where(TestAssertionExecution.execution_id == execution_id)
            .order_by(TestAssertionExecution.created_at.asc())
        )
        if test_case_id:
            stmt = stmt.where(TestAssertionExecution.test_case_id == test_case_id)
        if status:
            stmt = stmt.where(TestAssertionExecution.status == status)
        return self.session.scalars(stmt).all()

    def get_assertion_by_idempotency(
        self, execution_id: str, idempotency_key: str
    ) -> TestAssertionExecution | None:
        """Check if an assertion idempotency key has already been persisted."""
        stmt = select(TestAssertionExecution).where(
            TestAssertionExecution.execution_id == execution_id,
            TestAssertionExecution.idempotency_key == idempotency_key,
        )
        return self.session.scalar(stmt)

    def list_step_executions(
        self,
        execution_id: str,
        *,
        test_case_execution_id: str | None = None,
    ) -> Sequence[TestStepExecution]:
        """List executed steps for an execution."""
        stmt = (
            select(TestStepExecution)
            .where(TestStepExecution.execution_id == execution_id)
            .order_by(TestStepExecution.executed_at.asc(), TestStepExecution.step_order.asc())
        )
        if test_case_execution_id:
            stmt = stmt.where(TestStepExecution.test_case_execution_id == test_case_execution_id)
        return self.session.scalars(stmt).all()

    def get_step_by_idempotency(
        self, execution_id: str, idempotency_key: str
    ) -> TestStepExecution | None:
        """Check if a step idempotency key has already been recorded for this execution."""
        stmt = select(TestStepExecution).where(
            TestStepExecution.execution_id == execution_id,
            TestStepExecution.idempotency_key == idempotency_key,
        )
        return self.session.scalar(stmt)

    def list_assertion_executions(
        self,
        execution_id: str,
        *,
        test_case_id: str | None = None,
        status: str | None = None,
    ) -> Sequence[TestAssertionExecution]:
        """List normalised per-assertion evaluation records for an execution."""
        stmt = (
            select(TestAssertionExecution)
            .where(TestAssertionExecution.execution_id == execution_id)
            .order_by(TestAssertionExecution.created_at.asc())
        )
        if test_case_id:
            stmt = stmt.where(TestAssertionExecution.test_case_id == test_case_id)
        if status:
            stmt = stmt.where(TestAssertionExecution.status == status)
        return self.session.scalars(stmt).all()

    def get_assertion_by_idempotency(
        self, execution_id: str, idempotency_key: str
    ) -> TestAssertionExecution | None:
        """Check if an assertion idempotency key has already been persisted."""
        stmt = select(TestAssertionExecution).where(
            TestAssertionExecution.execution_id == execution_id,
            TestAssertionExecution.idempotency_key == idempotency_key,
        )
        return self.session.scalar(stmt)

    def list_events(self, execution_id: str) -> Sequence[ExecutionEvent]:
        """List structured progress events for an execution chronologically."""
        stmt = (
            select(ExecutionEvent)
            .where(ExecutionEvent.execution_id == execution_id)
            .order_by(ExecutionEvent.created_at.asc())
        )
        return self.session.scalars(stmt).all()

    def list_failures(self, execution_id: str) -> Sequence[FailureClassification]:
        """List failure classifications recorded during an execution."""
        stmt = (
            select(FailureClassification)
            .where(FailureClassification.execution_id == execution_id)
            .order_by(FailureClassification.created_at.asc())
        )
        return self.session.scalars(stmt).all()

    def list_recoveries(self, execution_id: str) -> Sequence[RecoveryAttempt]:
        """List recovery attempts recorded during an execution."""
        stmt = (
            select(RecoveryAttempt)
            .where(RecoveryAttempt.execution_id == execution_id)
            .order_by(RecoveryAttempt.created_at.asc())
        )
        return self.session.scalars(stmt).all()

    def list_approvals(
        self,
        execution_id: str,
        *,
        status: str | None = None,
    ) -> Sequence[ExecutionApprovalRequest]:
        """List approval requests scoped to an execution."""
        stmt = (
            select(ExecutionApprovalRequest)
            .where(ExecutionApprovalRequest.execution_id == execution_id)
            .order_by(ExecutionApprovalRequest.created_at.asc())
        )
        if status:
            stmt = stmt.where(ExecutionApprovalRequest.status == status)
        return self.session.scalars(stmt).all()

    def get_approval_for_step(
        self,
        *,
        execution_id: str,
        test_case_id: str,
        step_order: int,
        approved_version_id: str,
    ) -> ExecutionApprovalRequest | None:
        """Fetch existing approval request bound to exact execution, step, and plan version."""
        stmt = select(ExecutionApprovalRequest).where(
            ExecutionApprovalRequest.execution_id == execution_id,
            ExecutionApprovalRequest.test_case_id == test_case_id,
            ExecutionApprovalRequest.step_order == step_order,
            ExecutionApprovalRequest.approved_version_id == approved_version_id,
        )
        return self.session.scalar(stmt)

    def list_assertion_executions(
        self,
        execution_id: str,
        *,
        test_case_id: str | None = None,
        status: str | None = None,
    ) -> Sequence[TestAssertionExecution]:
        """List normalised per-assertion evaluation records for an execution."""
        stmt = (
            select(TestAssertionExecution)
            .where(TestAssertionExecution.execution_id == execution_id)
            .order_by(TestAssertionExecution.created_at.asc())
        )
        if test_case_id:
            stmt = stmt.where(TestAssertionExecution.test_case_id == test_case_id)
        if status:
            stmt = stmt.where(TestAssertionExecution.status == status)
        return self.session.scalars(stmt).all()

    def get_assertion_by_idempotency(
        self, execution_id: str, idempotency_key: str
    ) -> TestAssertionExecution | None:
        """Check if an assertion idempotency key has already been persisted."""
        stmt = select(TestAssertionExecution).where(
            TestAssertionExecution.execution_id == execution_id,
            TestAssertionExecution.idempotency_key == idempotency_key,
        )
        return self.session.scalar(stmt)

    def mark_stale_active_executions_interrupted(self) -> int:
        """Mark any executions left running/pending after an unexpected restart as interrupted."""
        stmt = select(TestExecution).where(TestExecution.status.in_(["pending", "running"]))
        stale = self.session.scalars(stmt).all()
        now = utc_now()
        for execution in stale:
            execution.status = "interrupted"
            execution.browser_session_id = None
            execution.completed_at = now
            execution.error_message = (
                "Execution interrupted by backend restart. Browser session must be safely recreated on resume."
            )
            self.session.add(
                ExecutionEvent(
                    execution_id=execution.id,
                    event_type="execution_interrupted",
                    message="Execution marked interrupted after backend restart.",
                    payload_json={"previous_status": "running"},
                )
            )
        if stale:
            self.session.flush()
        return len(stale)
