"""Deterministic execution metrics calculator with explicit formulas and zero-denominator guards."""

from typing import Any

from app.execution.schemas import ExecutionMetricsSchema

METRIC_FORMULAS: dict[str, str] = {
    "total_attempted_tests": "passed + failed + blocked + automation_errors + inconclusive",
    "assertion_evaluation_coverage": (
        "(passed_assertions + failed_assertions) / total_assertions "
        "(0.0 when total_assertions == 0)"
    ),
    "test_evaluation_coverage": (
        "(passed_tests + failed_tests + inconclusive_tests) / total_planned_tests "
        "(0.0 when total_planned_tests == 0)"
    ),
    "pass_rate_among_evaluated_tests": (
        "passed_tests / (passed_tests + failed_tests) "
        "(0.0 when passed_tests + failed_tests == 0)"
    ),
    "average_test_duration_ms": (
        "sum(case duration_ms) / count(cases with duration_ms) (0.0 when count == 0)"
    ),
    "total_execution_duration_ms": "(completed_at - started_at) * 1000 (0.0 if missing)",
}


class ExecutionMetricsCalculator:
    """Calculates execution metrics deterministically without computing application health scores."""

    def calculate(
        self,
        *,
        total_planned_tests: int,
        case_rows: list[Any],
        assertion_rows: list[Any] | None = None,
        total_execution_duration_ms: float = 0.0,
    ) -> ExecutionMetricsSchema:
        """Compute counts, coverages, pass rates, and durations safely on zero denominators."""
        passed = sum(1 for c in case_rows if getattr(c, "outcome", None) == "passed")
        failed = sum(1 for c in case_rows if getattr(c, "outcome", None) == "failed")
        blocked = sum(1 for c in case_rows if getattr(c, "outcome", None) == "blocked")
        auto_err = sum(1 for c in case_rows if getattr(c, "outcome", None) == "automation_error")
        inconclusive = sum(1 for c in case_rows if getattr(c, "outcome", None) == "inconclusive")
        skipped = sum(1 for c in case_rows if getattr(c, "outcome", None) == "skipped")
        cancelled = sum(1 for c in case_rows if getattr(c, "outcome", None) == "cancelled")

        attempted = passed + failed + blocked + auto_err + inconclusive

        # Assertion metrics from normalised rows if available, fallback to case JSON
        if assertion_rows is not None and len(assertion_rows) > 0:
            all_asserts = list(assertion_rows)
            a_status = lambda row: getattr(row, "status", None)
        else:
            all_asserts = []
            for c in case_rows:
                all_asserts.extend(list(getattr(c, "assertion_results_json", None) or []))
            a_status = lambda row: row.get("status") if isinstance(row, dict) else getattr(row, "status", None)

        total_asserts = len(all_asserts)
        passed_asserts = sum(1 for a in all_asserts if a_status(a) == "passed")
        failed_asserts = sum(1 for a in all_asserts if a_status(a) == "failed")
        inc_asserts = sum(
            1 for a in all_asserts if a_status(a) in {"inconclusive", "unsupported", "error"}
        )

        # Zero-denominator safe coverage and rate calculations
        assert_cov = (
            round((passed_asserts + failed_asserts) / total_asserts, 4)
            if total_asserts > 0
            else 0.0
        )
        test_cov = (
            round((passed + failed + inconclusive) / total_planned_tests, 4)
            if total_planned_tests > 0
            else 0.0
        )
        eval_denom = passed + failed
        pass_rate = round(passed / eval_denom, 4) if eval_denom > 0 else 0.0

        durations = [
            float(getattr(c, "duration_ms"))
            for c in case_rows
            if getattr(c, "duration_ms", None) is not None
        ]
        if not durations:
            for c in case_rows:
                s = getattr(c, "started_at", None)
                e = getattr(c, "completed_at", None)
                if s is not None and e is not None:
                    s_n = s.replace(tzinfo=None)
                    e_n = e.replace(tzinfo=None)
                    durations.append(max(0.0, (e_n - s_n).total_seconds() * 1000.0))

        avg_dur = round(sum(durations) / len(durations), 2) if durations else 0.0

        return ExecutionMetricsSchema(
            total_planned_tests=total_planned_tests,
            total_attempted_tests=attempted,
            passed_tests=passed,
            failed_tests=failed,
            blocked_tests=blocked,
            automation_errors=auto_err,
            inconclusive_tests=inconclusive,
            skipped_tests=skipped,
            cancelled_tests=cancelled,
            total_assertions=total_asserts,
            passed_assertions=passed_asserts,
            failed_assertions=failed_asserts,
            inconclusive_or_unsupported_assertions=inc_asserts,
            assertion_evaluation_coverage=assert_cov,
            test_evaluation_coverage=test_cov,
            pass_rate_among_evaluated_tests=pass_rate,
            average_test_duration_ms=avg_dur,
            total_execution_duration_ms=round(max(0.0, total_execution_duration_ms), 2),
            metric_formulas=dict(METRIC_FORMULAS),
        )
