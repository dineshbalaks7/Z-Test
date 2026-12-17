"""Typed assertion execution interface for Module 5 routing and future Module 6 assertion engine."""

from abc import ABC, abstractmethod
from typing import Any

from app.schemas.browser import LocatorSpec
from app.schemas.execution import AssertionEvaluationResult


class BaseAssertionEvaluator(ABC):
    """Typed assertion interface routed to by the LangGraph assertion node."""

    @abstractmethod
    async def evaluate_assertions(
        self,
        *,
        browser_adapter: Any,
        session_id: str | None,
        owner_id: str,
        assertions: list[dict[str, Any]],
    ) -> list[AssertionEvaluationResult]:
        """Evaluate a test case's structured assertions against the live session."""


class Module5AssertionEvaluator(BaseAssertionEvaluator):
    """
    Lightweight Module 5 assertion bridge.

    Evaluates basic URL/title/visibility checks via existing Module 2 tools and explicitly marks
    deferred Module 6 assertions (field validity, HTTP status, record checks) as unsupported/inconclusive
    without ever fabricating passing results.
    """

    async def evaluate_assertions(
        self,
        *,
        browser_adapter: Any,
        session_id: str | None,
        owner_id: str,
        assertions: list[dict[str, Any]],
    ) -> list[AssertionEvaluationResult]:
        if not assertions:
            return [
                AssertionEvaluationResult(
                    assertion_type="none",
                    status="inconclusive",
                    message="Test case defines no assertions; cannot claim passed outcome.",
                )
            ]

        if not session_id:
            return [
                AssertionEvaluationResult(
                    assertion_id=a.get("id"),
                    assertion_type=str(a.get("assertion_type", "unknown")),
                    status="inconclusive",
                    message="No active browser session available to evaluate assertion.",
                )
                for a in assertions
            ]

        results: list[AssertionEvaluationResult] = []
        for raw in assertions:
            a_type = str(raw.get("assertion_type", ""))
            a_id = raw.get("id")
            expected = raw.get("expected_value")
            match_mode = str(raw.get("match_mode", "contains"))
            supported_flag = bool(raw.get("supported_by_current_engine", True))

            if not supported_flag or a_type in {
                "http_status",
                "record_visible",
                "field_valid",
                "field_invalid",
                "expected_field_value",
            }:
                results.append(
                    AssertionEvaluationResult(
                        assertion_id=a_id,
                        assertion_type=a_type,
                        status="unsupported",
                        expected_value=expected,
                        message=f"Assertion '{a_type}' requires Module 6 assertion engine capabilities.",
                    )
                )
                continue

            if a_type == "expected_url":
                res = await browser_adapter.execute_action(
                    session_id=session_id, owner_id=owner_id, action="get_url"
                )
                actual = (res.get("data") or {}).get("url", "")
                matched = self._compare_text(str(actual), str(expected or ""), match_mode)
                results.append(
                    AssertionEvaluationResult(
                        assertion_id=a_id,
                        assertion_type=a_type,
                        status="passed" if res.get("status") == "success" and matched else "failed",
                        expected_value=expected,
                        actual_value=actual,
                        message="URL matched expected value." if matched else f"URL '{actual}' did not match '{expected}'.",
                    )
                )
                continue

            if a_type == "expected_title":
                res = await browser_adapter.execute_action(
                    session_id=session_id, owner_id=owner_id, action="get_title"
                )
                actual = (res.get("data") or {}).get("title", "")
                matched = self._compare_text(str(actual), str(expected or ""), match_mode)
                results.append(
                    AssertionEvaluationResult(
                        assertion_id=a_id,
                        assertion_type=a_type,
                        status="passed" if res.get("status") == "success" and matched else "failed",
                        expected_value=expected,
                        actual_value=actual,
                        message="Page title matched." if matched else f"Title '{actual}' did not match '{expected}'.",
                    )
                )
                continue

            if a_type == "element_visible" and raw.get("locator"):
                loc = LocatorSpec(**raw["locator"])
                res = await browser_adapter.execute_action(
                    session_id=session_id, owner_id=owner_id, action="is_visible", locator=loc
                )
                visible = bool((res.get("data") or {}).get("visible", False))
                results.append(
                    AssertionEvaluationResult(
                        assertion_id=a_id,
                        assertion_type=a_type,
                        status="passed" if res.get("status") == "success" and visible else "failed",
                        expected_value=True,
                        actual_value=visible,
                        message="Element is visible." if visible else "Element is not visible.",
                    )
                )
                continue

            if a_type == "visible_text" and raw.get("locator"):
                loc = LocatorSpec(**raw["locator"])
                res = await browser_adapter.execute_action(
                    session_id=session_id, owner_id=owner_id, action="read_text", locator=loc
                )
                actual = (res.get("data") or {}).get("text", "")
                matched = self._compare_text(str(actual), str(expected or ""), match_mode)
                results.append(
                    AssertionEvaluationResult(
                        assertion_id=a_id,
                        assertion_type=a_type,
                        status="passed" if res.get("status") == "success" and matched else "failed",
                        expected_value=expected,
                        actual_value=actual,
                        message="Visible text matched." if matched else f"Text '{actual}' did not match '{expected}'.",
                    )
                )
                continue

            results.append(
                AssertionEvaluationResult(
                    assertion_id=a_id,
                    assertion_type=a_type,
                    status="inconclusive",
                    expected_value=expected,
                    message=f"Assertion '{a_type}' deferred to Module 6 (missing locator or full assertion engine).",
                )
            )

        return results

    @staticmethod
    def _compare_text(actual: str, expected: str, match_mode: str) -> bool:
        if match_mode == "exact":
            return actual == expected
        return expected.lower() in actual.lower()
