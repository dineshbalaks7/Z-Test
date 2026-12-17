"""Extensible Module 6 AssertionEngine implementing registry dispatch and LangGraph BaseAssertionEvaluator."""

from typing import Any

from app.agents.assertions import BaseAssertionEvaluator
from app.core.config import Settings
from app.execution.assertion_handlers import (
    AssertionContext,
    AssertionHandler,
    ElementAssertionHandler,
    FormAssertionHandler,
    NavigationAssertionHandler,
    NetworkAndConsoleAssertionHandler,
    TableRecordAssertionHandler,
    TextAssertionHandler,
)
from app.execution.schemas import AssertionEvaluationDetail
from app.schemas.execution import AssertionEvaluationResult


class AssertionHandlerRegistry:
    """Registry mapping deterministic assertion_type strings to AssertionHandler instances."""

    def __init__(self) -> None:
        self._handlers: dict[str, AssertionHandler] = {}

    def register(self, handler: AssertionHandler) -> None:
        for assertion_type in handler.supported_types:
            self._handlers[assertion_type] = handler

    def get(self, assertion_type: str) -> AssertionHandler | None:
        return self._handlers.get(assertion_type)

    def supported_types(self) -> list[str]:
        return sorted(self._handlers.keys())


def build_default_assertion_registry() -> AssertionHandlerRegistry:
    """Create the default Module 6 assertion handler registry."""
    registry = AssertionHandlerRegistry()
    registry.register(TextAssertionHandler())
    registry.register(ElementAssertionHandler())
    registry.register(NavigationAssertionHandler())
    registry.register(FormAssertionHandler())
    registry.register(TableRecordAssertionHandler())
    registry.register(NetworkAndConsoleAssertionHandler())
    return registry


class AssertionEngine(BaseAssertionEvaluator):
    """
    Modular deterministic assertion engine compatible with Module 5's BaseAssertionEvaluator
    and exposing rich Module 6 evaluation details.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        registry: AssertionHandlerRegistry | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.registry = registry or build_default_assertion_registry()

    async def evaluate_detailed(
        self,
        *,
        browser_adapter: Any,
        session_id: str | None,
        owner_id: str,
        assertions: list[dict[str, Any]],
        net_since_seq: int = 0,
        console_since_seq: int = 0,
        step_telemetry: list[dict[str, Any]] | None = None,
    ) -> list[AssertionEvaluationDetail]:
        """Evaluate all assertions up to ASSERTION_MAX_PER_TEST using deterministic handlers."""
        if not assertions:
            return [
                AssertionEvaluationDetail(
                    assertion_type="none",
                    status="inconclusive",
                    critical=True,
                    message="Test case defines no assertions; cannot claim passed outcome.",
                    failure_reason="NO_ASSERTIONS_DEFINED",
                )
            ]

        if not session_id:
            return [
                AssertionEvaluationDetail(
                    assertion_id=a.get("id"),
                    assertion_type=str(a.get("assertion_type", "unknown")),
                    status="inconclusive",
                    critical=bool(a.get("critical", True)),
                    expected_value=a.get("expected_value"),
                    message="No active browser session available to evaluate assertion.",
                    failure_reason="NO_BROWSER_SESSION",
                )
                for a in assertions[: self.settings.ASSERTION_MAX_PER_TEST]
            ]

        ctx = AssertionContext(
            browser_adapter=browser_adapter,
            session_id=session_id,
            owner_id=owner_id,
            settings=self.settings,
            net_since_seq=net_since_seq,
            console_since_seq=console_since_seq,
            step_telemetry=step_telemetry,
        )

        capped = assertions[: self.settings.ASSERTION_MAX_PER_TEST]
        details: list[AssertionEvaluationDetail] = []
        aborted_on_critical = False

        for raw in capped:
            a_type = str(raw.get("assertion_type", ""))
            critical = bool(raw.get("critical", True))

            if aborted_on_critical and bool(raw.get("depends_on_previous", False)):
                details.append(
                    AssertionEvaluationDetail(
                        assertion_id=raw.get("id"),
                        assertion_type=a_type,
                        status="inconclusive",
                        critical=critical,
                        expected_value=raw.get("expected_value"),
                        message="Skipped after prior critical assertion failure.",
                        requirement_id=raw.get("requirement_id"),
                        evidence_source=raw.get("evidence_source"),
                        failure_reason="CRITICAL_FAILURE_SHORT_CIRCUIT",
                    )
                )
                continue

            # Explicit future-only override requested by caller without handler override
            if raw.get("is_future_only"):
                details.append(
                    AssertionEvaluationDetail(
                        assertion_id=raw.get("id"),
                        assertion_type=a_type,
                        status="unsupported",
                        critical=critical,
                        expected_value=raw.get("expected_value"),
                        message=f"Assertion '{a_type}' is marked future-only.",
                        requirement_id=raw.get("requirement_id"),
                        evidence_source=raw.get("evidence_source"),
                        failure_reason="UNSUPPORTED_ASSERTION_TYPE",
                    )
                )
                continue

            handler = self.registry.get(a_type)
            if handler is None:
                details.append(
                    AssertionEvaluationDetail(
                        assertion_id=raw.get("id"),
                        assertion_type=a_type,
                        status="unsupported",
                        critical=critical,
                        expected_value=raw.get("expected_value"),
                        message=f"Assertion type '{a_type}' has no registered handler.",
                        requirement_id=raw.get("requirement_id"),
                        evidence_source=raw.get("evidence_source"),
                        failure_reason="UNSUPPORTED_ASSERTION_TYPE",
                    )
                )
                continue

            detail = await handler.evaluate(raw, ctx)
            details.append(detail)
            if (
                self.settings.EXECUTION_STOP_ON_CRITICAL_FAILURE
                and critical
                and detail.status in {"failed", "error"}
                and bool(raw.get("stop_on_failure", False))
            ):
                aborted_on_critical = True

        return details

    async def evaluate_assertions(
        self,
        *,
        browser_adapter: Any,
        session_id: str | None,
        owner_id: str,
        assertions: list[dict[str, Any]],
    ) -> list[AssertionEvaluationResult]:
        """Module 5 BaseAssertionEvaluator interface returning typed AssertionEvaluationResult list."""
        details = await self.evaluate_detailed(
            browser_adapter=browser_adapter,
            session_id=session_id,
            owner_id=owner_id,
            assertions=assertions,
        )
        return [
            AssertionEvaluationResult(
                assertion_id=d.assertion_id,
                assertion_type=d.assertion_type,
                status=d.status,
                message=d.message,
                expected_value=d.expected_value,
                actual_value=d.actual_value,
                duration_ms=d.duration_ms,
                timeout_ms=d.timeout_ms,
                failure_reason=d.failure_reason,
                evidence_refs=d.evidence_refs,
                requirement_id=d.requirement_id,
                critical=d.critical,
                validation_layer=d.validation_layer,
            )
            for d in details
        ]
