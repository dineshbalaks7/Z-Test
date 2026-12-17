"""Deterministic failure classification distinguishing automation issues from application defects."""

from app.schemas.execution import FailureCategory, FailureClassificationSchema

_AUTOMATION_TRANSIENT_CODES: dict[str, tuple[FailureCategory, bool, bool]] = {
    # error_code -> (category, is_application_defect, recoverable)
    "ELEMENT_NOT_FOUND": ("locator_not_found", False, True),
    "AMBIGUOUS_LOCATOR": ("ambiguous_locator", False, False),
    "STALE_ELEMENT_REFERENCE": ("stale_element_reference", False, True),
    "ACTION_TIMEOUT": ("action_timeout", False, True),
    "BROWSER_UNAVAILABLE": ("browser_crash", False, True),
    "TARGET_NOT_AUTHORISED": ("security_policy_violation", False, False),
    "UNSUPPORTED_ACTION": ("unsupported_action", False, False),
    "SESSION_NOT_FOUND": ("browser_crash", False, True),
    "SESSION_ACCESS_DENIED": ("security_policy_violation", False, False),
    "APPROVAL_REJECTED": ("precondition_failure", False, False),
    "APPROVAL_EXPIRED": ("precondition_failure", False, False),
    "PRECONDITION_FAILED": ("precondition_failure", False, False),
    "AUTHENTICATION_REQUIRED": ("authentication_required", False, False),
    "ASSERTION_FAILED": ("assertion_failure", True, False),
    "CANCELLED": ("cancellation", False, False),
}


def classify_action_failure(
    *,
    error_code: str | None,
    error_message: str | None,
    action: str | None = None,
) -> FailureClassificationSchema:
    """Classify an unsuccessful browser action or execution guard without mislabelling automation errors as bugs."""
    code = (error_code or "BROWSER_ACTION_FAILED").upper()
    msg = error_message or "Action failed"

    if code in _AUTOMATION_TRANSIENT_CODES:
        cat, is_defect, recoverable = _AUTOMATION_TRANSIENT_CODES[code]
        return FailureClassificationSchema(
            category=cat,
            is_application_defect=is_defect,
            recoverable=recoverable,
            message=msg,
            details={"error_code": code, "action": action},
        )

    if action == "navigate":
        return FailureClassificationSchema(
            category="navigation_failure",
            is_application_defect=False,
            recoverable=True,
            message=msg,
            details={"error_code": code, "action": action},
        )

    if "timeout" in msg.lower():
        return FailureClassificationSchema(
            category="action_timeout",
            is_application_defect=False,
            recoverable=True,
            message=msg,
            details={"error_code": code, "action": action},
        )

    return FailureClassificationSchema(
        category="unexpected_browser_state",
        is_application_defect=False,
        recoverable=False,
        message=msg,
        details={"error_code": code, "action": action},
    )
