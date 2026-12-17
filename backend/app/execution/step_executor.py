"""Deterministic browser step validation and execution service reusing Module 2."""

import time
from typing import Any

from app.agents.failures import classify_action_failure
from app.core.config import Settings
from app.core.exceptions import TargetNotAuthorisedError, ZTestException
from app.core.security import redact_sensitive_text, sanitise_url, validate_target_url_policy
from app.execution.schemas import StepExecutionDetail
from app.schemas.browser import LocatorSpec, SupportedActionName
from app.test_data.runtime_resolver import RuntimeDataResolver
from app.utils.datetime import utc_now

_SUPPORTED_ACTIONS: frozenset[str] = frozenset(SupportedActionName.__args__)  # type: ignore[attr-defined]


class StepExecutor:
    """Validates approved step permissions/parameters and runs Module 2 browser tools."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @staticmethod
    def sanitise_step_parameters(step: dict[str, Any]) -> dict[str, Any]:
        """Produce a credential-free parameter dictionary safe for persistence."""
        has_secret_ref = bool(step.get("test_data_ref"))
        raw_val = step.get("input_value")
        locator = step.get("locator")
        is_sensitive_locator = False
        if isinstance(locator, dict):
            loc_str = str(locator.get("value") or locator.get("name") or "").lower()
            is_sensitive_locator = any(
                k in loc_str for k in ("password", "passwd", "secret", "token", "api_key")
            )

        safe_value: str | None
        if has_secret_ref or is_sensitive_locator:
            safe_value = "[REDACTED]" if (raw_val is not None or has_secret_ref) else None
        elif isinstance(raw_val, str):
            safe_value = redact_sensitive_text(raw_val)
        else:
            safe_value = None

        return {
            "step_order": int(step.get("step_order", 0)),
            "action": str(step.get("action", "")),
            "locator": locator,
            "url": sanitise_url(str(step["url"])) if step.get("url") else None,
            "input_value": safe_value,
            "test_data_ref": step.get("test_data_ref"),
            "key": step.get("key"),
            "attribute": step.get("attribute"),
            "wait_state": step.get("wait_state"),
        }

    def validate_step(self, step: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        """Validate action allowlist, URL security policy, and required parameters."""
        action = str(step.get("action", ""))
        if step.get("is_future_capability") or action not in _SUPPORTED_ACTIONS:
            return False, "UNSUPPORTED_ACTION", f"Action '{action}' is not permitted or unsupported."

        if action == "navigate":
            url = step.get("url")
            if not url:
                return False, "VALIDATION_ERROR", "Action 'navigate' requires 'url'."
            try:
                validate_target_url_policy(str(url), self.settings)
            except TargetNotAuthorisedError as exc:
                return False, "TARGET_NOT_AUTHORISED", exc.message

        if action in {
            "click",
            "clear",
            "check",
            "uncheck",
            "read_text",
            "is_visible",
            "is_enabled",
            "wait_for_element",
            "fill",
            "select_option",
            "read_attribute",
        } and not step.get("locator"):
            return False, "VALIDATION_ERROR", f"Action '{action}' requires 'locator'."

        if action == "press_key" and not str(step.get("key") or "").strip():
            return False, "VALIDATION_ERROR", "Action 'press_key' requires 'key'."

        if action == "read_attribute" and not str(step.get("attribute") or "").strip():
            return False, "VALIDATION_ERROR", "Action 'read_attribute' requires 'attribute'."

        return True, None, None

    async def execute_step(
        self,
        *,
        browser_adapter: Any,
        session_id: str | None,
        owner_id: str,
        execution_id: str,
        test_case_id: str,
        step: dict[str, Any],
        credential_vault: dict[str, str],
        runtime_resolver: RuntimeDataResolver | None = None,
    ) -> tuple[dict[str, Any], StepExecutionDetail]:
        """Execute a validated step with timing and sanitised metadata."""
        started_at = utc_now()
        t0 = time.perf_counter()
        action = str(step.get("action", ""))
        step_order = int(step.get("step_order", 0))
        step_id = str(step.get("id") or f"{test_case_id}:step:{step_order}")
        sanitised_params = self.sanitise_step_parameters(step)

        if not session_id:
            completed_at = utc_now()
            dur = round((time.perf_counter() - t0) * 1000, 2)
            raw_res = {
                "action": action,
                "status": "error",
                "duration_ms": dur,
                "data": {},
                "error_code": "BROWSER_UNAVAILABLE",
                "error_message": "Browser session missing during step execution.",
            }
            detail = StepExecutionDetail(
                execution_id=execution_id,
                test_case_id=test_case_id,
                step_id=step_id,
                step_order=step_order,
                action=action,
                status="error",
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=dur,
                sanitised_parameters=sanitised_params,
                observed_result={},
                error_code="BROWSER_UNAVAILABLE",
                error_message="Browser session missing during step execution.",
                failure_category="browser_crash",
            )
            return raw_res, detail

        valid, err_code, err_msg = self.validate_step(step)
        if not valid:
            completed_at = utc_now()
            dur = round((time.perf_counter() - t0) * 1000, 2)
            failure = classify_action_failure(error_code=err_code, error_message=err_msg, action=action)
            raw_res = {
                "action": action,
                "status": "error",
                "duration_ms": dur,
                "data": {},
                "error_code": err_code,
                "error_message": err_msg,
            }
            detail = StepExecutionDetail(
                execution_id=execution_id,
                test_case_id=test_case_id,
                step_id=step_id,
                step_order=step_order,
                action=action,
                status="blocked" if failure.category == "security_policy_violation" else "error",
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=dur,
                sanitised_parameters=sanitised_params,
                observed_result={},
                error_code=err_code,
                error_message=err_msg,
                failure_category=failure.category,
            )
            return raw_res, detail

        # Resolve dataset/static/unique/capture/credential references in memory only
        resolver = runtime_resolver or RuntimeDataResolver(credential_vault=credential_vault)
        fill_value = step.get("input_value")
        try:
            if resolver.dataset_values or (fill_value is not None and isinstance(fill_value, str) and "://" in fill_value) or (
                step.get("test_data_ref") and str(step["test_data_ref"]).startswith(("dataset://", "unique://", "capture://", "static://"))
            ):
                resolved_val, _ = resolver.resolve_step_input(step)
                fill_value = str(resolved_val) if resolved_val is not None else None
            elif step.get("test_data_ref") and fill_value is None:
                ref = str(step["test_data_ref"])
                stripped = ref.removeprefix("secret://")
                fill_value = credential_vault.get(ref, credential_vault.get(stripped, "test_synthetic_value"))
        except ZTestException as exc:
            completed_at = utc_now()
            dur = round((time.perf_counter() - t0) * 1000, 2)
            raw_res = {
                "action": action,
                "status": "error",
                "duration_ms": dur,
                "data": {},
                "error_code": exc.error_code,
                "error_message": exc.message,
            }
            detail = StepExecutionDetail(
                execution_id=execution_id,
                test_case_id=test_case_id,
                step_id=step_id,
                step_order=step_order,
                action=action,
                status="error",
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=dur,
                sanitised_parameters=sanitised_params,
                observed_result={},
                error_code=exc.error_code,
                error_message=exc.message,
                failure_category="precondition_failure",
            )
            return raw_res, detail

        cursor_before = {"network_seq": 0, "console_seq": 0}
        if hasattr(browser_adapter, "get_telemetry_cursor"):
            cursor_before = await browser_adapter.get_telemetry_cursor(session_id, owner_id=owner_id)

        loc = LocatorSpec(**step["locator"]) if step.get("locator") else None
        try:
            raw_res = await browser_adapter.execute_action(
                session_id=session_id,
                owner_id=owner_id,
                action=action,
                locator=loc,
                url=step.get("url"),
                value=fill_value,
                key=step.get("key"),
                attribute=step.get("attribute"),
                scroll_x=int(step.get("scroll_x") or 0),
                scroll_y=int(step.get("scroll_y") or 500),
                wait_state=str(step.get("wait_state") or "visible"),
                timeout_ms=step.get("timeout_ms"),
            )
        except ZTestException as exc:
            raw_res = {
                "action": action,
                "status": "error",
                "session_id": session_id,
                "duration_ms": 0.0,
                "data": {},
                "error_code": exc.error_code,
                "error_message": exc.message,
            }
        except Exception as exc:
            raw_res = {
                "action": action,
                "status": "error",
                "session_id": session_id,
                "duration_ms": 0.0,
                "data": {},
                "error_code": "BROWSER_ACTION_FAILED",
                "error_message": redact_sensitive_text(str(exc)),
            }

        cursor_after = {"network_seq": cursor_before["network_seq"], "console_seq": cursor_before["console_seq"]}
        if hasattr(browser_adapter, "get_telemetry_cursor"):
            try:
                cursor_after = await browser_adapter.get_telemetry_cursor(session_id, owner_id=owner_id)
            except Exception:
                pass

        completed_at = utc_now()
        dur = float(raw_res.get("duration_ms") or round((time.perf_counter() - t0) * 1000, 2))
        status_str = "success" if raw_res.get("status") == "success" else "error"
        failure_cat = None
        if status_str != "success":
            failure_cat = classify_action_failure(
                error_code=raw_res.get("error_code"),
                error_message=raw_res.get("error_message"),
                action=action,
            ).category

        evidence_refs: list[dict[str, Any]] = [
            {
                "kind": "telemetry_window",
                "network_seq_start": cursor_before.get("network_seq", 0),
                "network_seq_end": cursor_after.get("network_seq", 0),
                "console_seq_start": cursor_before.get("console_seq", 0),
                "console_seq_end": cursor_after.get("console_seq", 0),
            }
        ]
        if action == "capture_screenshot" and status_str == "success" and raw_res.get("data"):
            evidence_refs.append({"kind": "screenshot", **dict(raw_res["data"])})

        detail = StepExecutionDetail(
            execution_id=execution_id,
            test_case_id=test_case_id,
            step_id=step_id,
            step_order=step_order,
            action=action,
            status=status_str,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=dur,
            sanitised_parameters=sanitised_params,
            observed_result=dict(raw_res.get("data") or {}),
            error_code=raw_res.get("error_code"),
            error_message=redact_sensitive_text(raw_res["error_message"]) if raw_res.get("error_message") else None,
            failure_category=failure_cat,
            evidence_refs=evidence_refs,
        )
        return raw_res, detail
