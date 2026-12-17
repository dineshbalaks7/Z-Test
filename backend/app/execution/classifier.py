"""Deterministic multi-layer test result classification without AI guesswork."""

from app.execution.schemas import AssertionEvaluationDetail, ResultClassificationOutput


class ResultClassifier:
    """Aggregates assertions, step outcomes, preconditions, and multi-layer contradictions."""

    @staticmethod
    def detect_contradictions(details: list[AssertionEvaluationDetail]) -> list[str]:
        """Flag contradictory signals between UI/form layers and network/persistence layers."""
        ui_or_form_passed = [
            d for d in details
            if d.validation_layer in {"ui", "form"} and d.status == "passed"
        ]
        net_or_persist_failed = [
            d for d in details
            if d.validation_layer in {"network", "persistence_ui", "console"} and d.status == "failed"
        ]
        if ui_or_form_passed and net_or_persist_failed:
            ui_types = ", ".join(d.assertion_type for d in ui_or_form_passed)
            fail_types = ", ".join(d.assertion_type for d in net_or_persist_failed)
            return [
                f"Contradictory multi-layer evidence: UI/form assertion(s) [{ui_types}] passed "
                f"while network/persistence assertion(s) [{fail_types}] failed."
            ]
        return []

    def classify_case(
        self,
        *,
        precondition_outcome: str | None = None,
        cancelled: bool = False,
        step_failure_category: str | None = None,
        assertions: list[AssertionEvaluationDetail],
    ) -> ResultClassificationOutput:
        """
        Classify final test case outcome deterministically.

        Invariants:
        - Never classifies inconclusive/unsupported required checks or infrastructure errors as passed.
        - Never allows UI success to override a failed required network or persistence check.
        """
        if cancelled:
            return ResultClassificationOutput(
                outcome="cancelled",
                summary_reason="Test case execution was cancelled.",
            )

        if precondition_outcome == "blocked":
            return ResultClassificationOutput(
                outcome="blocked",
                summary_reason="Required test precondition blocked execution.",
            )
        if precondition_outcome == "inconclusive":
            return ResultClassificationOutput(
                outcome="inconclusive",
                summary_reason="Unverifiable or ambiguous test precondition rendered outcome inconclusive.",
            )

        if step_failure_category is not None:
            if step_failure_category in {
                "security_policy_violation",
                "authentication_required",
                "precondition_failure",
            }:
                return ResultClassificationOutput(
                    outcome="blocked",
                    summary_reason=f"Step execution blocked ({step_failure_category}).",
                )
            return ResultClassificationOutput(
                outcome="automation_error",
                summary_reason=f"Step execution failed due to automation/browser error ({step_failure_category}).",
            )

        contradictions = self.detect_contradictions(assertions)
        critical = [a for a in assertions if a.critical]
        soft_failures = [a for a in assertions if (not a.critical) and a.status == "failed"]

        # Any assertion infrastructure error (e.g., AMBIGUOUS_LOCATOR, BROWSER_UNAVAILABLE) -> automation_error
        critical_errors = [a for a in critical if a.status == "error"]
        if critical_errors:
            return ResultClassificationOutput(
                outcome="automation_error",
                soft_failure_count=len(soft_failures),
                contradictory_evidence=contradictions,
                summary_reason=critical_errors[0].message or "Critical assertion encountered automation error.",
            )

        critical_failures = [a for a in critical if a.status == "failed"]
        if critical_failures:
            return ResultClassificationOutput(
                outcome="failed",
                soft_failure_count=len(soft_failures),
                contradictory_evidence=contradictions,
                summary_reason=critical_failures[0].message or "Required assertion failed.",
            )

        critical_inconclusive = [a for a in critical if a.status in {"inconclusive", "unsupported"}]
        if critical_inconclusive:
            return ResultClassificationOutput(
                outcome="inconclusive",
                soft_failure_count=len(soft_failures),
                contradictory_evidence=contradictions,
                summary_reason=critical_inconclusive[0].message or "Insufficient evidence or unsupported critical assertion.",
            )

        if not critical and assertions and all(a.status in {"inconclusive", "unsupported"} for a in assertions):
            return ResultClassificationOutput(
                outcome="inconclusive",
                soft_failure_count=len(soft_failures),
                contradictory_evidence=contradictions,
                summary_reason="Only inconclusive/unsupported assertions were present.",
            )

        if soft_failures and not any(a.status == "passed" for a in assertions):
            # All assertions were soft and failed
            return ResultClassificationOutput(
                outcome="failed",
                soft_failure_count=len(soft_failures),
                contradictory_evidence=contradictions,
                summary_reason=soft_failures[0].message or "All assertions failed.",
            )

        # Even non-critical network/persistence contradictions warn explicitly
        if any(a.status == "error" for a in assertions) and not any(a.status == "passed" for a in critical):
            return ResultClassificationOutput(
                outcome="automation_error",
                soft_failure_count=len(soft_failures),
                contradictory_evidence=contradictions,
                summary_reason="Assertion encountered automation error.",
            )

        return ResultClassificationOutput(
            outcome="passed",
            soft_failure_count=len(soft_failures),
            contradictory_evidence=contradictions,
            summary_reason=(
                f"All required assertions passed ({len(soft_failures)} non-critical soft failure(s))."
                if soft_failures
                else "All required assertions passed."
            ),
        )
