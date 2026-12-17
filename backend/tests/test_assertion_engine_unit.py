"""Comprehensive Module 6 unit tests for preconditions, assertion handlers, classification, cleanup, isolation, and metrics."""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import Settings
from app.execution.assertion_engine import AssertionEngine
from app.execution.classifier import ResultClassifier
from app.execution.cleanup import CleanupManager
from app.execution.isolation import TestIsolationManager
from app.execution.metrics import ExecutionMetricsCalculator
from app.execution.preconditions import PreconditionValidator
from app.execution.schemas import AssertionEvaluationDetail
from app.execution.step_executor import StepExecutor
from app.schemas.browser import LocatorSpec
from app.utils.datetime import utc_now
from tests.test_execution_unit import MockExecutionBrowserAdapter


class RichMockBrowserAdapter(MockExecutionBrowserAdapter):
    """Extended mock browser adapter supporting DOM state, form validity, tables, and telemetry."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.element_counts: dict[str, int] = {}
        self.element_states: dict[str, dict[str, Any]] = {}
        self.form_validities: dict[str, dict[str, Any]] = {}
        self.table_data: dict[str, Any] = {
            "headings": ["ID", "Name", "Status"],
            "row_count": 2,
            "rows": [
                {"cells": ["1", "Alpha Widget", "Active"], "text": "1 Alpha Widget Active", "row_id": "1"},
                {"cells": ["2", "Beta Sensor", "Archived"], "text": "2 Beta Sensor Archived", "row_id": "2"},
            ],
            "loading_detected": False,
            "has_pagination": False,
            "is_virtualized": False,
        }
        self.network_events: list[dict[str, Any]] = []
        self.console_events: list[dict[str, Any]] = []
        self.response_bodies: dict[int, str] = {}
        self.dynamic_appear_after_checks: int = 0
        self._vis_checks: int = 0

    async def count_elements(self, session_id: str, *, owner_id: str, locator: LocatorSpec) -> dict[str, Any]:
        _ = (session_id, owner_id)
        key = str(locator.value or locator.name or "")
        return {"count": self.element_counts.get(key, 1), "strategy": locator.strategy}

    async def inspect_element_state(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec,
        attribute_name: str | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        _ = (session_id, owner_id, timeout_ms)
        key = str(locator.value or locator.name or "")
        if key == "dynamic_el":
            self._vis_checks += 1
            visible = self._vis_checks >= self.dynamic_appear_after_checks
            return {"visible": visible, "enabled": True, "checked": False, "value": "ready"}
        if key in self.element_states:
            return dict(self.element_states[key])
        return {
            "visible": True,
            "enabled": True,
            "checked": False,
            "value": "sample",
            "selected_options": [{"value": "qa", "label": "QA"}],
            "attribute_value": "attr_ok" if attribute_name else None,
        }

    async def inspect_form_validity(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        _ = (session_id, owner_id, timeout_ms)
        key = str(locator.value or locator.name or "")
        return dict(
            self.form_validities.get(
                key,
                {
                    "tag": "input",
                    "input_type": "email",
                    "value": "qa@example.com",
                    "native_valid": True,
                    "validity": {"valid": True, "valueMissing": False, "typeMismatch": False},
                    "native_validation_message": "",
                    "custom_error_messages": [],
                },
            )
        )

    async def inspect_table(
        self,
        session_id: str,
        *,
        owner_id: str,
        locator: LocatorSpec | None = None,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        _ = (session_id, owner_id, locator, max_rows)
        return dict(self.table_data)

    async def get_network_events(
        self, session_id: str, *, owner_id: str, since_seq: int = 0
    ) -> list[dict[str, Any]]:
        _ = (session_id, owner_id)
        return [e for e in self.network_events if int(e.get("sequence_id", 0)) > since_seq]

    async def get_console_events(
        self, session_id: str, *, owner_id: str, since_seq: int = 0
    ) -> list[dict[str, Any]]:
        _ = (session_id, owner_id)
        return [e for e in self.console_events if int(e.get("sequence_id", 0)) > since_seq]

    async def get_redacted_response_body(
        self, session_id: str, *, owner_id: str, sequence_id: int | None
    ) -> str | None:
        _ = (session_id, owner_id)
        return self.response_bodies.get(sequence_id) if sequence_id is not None else None


@pytest.fixture
def mod6_settings(tmp_path: Path) -> Settings:
    return Settings(
        APP_ENV="testing",
        DATABASE_URL=f"sqlite:///{(tmp_path / 'm6.db').as_posix()}",
        STORAGE_DIR=str(tmp_path / "storage"),
        BROWSER_ALLOW_LOCALHOST=True,
        BROWSER_ALLOWED_ORIGINS=["http://127.0.0.1:8000"],
        ASSERTION_DEFAULT_TIMEOUT_MS=500,
        ASSERTION_MAX_TIMEOUT_MS=2000,
    )


def test_precondition_validator_gates(mod6_settings: Settings) -> None:
    """Verify precondition blocking on missing credentials and inconclusive on seed_data/unsupported."""
    validator = PreconditionValidator(mod6_settings)

    # Missing authenticated credential ref -> blocked
    res_auth = validator.validate(
        test_case={
            "id": "tc1",
            "preconditions": [
                {
                    "id": "p1",
                    "precondition_type": "authenticated_test_account",
                    "description": "Signed in QA user",
                    "test_data_ref": "secret://qa_pass",
                }
            ],
            "steps": [{"action": "navigate", "url": "http://127.0.0.1:8000/"}],
        },
        plan_valid=True,
        approved_version_id="ver1",
        base_url="http://127.0.0.1:8000",
        browser_session_id="sess1",
        current_observation={"url": "http://127.0.0.1:8000/"},
        credential_vault={},
    )
    assert not res_auth.all_satisfied
    assert res_auth.gate_outcome == "blocked"

    # seed_data cannot be machine-verified -> inconclusive (never silently skipped)
    res_seed = validator.validate(
        test_case={
            "id": "tc2",
            "preconditions": [
                {"id": "p2", "precondition_type": "seed_data", "description": "DB has order #99"}
            ],
            "steps": [{"action": "navigate", "url": "http://127.0.0.1:8000/"}],
        },
        plan_valid=True,
        approved_version_id="ver1",
        base_url="http://127.0.0.1:8000",
        browser_session_id="sess1",
        current_observation={"url": "http://127.0.0.1:8000/"},
        credential_vault={},
    )
    assert not res_seed.all_satisfied
    assert res_seed.gate_outcome == "inconclusive"


@pytest.mark.asyncio
async def test_text_element_and_navigation_assertions(mod6_settings: Settings) -> None:
    """Verify exact/partial/absent/regex text, element absence vs ambiguity, and URL assertions."""
    adapter = RichMockBrowserAdapter()
    adapter.current_url = "http://127.0.0.1:8000/orders?tab=active#top"
    adapter.current_title = "Active   Orders"
    adapter.visible_text = "  Order   Confirmed  "
    adapter.element_counts["missing_btn"] = 0
    adapter.element_counts["multi_rows"] = 3
    adapter.element_states["ambig_btn"] = {
        "error_code": "AMBIGUOUS_LOCATOR",
        "error_message": "Matched 2 elements",
    }
    adapter.element_states["chk_box"] = {"checked": True, "enabled": True, "visible": True}

    engine = AssertionEngine(mod6_settings)
    assertions = [
        # Exact text does NOT weaken case sensitivity by default
        {
            "id": "t_exact_fail",
            "assertion_type": "text_exact",
            "locator": {"strategy": "test_id", "value": "status"},
            "expected_value": "order confirmed",
        },
        {
            "id": "t_ws_pass",
            "assertion_type": "visible_text",
            "locator": {"strategy": "test_id", "value": "status"},
            "expected_value": "Order Confirmed",
            "normalize_whitespace": True,
        },
        {
            "id": "t_absent",
            "assertion_type": "text_absent",
            "locator": {"strategy": "test_id", "value": "status"},
            "expected_value": "Fatal Error",
        },
        {
            "id": "t_regex",
            "assertion_type": "text_regex",
            "locator": {"strategy": "test_id", "value": "status"},
            "expected_value": r"Order\s+Confirmed",
        },
        # ReDoS safety rejection
        {
            "id": "t_redos",
            "assertion_type": "text_regex",
            "locator": {"strategy": "test_id", "value": "status"},
            "expected_value": r"(a+)+b",
        },
        {
            "id": "e_absent",
            "assertion_type": "element_absent",
            "locator": {"strategy": "test_id", "value": "missing_btn"},
        },
        {
            "id": "e_count",
            "assertion_type": "element_count",
            "locator": {"strategy": "test_id", "value": "multi_rows"},
            "expected_count": 3,
        },
        {
            "id": "e_ambig",
            "assertion_type": "element_visible",
            "locator": {"strategy": "test_id", "value": "ambig_btn"},
        },
        {
            "id": "e_chk",
            "assertion_type": "element_checked",
            "locator": {"strategy": "test_id", "value": "chk_box"},
        },
        {
            "id": "n_url",
            "assertion_type": "expected_url",
            "expected_value": "http://127.0.0.1:8000/orders",
            "match_mode": "exact",
            "ignore_query": True,
            "ignore_fragment": True,
        },
        {
            "id": "n_origin",
            "assertion_type": "expected_origin",
            "expected_value": "http://127.0.0.1:8000",
        },
        {
            "id": "n_path",
            "assertion_type": "expected_path",
            "expected_value": "/orders",
            "match_mode": "exact",
        },
    ]

    details = await engine.evaluate_detailed(
        browser_adapter=adapter,
        session_id="s1",
        owner_id="qa",
        assertions=assertions,
    )
    by_id = {d.assertion_id: d for d in details}
    assert by_id["t_exact_fail"].status == "failed"
    assert by_id["t_ws_pass"].status == "passed"
    assert by_id["t_absent"].status == "passed"
    assert by_id["t_regex"].status == "passed"
    assert by_id["t_redos"].status == "error"
    assert by_id["e_absent"].status == "passed"
    assert by_id["e_count"].status == "passed"
    assert by_id["e_ambig"].status == "error"  # Ambiguity is error (automation_error), NOT failed!
    assert by_id["e_chk"].status == "passed"
    assert by_id["n_url"].status == "passed"
    assert by_id["n_origin"].status == "passed"
    assert by_id["n_path"].status == "passed"


@pytest.mark.asyncio
async def test_form_table_pagination_network_and_redaction(mod6_settings: Settings) -> None:
    """Verify form validity, redacted fields, pagination limits, network status correlation, and console checks."""
    adapter = RichMockBrowserAdapter()
    adapter.element_states["pw_input"] = {"value": "[REDACTED]", "visible": True}
    adapter.form_validities["email_bad"] = {
        "tag": "input",
        "input_type": "email",
        "value": "not-an-email",
        "native_valid": False,
        "validity": {"valid": False, "typeMismatch": True, "valueMissing": False},
        "native_validation_message": "Please include an '@' in the email address.",
        "custom_error_messages": [],
    }
    adapter.table_data["has_pagination"] = True
    adapter.network_events = [
        {"sequence_id": 1, "event_type": "http_response", "method": "GET", "url": "http://127.0.0.1:8000/api/heartbeat", "status_code": 400, "duration_ms": 12.0},
        {"sequence_id": 2, "event_type": "http_error", "method": "POST", "url": "http://127.0.0.1:8000/api/submit", "status_code": 400, "duration_ms": 45.0},
    ]
    adapter.response_bodies[2] = '{"error":"Invalid input","token":"Bearer abc_secret_xyz"}'

    engine = AssertionEngine(mod6_settings)
    assertions = [
        {
            "id": "f_pw",
            "assertion_type": "expected_field_value",
            "locator": {"strategy": "test_id", "value": "pw_input"},
            "expected_value": "Secret",
        },
        {
            "id": "f_email_invalid",
            "assertion_type": "email_format_valid",
            "locator": {"strategy": "test_id", "value": "email_bad"},
            "expected_value": False,
        },
        {
            "id": "tbl_col",
            "assertion_type": "table_column_value",
            "column_name": "Status",
            "row_text": "Alpha Widget",
            "expected_value": "Active",
        },
        # Paginated table global record_absent with page_scoped=False -> inconclusive!
        {
            "id": "tbl_paged_absent",
            "assertion_type": "record_absent",
            "expected_value": "Missing Record",
            "page_scoped": False,
        },
        # Paginated table explicit current-page-only -> passed with explicit note
        {
            "id": "tbl_page_only",
            "assertion_type": "record_absent",
            "expected_value": "Missing Record",
            "page_scoped": True,
        },
        # Negative HTTP 400 test excluding unrelated /api/heartbeat
        {
            "id": "net_400_expected",
            "assertion_type": "http_status",
            "expected_method": "POST",
            "expected_endpoint": "/api/submit",
            "expected_status": 400,
        },
        {
            "id": "net_unrelated_ignored",
            "assertion_type": "http_request_absent",
            "expected_endpoint": "/api/delete",
            "ignore_url_patterns": ["/api/heartbeat"],
        },
        {
            "id": "net_body_unauth",
            "assertion_type": "http_response_body",
            "expected_endpoint": "/api/submit",
            "expected_value": "Invalid input",
            "allow_response_body_check": False,
        },
        {
            "id": "net_body_auth",
            "assertion_type": "http_response_body",
            "expected_endpoint": "/api/submit",
            "expected_value": "Invalid input",
            "allow_response_body_check": True,
        },
        {
            "id": "unsupported_future",
            "assertion_type": "magic_ai_check",
            "expected_value": "ok",
        },
    ]

    details = await engine.evaluate_detailed(
        browser_adapter=adapter,
        session_id="s1",
        owner_id="qa",
        assertions=assertions,
    )
    by_id = {d.assertion_id: d for d in details}
    assert by_id["f_pw"].status == "inconclusive"
    assert by_id["f_email_invalid"].status == "passed"
    assert by_id["tbl_col"].status == "passed"
    assert by_id["tbl_paged_absent"].status == "inconclusive"
    assert by_id["tbl_page_only"].status == "passed"
    assert "current page only" in by_id["tbl_page_only"].message
    assert by_id["net_400_expected"].status == "passed"
    assert by_id["net_unrelated_ignored"].status == "passed"
    assert by_id["net_body_unauth"].status == "unsupported"
    assert by_id["net_body_auth"].status == "passed"
    assert by_id["unsupported_future"].status == "unsupported"


@pytest.mark.asyncio
async def test_dynamic_polling_and_timeout_handling(mod6_settings: Settings) -> None:
    """Verify bounded auto-polling succeeds when delayed element appears and fails cleanly on timeout."""
    adapter = RichMockBrowserAdapter()
    adapter.dynamic_appear_after_checks = 3
    engine = AssertionEngine(mod6_settings)

    ok_res = await engine.evaluate_detailed(
        browser_adapter=adapter,
        session_id="s1",
        owner_id="qa",
        assertions=[
            {
                "id": "dyn_ok",
                "assertion_type": "element_visible",
                "locator": {"strategy": "test_id", "value": "dynamic_el"},
                "timeout_ms": 1000,
            }
        ],
    )
    assert ok_res[0].status == "passed"

    adapter._vis_checks = 0
    adapter.dynamic_appear_after_checks = 999
    timeout_res = await engine.evaluate_detailed(
        browser_adapter=adapter,
        session_id="s1",
        owner_id="qa",
        assertions=[
            {
                "id": "dyn_timeout",
                "assertion_type": "element_visible",
                "locator": {"strategy": "test_id", "value": "dynamic_el"},
                "timeout_ms": 250,
            }
        ],
    )
    assert timeout_res[0].status == "failed"
    assert timeout_res[0].timed_out is True


def test_classifier_hard_soft_and_contradictory_evidence() -> None:
    """Verify critical vs soft assertion rules and multi-layer contradiction detection."""
    classifier = ResultClassifier()

    # UI passed while critical network failed -> MUST fail and flag contradiction
    out = classifier.classify_case(
        assertions=[
            AssertionEvaluationDetail(assertion_type="visible_text", status="passed", critical=True, validation_layer="ui"),
            AssertionEvaluationDetail(assertion_type="http_status", status="failed", critical=True, validation_layer="network", message="Expected HTTP 201, got 500"),
        ]
    )
    assert out.outcome == "failed"
    assert len(out.contradictory_evidence) == 1

    # All required critical assertions passed + non-critical soft assertion failed -> passed with soft failure count
    out_soft = classifier.classify_case(
        assertions=[
            AssertionEvaluationDetail(assertion_type="expected_url", status="passed", critical=True, validation_layer="navigation"),
            AssertionEvaluationDetail(assertion_type="visible_text", status="failed", critical=False, validation_layer="ui", message="Optional subtitle changed"),
        ]
    )
    assert out_soft.outcome == "passed"
    assert out_soft.soft_failure_count == 1

    # Ambiguous locator error -> automation_error (not failed)
    out_err = classifier.classify_case(
        assertions=[
            AssertionEvaluationDetail(assertion_type="element_visible", status="error", critical=True, failure_reason="AMBIGUOUS_LOCATOR", message="Matched 2 elements")
        ]
    )
    assert out_err.outcome == "automation_error"


@pytest.mark.asyncio
async def test_cleanup_manager_and_isolation_manager(mod6_settings: Settings) -> None:
    """Verify approved cleanup runs once, skips unapproved/LLM cleanup, and isolates failed cleanup."""
    adapter = RichMockBrowserAdapter(
        scripted_behaviors=[
            {"action": "click", "result": {"action": "click", "status": "error", "error_code": "ELEMENT_NOT_FOUND", "error_message": "Gone"}}
        ]
    )
    step_exec = StepExecutor(mod6_settings)
    cleanup_mgr = CleanupManager(mod6_settings, step_exec)

    items = await cleanup_mgr.run_cleanup(
        browser_adapter=adapter,
        session_id="s1",
        owner_id="qa",
        execution_id="exec1",
        test_case={
            "id": "tc1",
            "cleanup_steps": [
                {"step_order": 1, "action": "click", "locator": {"strategy": "test_id", "value": "del"}, "approved": True},
                {"step_order": 2, "action": "click", "locator": {"strategy": "test_id", "value": "llm"}, "approved": False, "llm_suggested_only": True},
            ],
        },
        credential_vault={},
    )
    assert len(items) == 2
    assert items[0].status == "failed"  # Ran once without blind retry
    assert items[1].status == "skipped"  # Unapproved/LLM cleanup skipped
    assert sum(1 for c in adapter.calls if c.get("action") == "click") == 1

    iso = TestIsolationManager(mod6_settings)
    assert iso.should_isolate_before_case(test_index=1, test_case={"id": "tc2"}, current_session_id="s1") is True
    assert iso.should_isolate_before_case(test_index=1, test_case={"id": "tc2", "requires_shared_session": True}, current_session_id="s1") is False


def test_metrics_calculator_and_zero_denominators() -> None:
    """Verify all 17 metrics and zero-denominator guards."""
    calc = ExecutionMetricsCalculator()

    empty_m = calc.calculate(total_planned_tests=0, case_rows=[], assertion_rows=[])
    assert empty_m.total_planned_tests == 0
    assert empty_m.assertion_evaluation_coverage == 0.0
    assert empty_m.test_evaluation_coverage == 0.0
    assert empty_m.pass_rate_among_evaluated_tests == 0.0
    assert empty_m.average_test_duration_ms == 0.0

    t0 = utc_now()
    cases = [
        SimpleNamespace(outcome="passed", duration_ms=100.0, started_at=t0, completed_at=t0 + timedelta(milliseconds=100)),
        SimpleNamespace(outcome="failed", duration_ms=200.0, started_at=t0, completed_at=t0 + timedelta(milliseconds=200)),
        SimpleNamespace(outcome="inconclusive", duration_ms=50.0, started_at=t0, completed_at=t0 + timedelta(milliseconds=50)),
        SimpleNamespace(outcome="blocked", duration_ms=None, started_at=None, completed_at=None),
    ]
    asserts = [
        SimpleNamespace(status="passed"),
        SimpleNamespace(status="passed"),
        SimpleNamespace(status="failed"),
        SimpleNamespace(status="inconclusive"),
    ]
    m = calc.calculate(
        total_planned_tests=5,
        case_rows=cases,
        assertion_rows=asserts,
        total_execution_duration_ms=500.0,
    )
    assert m.total_planned_tests == 5
    assert m.total_attempted_tests == 4
    assert m.passed_tests == 1
    assert m.failed_tests == 1
    assert m.blocked_tests == 1
    assert m.inconclusive_tests == 1
    assert m.total_assertions == 4
    assert m.passed_assertions == 2
    assert m.failed_assertions == 1
    assert m.assertion_evaluation_coverage == 0.75
    assert m.test_evaluation_coverage == 0.6
    assert m.pass_rate_among_evaluated_tests == 0.5
    assert m.average_test_duration_ms == 116.67
    assert m.total_execution_duration_ms == 500.0
