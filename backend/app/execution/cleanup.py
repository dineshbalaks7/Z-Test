"""Approved, resource-scoped post-test cleanup manager."""

import time
from typing import Any

from app.core.config import Settings
from app.execution.schemas import CleanupOutcomeItem
from app.execution.step_executor import StepExecutor


class CleanupManager:
    """
    Executes explicitly approved cleanup steps scoped to resources created by a test case.

    Invariants:
    - Never runs unapproved or LLM-suggested ad-hoc destructive cleanup.
    - Never blindly retries non-idempotent cleanup steps.
    - Records cleanup failures separately without mutating the test's functional pass/fail outcome.
    """

    def __init__(self, settings: Settings, step_executor: StepExecutor) -> None:
        self.settings = settings
        self.step_executor = step_executor

    async def run_cleanup(
        self,
        *,
        browser_adapter: Any,
        session_id: str | None,
        owner_id: str,
        execution_id: str,
        test_case: dict[str, Any],
        credential_vault: dict[str, str],
    ) -> list[CleanupOutcomeItem]:
        """Execute approved structured cleanup steps configured on the test case."""
        if not self.settings.EXECUTION_CLEANUP_ENABLED:
            return []

        raw_steps = list(test_case.get("cleanup_steps") or [])
        if not raw_steps:
            return []

        outcomes: list[CleanupOutcomeItem] = []
        tc_id = str(test_case.get("id", "unknown"))

        for idx, step in enumerate(raw_steps, start=1):
            t0 = time.perf_counter()
            action = str(step.get("action", ""))
            desc = str(step.get("description", ""))
            step_order = int(step.get("step_order", idx))

            # Explicit approval check required for cleanup steps; reject LLM-only or unapproved cleanup
            if not bool(step.get("approved", False)) or bool(step.get("llm_suggested_only", False)):
                outcomes.append(
                    CleanupOutcomeItem(
                        step_order=step_order,
                        action=action,
                        description=desc,
                        status="skipped",
                        duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                        error_message="Cleanup step skipped: explicit user approval required.",
                    )
                )
                continue

            if not session_id:
                outcomes.append(
                    CleanupOutcomeItem(
                        step_order=step_order,
                        action=action,
                        description=desc,
                        status="failed",
                        duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                        error_message="No active browser session for cleanup step.",
                    )
                )
                continue

            # Execute single attempt only (no blind retries on non-idempotent cleanup)
            raw_res, detail = await self.step_executor.execute_step(
                browser_adapter=browser_adapter,
                session_id=session_id,
                owner_id=owner_id,
                execution_id=execution_id,
                test_case_id=tc_id,
                step={**step, "step_order": step_order},
                credential_vault=credential_vault,
            )
            ok = raw_res.get("status") == "success"
            outcomes.append(
                CleanupOutcomeItem(
                    step_order=step_order,
                    action=action,
                    description=desc,
                    status="passed" if ok else "failed",
                    duration_ms=detail.duration_ms,
                    error_message=None if ok else (detail.error_message or "Cleanup step failed."),
                )
            )

        return outcomes
