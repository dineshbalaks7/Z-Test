"""Deterministic failure-detection rule engine evaluated strictly against approved expectations."""

from urllib.parse import urlparse

from app.core.config import Settings
from app.schemas.rca import FailureContextSchema, MatchedRuleResultSchema

RULE_ENGINE_VERSION = "10.0.0"

_AUTOMATION_CATEGORIES = frozenset(
    {
        "locator_not_found",
        "ambiguous_locator",
        "stale_element_reference",
        "unsupported_action",
        "internal_execution_error",
    }
)
_ENVIRONMENT_CODES = frozenset({"BROWSER_UNAVAILABLE", "TARGET_NOT_AUTHORISED", "EXECUTION_TIMEOUT"})


class DeterministicRuleEngine:
    """Applies transparent deterministic RCA rules before optional LLM disambiguation."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def evaluate(self, ctx: FailureContextSchema) -> list[MatchedRuleResultSchema]:
        if not self.settings.RCA_RULE_ENGINE_ENABLED:
            return []

        results: list[MatchedRuleResultSchema] = []

        # 0. Guard automation & infrastructure/blocked outcomes FIRST so they are never treated as app bugs
        step_cats = {
            str(item.attributes.get("failure_category") or "")
            for item in ctx.evidence_items.values()
            if item.attributes.get("failure_category")
        }
        step_codes = {
            str(s.get("error_code") or "")
            for s in ctx.failed_steps
            if s.get("error_code")
        }
        if ctx.original_test_outcome == "automation_error" or bool(step_cats & _AUTOMATION_CATEGORIES):
            step_ids = [s["evidence_id"] for s in ctx.failed_steps]
            heal_ids = [h["evidence_id"] for h in ctx.healing_attempts]
            results.append(
                MatchedRuleResultSchema(
                    rule_id="rule_automation_failure",
                    rule_name="Test Automation Failure",
                    failure_categories=["automation_failure"],
                    suspected_layers=["test_automation_infrastructure"],
                    observed_location_layer="test_automation_infrastructure",
                    supporting_evidence_ids=step_ids + heal_ids,
                    observed_facts=[
                        f"Test ended with '{ctx.original_test_outcome}' during browser step automation."
                    ],
                    known_limitations=[
                        "Automation failures (missing/ambiguous locators, stale refs, or browser issues) are not confirmed application defects."
                    ],
                    summary="Failure originated in test automation locator resolution or browser control.",
                )
            )
            return results

        if ctx.original_test_outcome == "blocked" or bool(step_codes & _ENVIRONMENT_CODES):
            step_ids = [s["evidence_id"] for s in ctx.failed_steps]
            results.append(
                MatchedRuleResultSchema(
                    rule_id="rule_environment_or_blocked",
                    rule_name="Environment or Precondition Failure",
                    failure_categories=["environment_failure"],
                    suspected_layers=["environment"],
                    observed_location_layer="environment",
                    supporting_evidence_ids=step_ids,
                    observed_facts=[
                        f"Execution was blocked or hit an environment/policy boundary ({sorted(step_codes) or ['precondition']})."
                    ],
                    summary="Execution could not proceed due to environment availability or unmet preconditions.",
                )
            )
            return results

        base_url_host = ""
        for a in ctx.failed_assertions:
            if a.get("actual_value") and str(a["actual_value"]).startswith("http"):
                base_url_host = urlparse(str(a["actual_value"])).netloc.lower()
                break

        # 1. Unexpected HTTP 5xx
        http_5xx = [
            n
            for n in ctx.relevant_network_events
            if n.get("status_category") == "unexpected_http_error"
            and isinstance(n.get("status_code"), int)
            and int(n["status_code"]) >= 500
        ]
        if http_5xx:
            ids = [n["evidence_id"] for n in http_5xx]
            eps = sorted({f"{n['method']} {n['endpoint_path']} -> {n['status_code']}" for n in http_5xx})
            results.append(
                MatchedRuleResultSchema(
                    rule_id="rule_unexpected_http_5xx",
                    rule_name="Unexpected HTTP 5xx Server Error",
                    failure_categories=["backend_api_failure"],
                    suspected_layers=["backend_api", "business_logic"],
                    observed_location_layer="backend_api",
                    supporting_evidence_ids=ids,
                    observed_facts=[f"Observed unexpected server error response(s): {', '.join(eps)}."],
                    known_limitations=[
                        "HTTP 5xx status is directly observed on the network, while internal stack traces or database exceptions require server log inspection."
                    ],
                    summary=f"Backend API returned HTTP 5xx on {len(http_5xx)} unexpected request(s).",
                    requires_llm_disambiguation=(len(ctx.failed_assertions) > 0),
                )
            )

        # 2. Unexpected HTTP 4xx (excluding negative-test expected 4xx!)
        http_4xx = [
            n
            for n in ctx.relevant_network_events
            if n.get("status_category") == "unexpected_http_error"
            and isinstance(n.get("status_code"), int)
            and 400 <= int(n["status_code"]) < 500
        ]
        if http_4xx:
            codes = {int(n["status_code"]) for n in http_4xx}
            ids = [n["evidence_id"] for n in http_4xx]
            if 401 in codes:
                results.append(
                    MatchedRuleResultSchema(
                        rule_id="rule_unexpected_http_401",
                        rule_name="Unexpected Authentication Failure (401)",
                        failure_categories=["authentication_failure"],
                        suspected_layers=["authentication", "backend_api"],
                        observed_location_layer="authentication",
                        supporting_evidence_ids=ids,
                        observed_facts=["Observed unexpected HTTP 401 Unauthorized response during non-negative flow."],
                        summary="Request was rejected with unexpected HTTP 401 authentication failure.",
                    )
                )
            if 403 in codes:
                results.append(
                    MatchedRuleResultSchema(
                        rule_id="rule_unexpected_http_403",
                        rule_name="Unexpected Authorisation Failure (403)",
                        failure_categories=["authorisation_failure"],
                        suspected_layers=["authorisation", "backend_api"],
                        observed_location_layer="authorisation",
                        supporting_evidence_ids=ids,
                        observed_facts=["Observed unexpected HTTP 403 Forbidden response."],
                        summary="Request lacked required permissions (unexpected HTTP 403).",
                    )
                )
            other_4xx = codes - {401, 403}
            if other_4xx:
                cats = ["validation_failure"] if other_4xx & {400, 422} else ["backend_api_failure"]
                results.append(
                    MatchedRuleResultSchema(
                        rule_id="rule_unexpected_http_4xx",
                        rule_name="Unexpected HTTP 4xx Client/API Error",
                        failure_categories=cats,  # type: ignore[arg-type]
                        suspected_layers=["backend_api", "frontend_application_logic"],
                        observed_location_layer="backend_api",
                        supporting_evidence_ids=ids,
                        observed_facts=[f"Observed unexpected HTTP {sorted(other_4xx)} response(s)."],
                        summary="API rejected request with unexpected 4xx client/validation status.",
                        requires_llm_disambiguation=True,
                    )
                )

        # 3. Network transport failures & incomplete/cancelled requests & external integration
        net_fail = [
            n
            for n in ctx.relevant_network_events
            if n.get("status_category") in {"transport_failure", "incomplete"}
        ]
        if net_fail:
            ext_fail = [
                n for n in net_fail
                if base_url_host and urlparse(str(n.get("sanitised_url") or "")).netloc.lower() not in {"", base_url_host}
            ]
            cats = ["integration_failure", "network_failure"] if ext_fail else ["network_failure"]
            layers = ["external_integration", "network"] if ext_fail else ["network"]
            results.append(
                MatchedRuleResultSchema(
                    rule_id="rule_network_transport_failure",
                    rule_name="Network Transport or Incomplete Request Failure",
                    failure_categories=cats,  # type: ignore[arg-type]
                    suspected_layers=layers,  # type: ignore[arg-type]
                    observed_location_layer="external_integration" if ext_fail else "network",
                    supporting_evidence_ids=[n["evidence_id"] for n in net_fail],
                    observed_facts=[
                        f"Network transport failure/incomplete request on {net_fail[0].get('endpoint_path')}: {net_fail[0].get('failure_reason')}."
                    ],
                    summary="One or more network requests failed at transport level or remained incomplete.",
                )
            )

        # 4. JavaScript exceptions & related console errors (ignore unrelated info/noise!)
        js_errors = [
            c
            for c in ctx.relevant_console_errors
            if c.get("event_type") in {"pageerror", "console_error"}
        ]
        no_js_err_asserts = [
            a for a in ctx.failed_assertions if a.get("assertion_type") in {"no_console_errors", "no_js_errors"}
        ]
        if js_errors and (no_js_err_asserts or len(ctx.failed_assertions) > 0 or not http_5xx):
            results.append(
                MatchedRuleResultSchema(
                    rule_id="rule_javascript_exception",
                    rule_name="Frontend JavaScript Exception / Console Error",
                    failure_categories=["frontend_failure"],
                    suspected_layers=["frontend_application_logic", "user_interface"],
                    observed_location_layer="frontend_application_logic",
                    supporting_evidence_ids=[c["evidence_id"] for c in js_errors] + [a["evidence_id"] for a in no_js_err_asserts],
                    observed_facts=[
                        f"Captured {len(js_errors)} JS/console error(s) (e.g. '{js_errors[0].get('message', '')[:120]}')."
                    ],
                    summary="Uncaught JavaScript exception or console error observed in browser execution.",
                )
            )

        # 5. Assertion-specific deterministic rules
        for a in ctx.failed_assertions:
            a_type = str(a.get("assertion_type") or "")
            a_eid = str(a["evidence_id"])
            act_str = str(a.get("actual_value") or "").lower()
            exp_str = str(a.get("expected_value") or "")

            if a_type in {"expected_url", "expected_url_path", "expected_origin", "navigation_completed", "expected_title"}:
                is_auth_redir = "/login" in act_str or "sign in" in act_str
                results.append(
                    MatchedRuleResultSchema(
                        rule_id="rule_navigation_or_auth_redirect" if is_auth_redir else "rule_navigation_mismatch",
                        rule_name="Authentication Redirect or Navigation Mismatch" if is_auth_redir else "Navigation Assertion Mismatch",
                        failure_categories=["authentication_failure", "navigation_failure"] if is_auth_redir else ["navigation_failure"],
                        suspected_layers=["authentication", "frontend_application_logic"] if is_auth_redir else ["frontend_application_logic", "user_interface"],
                        observed_location_layer="authentication" if is_auth_redir else "user_interface",
                        supporting_evidence_ids=[a_eid],
                        observed_facts=[
                            f"Navigation assertion '{a_type}' failed: expected '{exp_str}', observed '{a.get('actual_value')}'."
                        ],
                        summary="Application navigated to an unexpected URL/title instead of the approved destination.",
                    )
                )
            elif a_type == "http_response_duration":
                results.append(
                    MatchedRuleResultSchema(
                        rule_id="rule_performance_threshold",
                        rule_name="Performance Threshold Violation",
                        failure_categories=["performance_failure"],
                        suspected_layers=["backend_api", "network"],
                        observed_location_layer="backend_api",
                        supporting_evidence_ids=[a_eid] + [n["evidence_id"] for n in ctx.relevant_network_events[:3]],
                        observed_facts=[
                            f"Response latency assertion failed: limit={exp_str}, actual={a.get('actual_value')}."
                        ],
                        summary="Observed HTTP response duration exceeded approved latency threshold.",
                    )
                )
            elif a_type == "record_persisted_after_reload":
                results.append(
                    MatchedRuleResultSchema(
                        rule_id="rule_persistence_behaviour",
                        rule_name="Post-Reload Persistence Failure",
                        failure_categories=["persistence_behaviour_failure"],
                        suspected_layers=["database_or_persistence", "backend_api"],
                        observed_location_layer="user_interface",
                        supporting_evidence_ids=[a_eid],
                        observed_facts=[
                            f"Record visibility failed to persist across page reload (assertion '{a_type}')."
                        ],
                        known_limitations=[
                            "Persistence failure is inferred from UI reload observation; direct database rows and API commit logs were not inspected."
                        ],
                        summary="Application state did not persist across reload.",
                        requires_llm_disambiguation=True,
                    )
                )
            elif a_type in {"validation_message", "field_validity", "required_field_invalid", "email_format_invalid", "input_value"}:
                results.append(
                    MatchedRuleResultSchema(
                        rule_id="rule_form_validation",
                        rule_name="Form Validation Failure",
                        failure_categories=["validation_failure"],
                        suspected_layers=["user_interface", "frontend_application_logic", "backend_api"],
                        observed_location_layer="user_interface",
                        supporting_evidence_ids=[a_eid],
                        observed_facts=[
                            f"Validation assertion '{a_type}' failed (expected={exp_str}, actual={a.get('actual_value')})."
                        ],
                        summary="Observed form validation behaviour did not match test expectations.",
                    )
                )
            elif a_type == "http_status":
                # Expected status mismatched (could be negative test receiving 200 instead of 400!)
                exp_st = a.get("expected_status") or (
                    int(exp_str) if str(exp_str).isdigit() else None
                )
                act_st = a.get("actual_value")
                if exp_st in {400, 401, 403, 422} and act_st != exp_st:
                    cat = (
                        "authentication_failure"
                        if exp_st == 401
                        else ("authorisation_failure" if exp_st == 403 else "validation_failure")
                    )
                    results.append(
                        MatchedRuleResultSchema(
                            rule_id="rule_negative_http_expectation_failed",
                            rule_name="Expected Negative HTTP Error Did Not Occur",
                            failure_categories=[cat],  # type: ignore[arg-type]
                            suspected_layers=["backend_api", "validation_failure" if cat == "validation_failure" else cat] if False else ["backend_api", "business_logic"],
                            observed_location_layer="backend_api",
                            supporting_evidence_ids=[a_eid],
                            observed_facts=[
                                f"Negative test expected HTTP {exp_st} on {a.get('expected_endpoint') or 'endpoint'}, but observed {act_st}."
                            ],
                            summary=f"Expected rejection HTTP {exp_st} was not returned by the API.",
                        )
                    )
                elif not http_5xx and not http_4xx:
                    results.append(
                        MatchedRuleResultSchema(
                            rule_id="rule_http_status_mismatch",
                            rule_name="HTTP Status Expectation Mismatch",
                            failure_categories=["backend_api_failure"],
                            suspected_layers=["backend_api"],
                            observed_location_layer="backend_api",
                            supporting_evidence_ids=[a_eid],
                            observed_facts=[f"HTTP status assertion expected {exp_str}, got {act_st}."],
                            summary="Observed HTTP status diverged from expected response code.",
                        )
                    )
            elif a_type not in {"no_console_errors", "no_js_errors"}:
                is_ui_state = a_type in {"element_visible", "element_hidden", "element_enabled", "element_disabled"}
                cat = "ui_functionality_failure" if is_ui_state else "business_logic_failure"
                results.append(
                    MatchedRuleResultSchema(
                        rule_id="rule_business_or_ui_mismatch",
                        rule_name="Business Logic or UI Assertion Mismatch",
                        failure_categories=[cat],  # type: ignore[arg-type]
                        suspected_layers=["business_logic", "frontend_application_logic"] if not is_ui_state else ["user_interface", "frontend_application_logic"],
                        observed_location_layer="user_interface",
                        supporting_evidence_ids=[a_eid],
                        observed_facts=[
                            f"Assertion '{a_type}' failed: expected '{exp_str}', actual '{a.get('actual_value')}'."
                        ],
                        summary="Observed application output or UI state disagreed with approved test expectations.",
                        requires_llm_disambiguation=True,
                    )
                )

        # 6. Contradictory evidence detection (e.g. UI success message vs network failure)
        if ctx.contradictory_evidence:
            contra_net_ids = [
                n["evidence_id"] for n in ctx.relevant_network_events if n.get("status_category") != "success"
            ]
            results.append(
                MatchedRuleResultSchema(
                    rule_id="rule_contradictory_evidence",
                    rule_name="Contradictory UI vs Network/Assertion Evidence",
                    failure_categories=["frontend_failure", "backend_api_failure"],
                    suspected_layers=["frontend_application_logic", "backend_api"],
                    observed_location_layer="user_interface",
                    supporting_evidence_ids=contra_net_ids + [a["evidence_id"] for a in ctx.failed_assertions],
                    contradicting_evidence_ids=[a["evidence_id"] for a in ctx.failed_assertions[:2]],
                    observed_facts=[
                        f"Contradictory evidence observed: {ctx.contradictory_evidence[0][:240]}."
                    ],
                    summary="Frontend displayed an optimistic/conflicting UI state despite backend/network failure.",
                    requires_llm_disambiguation=True,
                )
            )

        # 7. Insufficient evidence negative control (when test failed/inconclusive with zero supporting signals)
        if not results:
            results.append(
                MatchedRuleResultSchema(
                    rule_id="rule_insufficient_evidence",
                    rule_name="Insufficient Failure Evidence",
                    failure_categories=["unknown_failure"],
                    suspected_layers=["unknown"],
                    observed_location_layer="unknown",
                    supporting_evidence_ids=[],
                    observed_facts=[],
                    known_limitations=[
                        "No failing assertion details, failing steps, HTTP errors, or JS console exceptions exist to classify this failure reliably."
                    ],
                    summary="Available evidence is insufficient to determine a root cause category.",
                    requires_llm_disambiguation=True,
                )
            )

        return results
