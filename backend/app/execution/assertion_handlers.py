"""Deterministic Module 6 assertion handlers covering text, element, navigation, form, table, and network."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import re
import time
from typing import Any
from urllib.parse import urlparse

from app.core.config import Settings
from app.core.exceptions import TargetNotAuthorisedError
from app.core.security import redact_sensitive_text, validate_target_url_policy
from app.execution.schemas import AssertionEvaluationDetail
from app.schemas.browser import LocatorSpec

_NON_RETRYABLE_ERROR_CODES = frozenset(
    {
        "AMBIGUOUS_LOCATOR",
        "TARGET_NOT_AUTHORISED",
        "VALIDATION_ERROR",
        "UNSUPPORTED_ACTION",
        "SESSION_ACCESS_DENIED",
        "BROWSER_UNAVAILABLE",
    }
)


@dataclass(slots=True)
class AssertionContext:
    """Execution context supplied to every assertion handler."""

    browser_adapter: Any
    session_id: str | None
    owner_id: str
    settings: Settings
    net_since_seq: int = 0
    console_since_seq: int = 0
    step_telemetry: list[dict[str, Any]] | None = None


class AssertionHandler(ABC):
    """Base contract for deterministic Module 6 assertion handlers."""

    validation_layer: str = "ui"
    supported_types: tuple[str, ...] = ()

    @abstractmethod
    async def evaluate(
        self, spec: dict[str, Any], ctx: AssertionContext
    ) -> AssertionEvaluationDetail:
        """Evaluate an assertion specification deterministically."""


def _normalize_text(text: str, *, normalize_whitespace: bool, case_sensitive: bool) -> str:
    out = text
    if normalize_whitespace:
        out = " ".join(out.split())
    if not case_sensitive:
        out = out.casefold()
    return out


def _compile_safe_regex(pattern: str) -> re.Pattern[str]:
    if len(pattern) > 200:
        raise ValueError("Regex pattern exceeds maximum allowed length (200 chars).")
    # Reject basic nested quantifier ReDoS constructions like (.+)+ or (.*)*
    if re.search(r"\([^)]*[+*][^)]*\)[+*]", pattern):
        raise ValueError("Potentially unsafe nested-quantifier regex pattern rejected.")
    return re.compile(pattern)


def _match_text(
    actual: str,
    expected: str,
    *,
    match_mode: str,
    case_sensitive: bool,
    normalize_whitespace: bool,
) -> tuple[bool, str | None]:
    if match_mode == "regex":
        flags = 0 if case_sensitive else re.IGNORECASE
        pat = _compile_safe_regex(expected)
        compiled = re.compile(pat.pattern, flags) if flags else pat
        candidate = " ".join(actual.split()) if normalize_whitespace else actual
        return bool(compiled.search(candidate)), None

    norm_actual = _normalize_text(
        actual, normalize_whitespace=normalize_whitespace, case_sensitive=case_sensitive
    )
    norm_expected = _normalize_text(
        expected, normalize_whitespace=normalize_whitespace, case_sensitive=case_sensitive
    )
    if match_mode == "exact":
        return norm_actual == norm_expected, None
    return norm_expected in norm_actual, None


def _effective_timeout_ms(spec: dict[str, Any], settings: Settings) -> int:
    raw = spec.get("timeout_ms")
    if raw is None:
        return settings.ASSERTION_DEFAULT_TIMEOUT_MS
    return max(250, min(int(raw), settings.ASSERTION_MAX_TIMEOUT_MS))


async def _poll_condition(
    fn: Callable[[], Awaitable[tuple[bool, Any, str | None, str | None]]],
    *,
    timeout_ms: int,
    interval_ms: int = 100,
) -> tuple[bool, Any, str | None, str | None, bool]:
    """
    Bounded deterministic polling without fixed sleep wasted when satisfied early.

    fn returns: (satisfied, actual_value, error_code, message)
    Returns: (satisfied, actual_value, error_code, message, timed_out)
    """
    deadline = time.perf_counter() + (timeout_ms / 1000.0)
    last_actual: Any = None
    last_code: str | None = None
    last_msg: str | None = None
    while True:
        satisfied, actual, err_code, msg = await fn()
        last_actual, last_code, last_msg = actual, err_code, msg
        if satisfied:
            return True, actual, None, msg, False
        if err_code in _NON_RETRYABLE_ERROR_CODES:
            return False, actual, err_code, msg, False
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return False, last_actual, last_code, last_msg, True
        await asyncio.sleep(min(interval_ms / 1000.0, remaining))


def _make_locator(spec: dict[str, Any]) -> LocatorSpec | None:
    loc = spec.get("locator")
    if isinstance(loc, LocatorSpec):
        return loc
    if isinstance(loc, dict):
        return LocatorSpec(**loc)
    return None


def _build_detail(
    spec: dict[str, Any],
    *,
    status: str,
    actual: Any,
    message: str,
    validation_layer: str,
    duration_ms: float = 0.0,
    timeout_ms: int | None = None,
    timed_out: bool = False,
    failure_reason: str | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
) -> AssertionEvaluationDetail:
    return AssertionEvaluationDetail(
        assertion_id=spec.get("id"),
        assertion_type=str(spec.get("assertion_type", "")),
        status=status,  # type: ignore[arg-type]
        critical=bool(spec.get("critical", True)),
        expected_value=spec.get("expected_value"),
        actual_value=actual,
        duration_ms=duration_ms,
        timeout_ms=timeout_ms,
        timed_out=timed_out,
        failure_reason=failure_reason,
        message=message,
        requirement_id=spec.get("requirement_id"),
        evidence_source=spec.get("evidence_source"),
        validation_layer=validation_layer,
        evidence_refs=evidence_refs or [],
        metadata=metadata or {},
    )


class TextAssertionHandler(AssertionHandler):
    """Handles exact, partial, absence, and bounded-regex visible text assertions."""

    validation_layer = "ui"
    supported_types = ("visible_text", "text_exact", "text_contains", "text_absent", "text_regex")

    async def evaluate(self, spec: dict[str, Any], ctx: AssertionContext) -> AssertionEvaluationDetail:
        t0 = time.perf_counter()
        a_type = str(spec["assertion_type"])
        timeout_ms = _effective_timeout_ms(spec, ctx.settings)
        loc = _make_locator(spec)
        if loc is None:
            if a_type in {"visible_text", "text_contains", "text_absent", "text_regex"}:
                loc = LocatorSpec(strategy="css", value="body")
            else:
                return _build_detail(
                    spec,
                    status="inconclusive",
                    actual=None,
                    message=f"Assertion '{a_type}' requires a locator.",
                    validation_layer="ui",
                    failure_reason="MISSING_LOCATOR",
                )

        expected = str(spec.get("expected_value") or "")
        default_mode = (
            "exact"
            if a_type == "text_exact"
            else ("regex" if a_type == "text_regex" else str(spec.get("match_mode", "contains")))
        )
        # Preserve exact case sensitivity by default for exact matches; allow override
        default_case = True if default_mode == "exact" else False
        case_sensitive = bool(spec.get("case_sensitive", default_case))
        normalize_ws = bool(spec.get("normalize_whitespace", a_type != "text_exact" or bool(spec.get("normalize_whitespace", False))))

        if default_mode == "regex":
            try:
                _compile_safe_regex(expected)
            except ValueError as exc:
                return _build_detail(
                    spec,
                    status="error",
                    actual=None,
                    message=str(exc),
                    validation_layer="ui",
                    failure_reason="INVALID_REGEX",
                )

        async def _probe() -> tuple[bool, Any, str | None, str | None]:
            res = await ctx.browser_adapter.execute_action(
                session_id=ctx.session_id,
                owner_id=ctx.owner_id,
                action="read_text",
                locator=loc,
                timeout_ms=min(timeout_ms, ctx.settings.BROWSER_ACTION_TIMEOUT_MS),
            )
            if res.get("status") != "success":
                return False, None, res.get("error_code"), res.get("error_message")
            actual_txt = str((res.get("data") or {}).get("text", ""))
            matched, _ = _match_text(
                actual_txt,
                expected,
                match_mode="contains" if a_type == "text_absent" else default_mode,
                case_sensitive=case_sensitive,
                normalize_whitespace=normalize_ws,
            )
            ok = (not matched) if a_type == "text_absent" else matched
            msg = (
                "Expected text satisfied."
                if ok
                else f"Observed text '{actual_txt}' did not satisfy '{expected}' ({a_type})."
            )
            return ok, actual_txt, None, msg

        ok, actual, err_code, msg, timed_out = await _poll_condition(_probe, timeout_ms=timeout_ms)
        dur = round((time.perf_counter() - t0) * 1000, 2)
        if err_code in _NON_RETRYABLE_ERROR_CODES:
            return _build_detail(
                spec,
                status="error",
                actual=actual,
                message=msg or err_code or "Text inspection error",
                validation_layer="ui",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                failure_reason=err_code,
            )
        if err_code and not ok and actual is None:
            return _build_detail(
                spec,
                status="error",
                actual=None,
                message=msg or "Failed to read element text",
                validation_layer="ui",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                timed_out=timed_out,
                failure_reason=err_code,
            )

        return _build_detail(
            spec,
            status="passed" if ok else "failed",
            actual=actual,
            message=msg or ("Passed" if ok else "Text assertion failed"),
            validation_layer="ui",
            duration_ms=dur,
            timeout_ms=timeout_ms,
            timed_out=timed_out,
            failure_reason=None if ok else "TEXT_MISMATCH",
        )


class ElementAssertionHandler(AssertionHandler):
    """Handles visibility, absence, hidden, enabled/disabled, checked, count, attr, and select state."""

    validation_layer = "ui"
    supported_types = (
        "element_visible",
        "element_hidden",
        "element_absent",
        "element_enabled",
        "element_disabled",
        "element_checked",
        "element_unchecked",
        "element_count",
        "attribute_equals",
        "expected_attribute",
        "selected_option",
    )

    async def evaluate(self, spec: dict[str, Any], ctx: AssertionContext) -> AssertionEvaluationDetail:
        t0 = time.perf_counter()
        a_type = str(spec["assertion_type"])
        timeout_ms = _effective_timeout_ms(spec, ctx.settings)
        loc = _make_locator(spec)
        if loc is None:
            if a_type in {"visible_text", "text_contains", "text_absent", "text_regex"}:
                loc = LocatorSpec(strategy="css", value="body")
            else:
                return _build_detail(
                    spec,
                    status="inconclusive",
                    actual=None,
                    message=f"Assertion '{a_type}' requires a locator.",
                    validation_layer="ui",
                    failure_reason="MISSING_LOCATOR",
                )

        # Count / Absence assertions do not fail on 0 or >1 count inside LocatorResolver.resolve
        if a_type in {"element_absent", "element_count"}:
            expected_count = 0 if a_type == "element_absent" else int(spec.get("expected_count", spec.get("expected_value") or 1))

            async def _probe_count() -> tuple[bool, Any, str | None, str | None]:
                try:
                    res = await ctx.browser_adapter.count_elements(
                        ctx.session_id, owner_id=ctx.owner_id, locator=loc
                    )
                except Exception as exc:
                    return False, None, "VALIDATION_ERROR", str(exc)
                if res.get("error_code"):
                    return False, None, res.get("error_code"), res.get("error_message")
                cnt = int(res.get("count", 0))
                ok = cnt == expected_count
                msg = (
                    f"Element count matched {expected_count}."
                    if ok
                    else f"Expected element count {expected_count}, observed {cnt}."
                )
                return ok, cnt, None, msg

            ok, actual, err_code, msg, timed_out = await _poll_condition(_probe_count, timeout_ms=timeout_ms)
            dur = round((time.perf_counter() - t0) * 1000, 2)
            if err_code:
                return _build_detail(
                    spec,
                    status="error",
                    actual=actual,
                    message=msg or err_code,
                    validation_layer="ui",
                    duration_ms=dur,
                    timeout_ms=timeout_ms,
                    failure_reason=err_code,
                )
            return _build_detail(
                spec,
                status="passed" if ok else "failed",
                actual=actual,
                message=msg or "",
                validation_layer="ui",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                timed_out=timed_out,
                failure_reason=None if ok else "ELEMENT_COUNT_MISMATCH",
            )

        attr_name = spec.get("attribute_name") or spec.get("attribute")

        async def _probe_state() -> tuple[bool, Any, str | None, str | None]:
            try:
                state = await ctx.browser_adapter.inspect_element_state(
                    ctx.session_id,
                    owner_id=ctx.owner_id,
                    locator=loc,
                    attribute_name=attr_name,
                    timeout_ms=min(timeout_ms, ctx.settings.BROWSER_ACTION_TIMEOUT_MS),
                )
            except Exception as exc:
                return False, None, "BROWSER_ACTION_FAILED", str(exc)

            if state.get("error_code"):
                code = str(state["error_code"])
                # For element_hidden, ELEMENT_NOT_FOUND can mean element is absent/hidden from DOM
                if a_type == "element_hidden" and code == "ELEMENT_NOT_FOUND":
                    return True, False, None, "Element is not rendered in DOM (hidden)."
                return False, None, code, state.get("error_message")

            if a_type == "element_visible":
                vis = bool(state.get("visible", False))
                return vis, vis, None, "Element is visible." if vis else "Element is not visible."
            if a_type == "element_hidden":
                vis = bool(state.get("visible", False))
                return (not vis), (not vis), None, "Element is hidden." if not vis else "Element is visible."
            if a_type == "element_enabled":
                en = bool(state.get("enabled", False))
                return en, en, None, "Element is enabled." if en else "Element is disabled."
            if a_type == "element_disabled":
                en = bool(state.get("enabled", True))
                return (not en), (not en), None, "Element is disabled." if not en else "Element is enabled."
            if a_type == "element_checked":
                chk = bool(state.get("checked", False))
                return chk, chk, None, "Element is checked." if chk else "Element is unchecked."
            if a_type == "element_unchecked":
                chk = bool(state.get("checked", True))
                return (not chk), (not chk), None, "Element is unchecked." if not chk else "Element is checked."
            if a_type in {"attribute_equals", "expected_attribute"}:
                actual_attr = state.get("attribute_value")
                exp = spec.get("expected_value")
                ok = str(actual_attr) == str(exp) if actual_attr is not None else exp is None
                return ok, actual_attr, None, f"Attribute '{attr_name}' is '{actual_attr}'."
            if a_type == "selected_option":
                opts = state.get("selected_options") or []
                values_and_labels = []
                for o in opts:
                    values_and_labels.extend([str(o.get("value", "")), str(o.get("label", ""))])
                exp_str = str(spec.get("expected_value") or "")
                ok = exp_str in values_and_labels
                return ok, opts, None, f"Selected options: {opts}."
            return False, None, "UNSUPPORTED_ASSERTION", f"Unsupported element assertion '{a_type}'."

        ok, actual, err_code, msg, timed_out = await _poll_condition(_probe_state, timeout_ms=timeout_ms)
        dur = round((time.perf_counter() - t0) * 1000, 2)
        if err_code in _NON_RETRYABLE_ERROR_CODES or (err_code and err_code != "ELEMENT_NOT_FOUND"):
            return _build_detail(
                spec,
                status="error",
                actual=actual,
                message=msg or err_code or "Element inspection failed",
                validation_layer="ui",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                failure_reason=err_code,
            )
        if err_code == "ELEMENT_NOT_FOUND":
            # Missing target element is an assertion mismatch for visibility/state checks unless ambiguous
            return _build_detail(
                spec,
                status="failed",
                actual=False if a_type == "element_visible" else None,
                message=msg or "Target element not found.",
                validation_layer="ui",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                timed_out=timed_out,
                failure_reason="ELEMENT_NOT_FOUND",
            )

        return _build_detail(
            spec,
            status="passed" if ok else "failed",
            actual=actual,
            message=msg or "",
            validation_layer="ui",
            duration_ms=dur,
            timeout_ms=timeout_ms,
            timed_out=timed_out,
            failure_reason=None if ok else "ELEMENT_STATE_MISMATCH",
        )


class NavigationAssertionHandler(AssertionHandler):
    """Handles URL, origin, path, bounded URL regex, page title, and navigation completion checks."""

    validation_layer = "navigation"
    supported_types = (
        "expected_url",
        "expected_origin",
        "expected_path",
        "url_pattern",
        "expected_title",
        "navigation_completed",
    )

    async def evaluate(self, spec: dict[str, Any], ctx: AssertionContext) -> AssertionEvaluationDetail:
        t0 = time.perf_counter()
        a_type = str(spec["assertion_type"])
        timeout_ms = _effective_timeout_ms(spec, ctx.settings)
        expected = str(spec.get("expected_value") or "")
        match_mode = str(spec.get("match_mode", "contains"))
        ignore_query = bool(spec.get("ignore_query", False))
        ignore_fragment = bool(spec.get("ignore_fragment", True))

        if a_type == "url_pattern":
            try:
                _compile_safe_regex(expected)
            except ValueError as exc:
                return _build_detail(
                    spec,
                    status="error",
                    actual=None,
                    message=str(exc),
                    validation_layer="navigation",
                    failure_reason="INVALID_REGEX",
                )

        async def _probe() -> tuple[bool, Any, str | None, str | None]:
            if a_type == "expected_title":
                res = await ctx.browser_adapter.execute_action(
                    session_id=ctx.session_id, owner_id=ctx.owner_id, action="get_title"
                )
                if res.get("status") != "success":
                    return False, None, res.get("error_code"), res.get("error_message")
                actual_title = str((res.get("data") or {}).get("title", ""))
                matched, _ = _match_text(
                    actual_title,
                    expected,
                    match_mode=match_mode,
                    case_sensitive=bool(spec.get("case_sensitive", match_mode == "exact")),
                    normalize_whitespace=bool(spec.get("normalize_whitespace", True)),
                )
                return (
                    matched,
                    actual_title,
                    None,
                    "Page title matched." if matched else f"Title '{actual_title}' did not match '{expected}'.",
                )

            res = await ctx.browser_adapter.execute_action(
                session_id=ctx.session_id, owner_id=ctx.owner_id, action="get_url"
            )
            if res.get("status") != "success":
                return False, None, res.get("error_code"), res.get("error_message")
            raw_url = str((res.get("data") or {}).get("url", ""))

            if raw_url and raw_url != "about:blank":
                try:
                    validate_target_url_policy(raw_url, ctx.settings)
                except TargetNotAuthorisedError as exc:
                    return False, raw_url, "TARGET_NOT_AUTHORISED", f"Unauthorised navigation blocked: {exc.message}"

            parsed = urlparse(raw_url)
            if a_type == "navigation_completed":
                ok = bool(raw_url and raw_url != "about:blank")
                if ok and expected:
                    ok = expected in raw_url
                return ok, raw_url, None, f"Navigation completed at '{raw_url}'."

            if a_type == "expected_origin":
                origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
                ok = origin == expected.rstrip("/").lower()
                return ok, origin, None, f"Origin '{origin}' {'matched' if ok else 'did not match'} '{expected}'."

            if a_type == "expected_path":
                path_val = parsed.path or "/"
                ok = (path_val == expected) if match_mode == "exact" else (expected in path_val)
                return ok, path_val, None, f"Path '{path_val}' {'matched' if ok else 'did not match'} '{expected}'."

            compare_url = raw_url
            if ignore_fragment:
                compare_url = compare_url.split("#", 1)[0]
            if ignore_query:
                compare_url = compare_url.split("?", 1)[0]

            if a_type == "url_pattern":
                matched, _ = _match_text(
                    compare_url,
                    expected,
                    match_mode="regex",
                    case_sensitive=True,
                    normalize_whitespace=False,
                )
                return matched, compare_url, None, f"URL '{compare_url}' regex {'matched' if matched else 'mismatch'}."

            matched, _ = _match_text(
                compare_url,
                expected,
                match_mode=match_mode,
                case_sensitive=bool(spec.get("case_sensitive", False)),
                normalize_whitespace=False,
            )
            return matched, compare_url, None, (
                "URL matched expected value."
                if matched
                else f"URL '{compare_url}' did not match '{expected}'."
            )

        ok, actual, err_code, msg, timed_out = await _poll_condition(_probe, timeout_ms=timeout_ms)
        dur = round((time.perf_counter() - t0) * 1000, 2)
        if err_code == "TARGET_NOT_AUTHORISED":
            return _build_detail(
                spec,
                status="failed",
                actual=actual,
                message=msg or "Unauthorised navigation rejected.",
                validation_layer="navigation",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                failure_reason="TARGET_NOT_AUTHORISED",
            )
        if err_code:
            return _build_detail(
                spec,
                status="error",
                actual=actual,
                message=msg or err_code,
                validation_layer="navigation",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                failure_reason=err_code,
            )

        return _build_detail(
            spec,
            status="passed" if ok else "failed",
            actual=actual,
            message=msg or "",
            validation_layer="navigation",
            duration_ms=dur,
            timeout_ms=timeout_ms,
            timed_out=timed_out,
            failure_reason=None if ok else "NAVIGATION_MISMATCH",
        )


class FormAssertionHandler(AssertionHandler):
    """Handles input values, native HTML5 ValidityState checks, custom/server errors, checkboxes, selects, and submit state."""

    validation_layer = "form"
    supported_types = (
        "expected_field_value",
        "input_empty",
        "field_valid",
        "field_invalid",
        "required_field_invalid",
        "email_format_valid",
        "min_max_value_valid",
        "min_max_length_valid",
        "checkbox_state",
        "dropdown_selection",
        "validation_message",
        "submit_button_state",
    )

    async def evaluate(self, spec: dict[str, Any], ctx: AssertionContext) -> AssertionEvaluationDetail:
        t0 = time.perf_counter()
        a_type = str(spec["assertion_type"])
        timeout_ms = _effective_timeout_ms(spec, ctx.settings)
        loc = _make_locator(spec)
        if loc is None:
            return _build_detail(
                spec,
                status="inconclusive",
                actual=None,
                message=f"Form assertion '{a_type}' requires a locator.",
                validation_layer="form",
                failure_reason="MISSING_LOCATOR",
            )

        async def _probe() -> tuple[bool, Any, str | None, str | None]:
            if a_type in {"checkbox_state", "dropdown_selection", "submit_button_state", "expected_field_value", "input_empty"}:
                state = await ctx.browser_adapter.inspect_element_state(
                    ctx.session_id,
                    owner_id=ctx.owner_id,
                    locator=loc,
                    timeout_ms=min(timeout_ms, ctx.settings.BROWSER_ACTION_TIMEOUT_MS),
                )
                if state.get("error_code"):
                    return False, None, str(state["error_code"]), state.get("error_message")

                if a_type == "checkbox_state":
                    expected_checked = bool(spec.get("expected_value", True))
                    actual_checked = bool(state.get("checked", False))
                    ok = actual_checked == expected_checked
                    return ok, actual_checked, None, f"Checkbox checked={actual_checked} (expected {expected_checked})."

                if a_type == "dropdown_selection":
                    opts = state.get("selected_options") or []
                    exp = str(spec.get("expected_value") or "")
                    vals = [str(o.get("value", "")) for o in opts] + [str(o.get("label", "")) for o in opts]
                    ok = exp in vals
                    return ok, opts, None, f"Dropdown selection={opts} (expected '{exp}')."

                if a_type == "submit_button_state":
                    exp = str(spec.get("expected_value") or "enabled").lower()
                    actual_enabled = bool(state.get("enabled", False))
                    expected_enabled = exp in {"enabled", "true", "active"}
                    ok = actual_enabled == expected_enabled
                    return ok, "enabled" if actual_enabled else "disabled", None, (
                        f"Submit button is {'enabled' if actual_enabled else 'disabled'}."
                    )

                if a_type == "input_empty":
                    val = str(state.get("value") or "")
                    if val == "[REDACTED]":
                        return False, "[REDACTED]", "SENSITIVE_VALUE_REDACTED", "Cannot inspect secret/password input value."
                    ok = val == ""
                    return ok, val, None, "Input field is empty." if ok else f"Input field has value '{val}'."

                # expected_field_value
                val = state.get("value")
                if val == "[REDACTED]":
                    return False, "[REDACTED]", "SENSITIVE_VALUE_REDACTED", "Cannot disclose or assert redacted password field values directly."
                exp = str(spec.get("expected_value") or "")
                ok = str(val or "") == exp
                return ok, val, None, f"Field value '{val}' {'matched' if ok else 'did not match'} '{exp}'."

            # Native validity / custom validation inspection
            info = await ctx.browser_adapter.inspect_form_validity(
                ctx.session_id,
                owner_id=ctx.owner_id,
                locator=loc,
                timeout_ms=min(timeout_ms, ctx.settings.BROWSER_ACTION_TIMEOUT_MS),
            )
            if info.get("error_code"):
                return False, None, str(info["error_code"]), info.get("error_message")

            validity = info.get("validity") or {}
            native_valid = info.get("native_valid")
            native_msg = str(info.get("native_validation_message") or "")
            custom_msgs = list(info.get("custom_error_messages") or [])
            aria_invalid = str(info.get("aria_invalid") or "").lower() == "true"

            if a_type == "field_valid":
                ok = (native_valid is True) and (not aria_invalid) and (len(custom_msgs) == 0)
                return ok, {"native_valid": native_valid, "custom_errors": custom_msgs}, None, (
                    "Field satisfies native and visible custom validation (client-side only; does not prove server validation)."
                    if ok
                    else f"Field invalid (native_valid={native_valid}, custom_errors={custom_msgs})."
                )

            if a_type == "field_invalid":
                ok = (native_valid is False) or aria_invalid or (len(custom_msgs) > 0)
                return ok, {
                    "native_valid": native_valid,
                    "native_message": native_msg,
                    "custom_errors": custom_msgs,
                }, None, (
                    "Field reported invalid state."
                    if ok
                    else "Field appears valid despite invalid expectation."
                )

            if a_type == "required_field_invalid":
                ok = bool(validity.get("valueMissing")) or aria_invalid or any(
                    "required" in m.lower() for m in custom_msgs
                )
                return ok, {"valueMissing": validity.get("valueMissing"), "custom_errors": custom_msgs}, None, (
                    "Required-field validation triggered."
                    if ok
                    else "Required-field invalid state was not observed."
                )

            if a_type == "email_format_valid":
                val = str(info.get("value") or "")
                type_mismatch = bool(validity.get("typeMismatch"))
                looks_email = bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", val))
                expected_valid = bool(spec.get("expected_value", True))
                actual_valid = (native_valid is True) and (not type_mismatch) and looks_email
                ok = actual_valid == expected_valid
                return ok, {"actual_valid": actual_valid, "typeMismatch": type_mismatch}, None, (
                    f"Email validity={actual_valid} (expected {expected_valid})."
                )

            if a_type == "min_max_value_valid":
                under = bool(validity.get("rangeUnderflow"))
                over = bool(validity.get("rangeOverflow"))
                expected_valid = bool(spec.get("expected_value", True))
                actual_valid = (native_valid is True) and (not under) and (not over)
                ok = actual_valid == expected_valid
                return ok, {"actual_valid": actual_valid, "rangeUnderflow": under, "rangeOverflow": over}, None, (
                    f"Range value validity={actual_valid} (expected {expected_valid})."
                )

            if a_type == "min_max_length_valid":
                short = bool(validity.get("tooShort"))
                long_ = bool(validity.get("tooLong"))
                expected_valid = bool(spec.get("expected_value", True))
                actual_valid = (native_valid is True) and (not short) and (not long_)
                ok = actual_valid == expected_valid
                return ok, {"actual_valid": actual_valid, "tooShort": short, "tooLong": long_}, None, (
                    f"Length constraint validity={actual_valid} (expected {expected_valid})."
                )

            # validation_message
            expected_msg = str(spec.get("expected_value") or "")
            combined_msgs = ([native_msg] if native_msg else []) + custom_msgs
            matched = any(expected_msg.lower() in m.lower() for m in combined_msgs) if expected_msg else bool(combined_msgs)
            return matched, {"native_message": native_msg, "custom_errors": custom_msgs}, None, (
                f"Validation message matched in {combined_msgs}."
                if matched
                else f"Expected validation message '{expected_msg}' not found in {combined_msgs}."
            )

        ok, actual, err_code, msg, timed_out = await _poll_condition(_probe, timeout_ms=timeout_ms)
        dur = round((time.perf_counter() - t0) * 1000, 2)
        if err_code == "SENSITIVE_VALUE_REDACTED":
            return _build_detail(
                spec,
                status="inconclusive",
                actual=actual,
                message=msg or "Sensitive value redacted.",
                validation_layer="form",
                duration_ms=dur,
                failure_reason=err_code,
            )
        if err_code in _NON_RETRYABLE_ERROR_CODES or (err_code and err_code != "ELEMENT_NOT_FOUND"):
            return _build_detail(
                spec,
                status="error",
                actual=actual,
                message=msg or err_code or "Form inspection error",
                validation_layer="form",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                failure_reason=err_code,
            )
        if err_code == "ELEMENT_NOT_FOUND":
            return _build_detail(
                spec,
                status="failed",
                actual=None,
                message=msg or "Form control not found.",
                validation_layer="form",
                duration_ms=dur,
                timeout_ms=timeout_ms,
                timed_out=timed_out,
                failure_reason="ELEMENT_NOT_FOUND",
            )

        layer_note = "native_html"
        if isinstance(actual, dict) and actual.get("custom_errors"):
            layer_note = "custom_or_server"
        return _build_detail(
            spec,
            status="passed" if ok else "failed",
            actual=actual,
            message=msg or "",
            validation_layer="form",
            duration_ms=dur,
            timeout_ms=timeout_ms,
            timed_out=timed_out,
            failure_reason=None if ok else "FORM_ASSERTION_FAILED",
            metadata={"validation_layer_detected": layer_note, "note": "Client-side DOM/HTML constraints do not verify backend persistence or server-side validation unless paired with network assertions."},
        )


class TableRecordAssertionHandler(AssertionHandler):
    """Handles table headings, row counts, column values, record presence/absence, pagination scope, and post-reload UI checks."""

    validation_layer = "table"
    supported_types = (
        "table_row_count",
        "table_column_value",
        "table_heading",
        "record_visible",
        "record_absent",
        "search_results",
        "filter_results",
        "record_visible_after_reload",
    )

    async def evaluate(self, spec: dict[str, Any], ctx: AssertionContext) -> AssertionEvaluationDetail:
        t0 = time.perf_counter()
        a_type = str(spec["assertion_type"])
        timeout_ms = _effective_timeout_ms(spec, ctx.settings)
        table_loc = _make_locator(spec)
        if table_loc is None and isinstance(spec.get("table_locator"), dict):
            table_loc = LocatorSpec(**spec["table_locator"])

        # For record_visible_after_reload, execute a single safe reload BEFORE polling the table
        if a_type == "record_visible_after_reload":
            reload_res = await ctx.browser_adapter.execute_action(
                session_id=ctx.session_id,
                owner_id=ctx.owner_id,
                action="reload",
                timeout_ms=timeout_ms,
            )
            if reload_res.get("status") != "success":
                return _build_detail(
                    spec,
                    status="error",
                    actual=None,
                    message=str(reload_res.get("error_message") or "Reload failed before persistence check."),
                    validation_layer="persistence_ui",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                    failure_reason=str(reload_res.get("error_code") or "RELOAD_FAILED"),
                )

        async def _probe() -> tuple[bool, Any, str | None, str | None]:
            tbl = await ctx.browser_adapter.inspect_table(
                ctx.session_id,
                owner_id=ctx.owner_id,
                locator=table_loc,
            )
            if tbl.get("error_code"):
                return False, None, str(tbl["error_code"]), tbl.get("error_message")

            if tbl.get("loading_detected"):
                return False, {"loading": True}, None, "Table is still loading."

            headings: list[str] = list(tbl.get("headings") or [])
            rows: list[dict[str, Any]] = list(tbl.get("rows") or [])
            row_count = int(tbl.get("row_count", len(rows)))
            has_pagination = bool(tbl.get("has_pagination"))
            is_virtualized = bool(tbl.get("is_virtualized"))
            page_scoped = bool(spec.get("page_scoped", True))

            if a_type == "table_heading":
                exp = str(spec.get("expected_value") or "")
                ok = any(exp.lower() in h.lower() for h in headings)
                return ok, headings, None, f"Table headings: {headings}."

            if a_type == "table_row_count":
                exp_cnt = int(spec.get("expected_value") if spec.get("expected_value") is not None else 0)
                if has_pagination and not page_scoped:
                    return False, row_count, "PAGINATION_SCOPE_LIMITATION", (
                        f"Table is paginated (page shows {row_count} rows); cannot verify global row count without iterating all pages."
                    )
                ok = row_count == exp_cnt
                return ok, row_count, None, f"Visible row count is {row_count} (expected {exp_cnt})."

            if a_type == "table_column_value":
                col_name = str(spec.get("column_name") or "")
                exp_val = str(spec.get("expected_value") or "")
                row_needle = str(spec.get("row_text") or "")
                col_idx: int | None = None
                if col_name:
                    for idx, h in enumerate(headings):
                        if col_name.lower() == h.lower() or col_name.lower() in h.lower():
                            col_idx = idx
                            break
                matching_cells: list[str] = []
                for r in rows:
                    if row_needle and row_needle.lower() not in str(r.get("text", "")).lower():
                        continue
                    cells = list(r.get("cells") or [])
                    if col_idx is not None and col_idx < len(cells):
                        matching_cells.append(cells[col_idx])
                    elif col_idx is None:
                        matching_cells.extend(cells)
                ok = any(exp_val.lower() in c.lower() for c in matching_cells)
                return ok, matching_cells, None, (
                    f"Matched column value '{exp_val}' in {matching_cells}."
                    if ok
                    else f"Column '{col_name}' values {matching_cells} did not contain '{exp_val}'."
                )

            if a_type in {"search_results", "filter_results"}:
                exp = str(spec.get("expected_value") or "")
                if not rows:
                    return False, [], None, f"Zero rows returned for {a_type} ('{exp}')."
                all_match = all(exp.lower() in str(r.get("text", "")).lower() for r in rows)
                if has_pagination and not page_scoped:
                    return False, [r.get("text") for r in rows], "PAGINATION_SCOPE_LIMITATION", (
                        "Results span multiple pages; unpaginated verification requires per-page scope."
                    )
                return all_match, [r.get("text") for r in rows], None, (
                    f"All {len(rows)} visible rows match '{exp}'."
                    if all_match
                    else f"One or more visible rows did not match filter/search '{exp}'."
                )

            if a_type == "record_absent":
                exp = str(spec.get("expected_value") or "")
                found = [r.get("text", "") for r in rows if exp.lower() in str(r.get("text", "")).lower()]
                if not found and (has_pagination or is_virtualized) and not page_scoped:
                    return False, {"visible_page_rows": row_count, "has_pagination": has_pagination, "is_virtualized": is_virtualized}, "PAGINATION_SCOPE_LIMITATION", (
                        f"Record '{exp}' absent on current visible page only; table has pagination/virtualisation so global absence cannot be claimed."
                    )
                ok = len(found) == 0
                note = " (current page only)" if (ok and (has_pagination or is_virtualized)) else ""
                return ok, {"matches": found, "current_page_only": has_pagination or is_virtualized}, None, (
                    f"Record '{exp}' absent from inspected table view{note}."
                    if ok
                    else f"Record '{exp}' was unexpectedly present: {found}."
                )

            # record_visible or record_visible_after_reload
            exp = str(spec.get("expected_value") or "")
            found = [r.get("text", "") for r in rows if exp.lower() in str(r.get("text", "")).lower()]
            ok = len(found) > 0
            scope_note = (
                " UI reload confirmed record remains visible (does not prove direct DB state)."
                if a_type == "record_visible_after_reload"
                else ""
            )
            return ok, {"matches": found, "row_count": row_count}, None, (
                f"Record '{exp}' is visible.{scope_note}"
                if ok
                else f"Record '{exp}' was not found among {row_count} visible rows.{scope_note}"
            )

        ok, actual, err_code, msg, timed_out = await _poll_condition(_probe, timeout_ms=timeout_ms)
        dur = round((time.perf_counter() - t0) * 1000, 2)
        layer = "persistence_ui" if a_type == "record_visible_after_reload" else "table"

        if err_code == "PAGINATION_SCOPE_LIMITATION":
            return _build_detail(
                spec,
                status="inconclusive",
                actual=actual,
                message=msg or "Pagination scope prevents global verification.",
                validation_layer=layer,
                duration_ms=dur,
                timeout_ms=timeout_ms,
                failure_reason=err_code,
            )
        if err_code in _NON_RETRYABLE_ERROR_CODES or (err_code and err_code != "ELEMENT_NOT_FOUND"):
            return _build_detail(
                spec,
                status="error",
                actual=actual,
                message=msg or err_code or "Table inspection error",
                validation_layer=layer,
                duration_ms=dur,
                timeout_ms=timeout_ms,
                failure_reason=err_code,
            )
        if err_code == "ELEMENT_NOT_FOUND":
            return _build_detail(
                spec,
                status="failed",
                actual=None,
                message=msg or "Table element not found.",
                validation_layer=layer,
                duration_ms=dur,
                timeout_ms=timeout_ms,
                timed_out=timed_out,
                failure_reason="ELEMENT_NOT_FOUND",
            )

        return _build_detail(
            spec,
            status="passed" if ok else "failed",
            actual=actual,
            message=msg or "",
            validation_layer=layer,
            duration_ms=dur,
            timeout_ms=timeout_ms,
            timed_out=timed_out,
            failure_reason=None if ok else "TABLE_RECORD_MISMATCH",
        )


class NetworkAndConsoleAssertionHandler(AssertionHandler):
    """Handles step-correlated network status, request occurrence/absence, duration, bounded body checks, and JS console errors."""

    validation_layer = "network"
    supported_types = (
        "http_status",
        "http_request_occurred",
        "http_request_absent",
        "http_response_duration",
        "http_response_body",
        "no_console_errors",
        "no_page_errors",
    )

    async def evaluate(self, spec: dict[str, Any], ctx: AssertionContext) -> AssertionEvaluationDetail:
        t0 = time.perf_counter()
        a_type = str(spec["assertion_type"])
        timeout_ms = _effective_timeout_ms(spec, ctx.settings)
        layer = "console" if a_type in {"no_console_errors", "no_page_errors"} else "network"

        if a_type in {"no_console_errors", "no_page_errors"}:
            events = await ctx.browser_adapter.get_console_events(
                ctx.session_id, owner_id=ctx.owner_id, since_seq=ctx.console_since_seq
            )
            relevant = [
                e for e in events
                if (a_type == "no_page_errors" and e.get("event_type") == "pageerror")
                or (a_type == "no_console_errors" and e.get("event_type") in {"pageerror", "console_error"})
            ]
            dur = round((time.perf_counter() - t0) * 1000, 2)
            ok = len(relevant) == 0
            return _build_detail(
                spec,
                status="passed" if ok else "failed",
                actual=len(relevant),
                message=(
                    "No console or JS page errors observed during test case."
                    if ok
                    else f"Observed {len(relevant)} JS/console error event(s)."
                ),
                validation_layer=layer,
                duration_ms=dur,
                failure_reason=None if ok else "CONSOLE_ERROR_DETECTED",
                evidence_refs=[{"kind": "console", **e} for e in relevant[:5]],
            )

        # Network assertions require endpoint or step window correlation — never match solely on status code!
        endpoint = spec.get("expected_endpoint") or (
            str(spec["expected_value"]) if a_type in {"http_request_occurred", "http_request_absent"} else None
        )
        expected_method = str(spec["expected_method"]).upper() if spec.get("expected_method") else None
        ignore_patterns: list[str] = list(spec.get("ignore_url_patterns") or [])
        since_seq = ctx.net_since_seq
        after_step = spec.get("after_step_order")
        if after_step is not None and ctx.step_telemetry:
            for st in ctx.step_telemetry:
                if int(st.get("step_order", -1)) == int(after_step):
                    since_seq = int(st.get("network_seq_start", since_seq))
                    break

        if a_type == "http_response_body" and not bool(spec.get("allow_response_body_check", False)):
            return _build_detail(
                spec,
                status="unsupported",
                actual=None,
                message="Response body validation requires explicit allow_response_body_check authorisation.",
                validation_layer="network",
                failure_reason="RESPONSE_BODY_NOT_AUTHORISED",
            )

        if not endpoint:
            return _build_detail(
                spec,
                status="inconclusive",
                actual=None,
                message=f"Network assertion '{a_type}' requires 'expected_endpoint' to avoid matching unrelated requests.",
                validation_layer="network",
                failure_reason="MISSING_ENDPOINT_FILTER",
            )

        async def _probe_network() -> tuple[bool, Any, str | None, str | None]:
            events = await ctx.browser_adapter.get_network_events(
                ctx.session_id, owner_id=ctx.owner_id, since_seq=since_seq
            )
            matched_events = []
            for ev in events:
                url_str = str(ev.get("url", ""))
                if any(pat in url_str for pat in ignore_patterns):
                    continue
                if endpoint not in url_str:
                    continue
                if expected_method and str(ev.get("method", "")).upper() != expected_method:
                    continue
                matched_events.append(ev)

            if a_type == "http_request_absent":
                ok = len(matched_events) == 0
                return ok, len(matched_events), None, (
                    f"No matching request to '{endpoint}' observed."
                    if ok
                    else f"Unexpected request(s) to '{endpoint}' observed ({len(matched_events)})."
                )

            if not matched_events:
                return False, None, "REQUEST_NOT_OBSERVED", f"No request matching '{expected_method or '*'} {endpoint}' observed yet."

            latest = matched_events[-1]
            if a_type == "http_request_occurred":
                return True, latest, None, f"Matched request '{latest.get('method')} {latest.get('url')}'."

            if a_type == "http_status":
                expected_status = int(
                    spec.get("expected_status")
                    if spec.get("expected_status") is not None
                    else (spec.get("expected_value") or 200)
                )
                actual_status = latest.get("status_code")
                ok = actual_status == expected_status
                return ok, actual_status, None, (
                    f"Observed HTTP {actual_status} on '{endpoint}' (expected {expected_status})."
                )

            if a_type == "http_response_duration":
                max_ms = float(spec.get("max_duration_ms") or spec.get("expected_value") or 1000)
                dur_val = latest.get("duration_ms")
                if dur_val is None:
                    return False, None, "DURATION_UNAVAILABLE", "Response timing unavailable for matched request."
                ok = float(dur_val) <= max_ms
                return ok, dur_val, None, f"Response duration {dur_val}ms (limit {max_ms}ms)."

            # http_response_body (explicitly authorised, redacted)
            seq_id = latest.get("sequence_id")
            preview = await ctx.browser_adapter.get_redacted_response_body(
                ctx.session_id, owner_id=ctx.owner_id, sequence_id=seq_id
            )
            if preview is None:
                return False, None, "BODY_UNAVAILABLE", "Bounded text/JSON response preview not available yet."
            exp_sub = str(spec.get("expected_body_contains") or spec.get("expected_value") or "")
            redacted_preview = redact_sensitive_text(preview[:512])
            ok = exp_sub in redacted_preview
            return ok, redacted_preview, None, (
                "Response body preview matched expected content."
                if ok
                else "Response body preview did not contain expected content."
            )

        # For absence assertions do a short single bounded wait only if timeout explicitly small/requested, else evaluate immediately
        effective_poll = 200 if a_type == "http_request_absent" else min(timeout_ms, 2000)
        ok, actual, err_code, msg, timed_out = await _poll_condition(_probe_network, timeout_ms=effective_poll)
        dur = round((time.perf_counter() - t0) * 1000, 2)

        if err_code in {"REQUEST_NOT_OBSERVED", "DURATION_UNAVAILABLE", "BODY_UNAVAILABLE"}:
            return _build_detail(
                spec,
                status="failed" if a_type in {"http_request_occurred", "http_status"} else "inconclusive",
                actual=actual,
                message=msg or "",
                validation_layer="network",
                duration_ms=dur,
                timeout_ms=effective_poll,
                timed_out=timed_out,
                failure_reason=err_code,
            )

        return _build_detail(
            spec,
            status="passed" if ok else "failed",
            actual=actual,
            message=msg or "",
            validation_layer="network",
            duration_ms=dur,
            timeout_ms=effective_poll,
            timed_out=timed_out,
            failure_reason=None if ok else "NETWORK_ASSERTION_FAILED",
            evidence_refs=[{"kind": "network", "endpoint": endpoint, "actual": actual}],
        )
