"""Typed recovery strategy interface and Module 5 bounded deterministic recovery."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from app.schemas.browser import LocatorSpec

_SAFE_IDEMPOTENT_ACTIONS = frozenset(
    {
        "navigate",
        "reload",
        "go_back",
        "read_text",
        "read_attribute",
        "is_visible",
        "is_enabled",
        "wait_for_element",
        "scroll",
        "get_title",
        "get_url",
        "capture_screenshot",
    }
)


@dataclass(frozen=True, slots=True)
class RecoveryDecision:
    """Outcome of a recovery attempt deciding whether step execution can safely retry."""

    strategy_name: str
    recovered: bool
    should_retry_step: bool
    new_browser_session_id: str | None = None
    message: str = ""
    healing_attempt_id: str | None = None
    override_locator: dict[str, Any] | None = None
    requires_approval: bool = False
    decision_category: str | None = None
    healing_level: str = "none"
    llm_calls_used: int = 0
    llm_tokens_used: int = 0
    confidence_score: float | None = None
    score_margin: float | None = None
    evidence: dict[str, Any] | None = None
    outcome_status: str = "attempted"


class BaseRecoveryStrategy(ABC):
    """Typed recovery contract reserved for deterministic (Module 5) and AI self-healing (Module 8)."""

    @abstractmethod
    async def attempt_recovery(
        self,
        *,
        browser_adapter: Any,
        owner_id: str,
        browser_session_id: str | None,
        failure_category: str,
        step: dict[str, Any],
    ) -> RecoveryDecision:
        """Attempt bounded recovery for a classified failure."""


class DeterministicRecoveryStrategy(BaseRecoveryStrategy):
    """Safe, non-LLM transient recovery (re-observe, wait, recreate crashed session, safe idempotent retry)."""

    async def attempt_recovery(
        self,
        *,
        browser_adapter: Any,
        owner_id: str,
        browser_session_id: str | None,
        failure_category: str,
        step: dict[str, Any],
    ) -> RecoveryDecision:
        action = str(step.get("action", ""))

        # 1. Browser session crashed/lost -> safely recreate isolated session
        if failure_category == "browser_crash" or not browser_session_id:
            try:
                new_sid = await browser_adapter.create_session(owner_id=owner_id)
                return RecoveryDecision(
                    strategy_name="recreate_browser_session",
                    recovered=True,
                    should_retry_step=action in _SAFE_IDEMPOTENT_ACTIONS,
                    new_browser_session_id=new_sid,
                    message=(
                        "Recreated isolated browser session; retrying idempotent step."
                        if action in _SAFE_IDEMPOTENT_ACTIONS
                        else "Recreated isolated browser session; refusing blind retry of state-changing action."
                    ),
                )
            except Exception as exc:
                return RecoveryDecision(
                    strategy_name="recreate_browser_session",
                    recovered=False,
                    should_retry_step=False,
                    message=f"Failed to recreate browser session: {exc}",
                )

        # 2. Never blindly retry state-changing actions on generic failures
        is_safe_action = action in _SAFE_IDEMPOTENT_ACTIONS

        # 3. Stale reference or locator not found -> re-observe and wait briefly if locator exists
        if failure_category in {"stale_element_reference", "locator_not_found"}:
            try:
                await browser_adapter.observe(browser_session_id, owner_id=owner_id)
                locator_raw = step.get("locator")
                if locator_raw and locator_raw.get("strategy") != "ref_id":
                    await browser_adapter.execute_action(
                        session_id=browser_session_id,
                        owner_id=owner_id,
                        action="wait_for_element",
                        locator=LocatorSpec(**locator_raw),
                        timeout_ms=1500,
                    )
                    return RecoveryDecision(
                        strategy_name="reobserve_and_wait",
                        recovered=True,
                        should_retry_step=True,
                        message="Page re-observed and target element became visible.",
                    )
                return RecoveryDecision(
                    strategy_name="reobserve_page",
                    recovered=False,
                    should_retry_step=False,
                    message="Re-observed page; stale ref_id or missing element requires fresh locator resolution.",
                )
            except Exception as exc:
                return RecoveryDecision(
                    strategy_name="reobserve_and_wait",
                    recovered=False,
                    should_retry_step=False,
                    message=f"Deterministic recovery failed: {exc}",
                )

        # 4. Timeout / navigation transient failure -> retry ONLY safe idempotent actions
        if failure_category in {"action_timeout", "navigation_failure"} and is_safe_action:
            return RecoveryDecision(
                strategy_name="retry_idempotent_action",
                recovered=True,
                should_retry_step=True,
                message=f"Retrying safe idempotent action '{action}' after transient failure.",
            )

        return RecoveryDecision(
            strategy_name="no_safe_recovery",
            recovered=False,
            should_retry_step=False,
            message=f"No safe deterministic recovery available for '{failure_category}' on action '{action}'.",
        )
