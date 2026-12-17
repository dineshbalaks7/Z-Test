"""Failure eligibility analysis and non-idempotent side-effect safety checks."""

from dataclasses import dataclass
from typing import Any

_HEALABLE_FAILURE_CATEGORIES = frozenset(
    {
        "locator_not_found",
        "stale_element_reference",
        "ambiguous_locator",
        "action_timeout",
        "unexpected_browser_state",
        "browser_crash",
    }
)

_NON_HEALABLE_CATEGORIES = frozenset(
    {
        "assertion_failure",
        "security_policy_violation",
        "unsupported_action",
        "authentication_required",
        "precondition_failure",
        "cancellation",
    }
)

_IDEMPOTENT_ACTIONS = frozenset(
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

_STATE_CHANGING_ACTIONS = frozenset(
    {
        "click",
        "fill",
        "clear",
        "select_option",
        "check",
        "uncheck",
        "press_key",
    }
)

_MUTATING_INTENT_KEYWORDS = frozenset(
    {
        "submit",
        "save",
        "create",
        "delete",
        "remove",
        "pay",
        "checkout",
        "purchase",
        "transfer",
        "confirm",
        "approve",
        "send",
    }
)


@dataclass(frozen=True, slots=True)
class FailureAnalysisResult:
    """Structured analysis deciding whether self-healing is safe and permitted."""

    eligible: bool
    failure_category: str
    is_idempotent_action: bool
    is_state_changing: bool
    uncertain_side_effect: bool
    requires_human_approval: bool
    reason: str


class FailureAnalyzer:
    """Distinguishes healable UI/locator evolution from business bugs, security blocks, and ambiguous side effects."""

    def is_state_changing_action(self, step: dict[str, Any]) -> bool:
        action = str(step.get("action") or "")
        return action in _STATE_CHANGING_ACTIONS

    def is_idempotent_action(self, step: dict[str, Any]) -> bool:
        action = str(step.get("action") or "")
        return action in _IDEMPOTENT_ACTIONS

    def is_high_impact_mutation(self, step: dict[str, Any]) -> bool:
        """Detect state-changing operations where duplicate execution could mutate records."""
        if str(step.get("action") or "") not in {"click", "press_key"}:
            return False
        text = " ".join(
            str(x or "")
            for x in (
                step.get("description"),
                step.get("action_intent"),
                (step.get("locator") or {}).get("value"),
                (step.get("locator") or {}).get("name"),
            )
        ).lower()
        return any(kw in text for kw in _MUTATING_INTENT_KEYWORDS)

    def analyze(
        self,
        *,
        failure_category: str,
        step: dict[str, Any],
        latest_action_result: dict[str, Any] | None = None,
        recent_network_events: list[dict[str, Any]] | None = None,
        require_approval_for_state_changes: bool = True,
    ) -> FailureAnalysisResult:
        """Analyze failure eligibility and guard against replaying uncertain side effects."""
        action = str(step.get("action") or "")
        is_idempotent = action in _IDEMPOTENT_ACTIONS
        is_state_changing = action in _STATE_CHANGING_ACTIONS

        if failure_category in _NON_HEALABLE_CATEGORIES:
            return FailureAnalysisResult(
                eligible=False,
                failure_category=failure_category,
                is_idempotent_action=is_idempotent,
                is_state_changing=is_state_changing,
                uncertain_side_effect=False,
                requires_human_approval=False,
                reason=f"Failure category '{failure_category}' is non-healable (business assertion, security, or auth boundary).",
            )

        if failure_category not in _HEALABLE_FAILURE_CATEGORIES:
            return FailureAnalysisResult(
                eligible=False,
                failure_category=failure_category,
                is_idempotent_action=is_idempotent,
                is_state_changing=is_state_changing,
                uncertain_side_effect=False,
                requires_human_approval=False,
                reason=f"Failure category '{failure_category}' is outside allowed self-healing categories.",
            )

        err_code = str((latest_action_result or {}).get("error_code") or "").upper()

        # Guard: Do NOT blindly retry a timed-out or crashed state-changing action (e.g. POST/submit)
        # unless we have evidence the original locator failed BEFORE execution (ELEMENT_NOT_FOUND / STALE).
        if failure_category in {"action_timeout", "browser_crash"} and self.is_high_impact_mutation(step):
            # If we already sent a mutating HTTP request (POST/PUT/PATCH/DELETE), side effect is uncertain!
            mutating_http = [
                ev
                for ev in (recent_network_events or [])
                if str(ev.get("method") or "").upper() in {"POST", "PUT", "PATCH", "DELETE"}
            ]
            if mutating_http or err_code in {"ACTION_TIMEOUT", "BROWSER_UNAVAILABLE", ""}:
                return FailureAnalysisResult(
                    eligible=False,
                    failure_category=failure_category,
                    is_idempotent_action=False,
                    is_state_changing=True,
                    uncertain_side_effect=True,
                    requires_human_approval=True,
                    reason=(
                        "Refusing blind retry: state-changing action timed out or crashed with "
                        "uncertain server-side completion."
                    ),
                )

        # Element never found / stale before dispatch -> safe to heal locator, check HITL policy if state-changing
        req_approval = bool(
            require_approval_for_state_changes
            and self.is_high_impact_mutation(step)
            and bool(step.get("require_approval_on_heal", False))
        )

        # Note: require_approval_for_state_changes from Settings can also pause when action is mutating & heuristic recovery is lower confidence;
        # SelfHealingEngine enforces both step-level policy and settings.HEALING_REQUIRE_APPROVAL_FOR_STATE_CHANGES.
        return FailureAnalysisResult(
            eligible=True,
            failure_category=failure_category,
            is_idempotent_action=is_idempotent,
            is_state_changing=is_state_changing,
            uncertain_side_effect=False,
            requires_human_approval=req_approval,
            reason=f"Failure category '{failure_category}' is eligible for bounded self-healing.",
        )
