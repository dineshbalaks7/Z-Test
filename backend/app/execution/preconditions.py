"""Test precondition validation gate executed prior to each test case."""

from typing import Any

from app.core.config import Settings
from app.core.exceptions import TargetNotAuthorisedError
from app.core.security import sanitise_url, validate_target_url_policy
from app.execution.schemas import PreconditionCheckResult, TestPreconditionSummary
from app.schemas.browser import SupportedActionName

_SUPPORTED_ACTIONS: frozenset[str] = frozenset(SupportedActionName.__args__)  # type: ignore[attr-defined]


class PreconditionValidator:
    """Validates explicit and structural preconditions before executing test steps."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def validate(
        self,
        *,
        test_case: dict[str, Any],
        plan_valid: bool,
        approved_version_id: str | None,
        base_url: str | None,
        browser_session_id: str | None,
        current_observation: dict[str, Any] | None,
        credential_vault: dict[str, str],
    ) -> TestPreconditionSummary:
        """Validate execution readiness, approvals, capabilities, data, and declared preconditions."""
        checks: list[PreconditionCheckResult] = []

        # 1. Approved immutable version
        if plan_valid and approved_version_id:
            checks.append(
                PreconditionCheckResult(
                    precondition_id="sys_approved_version",
                    precondition_type="approved_plan_version",
                    description="Immutable approved test plan version present.",
                    status="satisfied",
                    message=f"Using approved version '{approved_version_id}'.",
                )
            )
        else:
            checks.append(
                PreconditionCheckResult(
                    precondition_id="sys_approved_version",
                    precondition_type="approved_plan_version",
                    description="Immutable approved test plan version required.",
                    status="blocked",
                    message="Approved immutable test plan version is missing or invalid.",
                )
            )

        # 2. Authorised target application
        if base_url:
            try:
                validate_target_url_policy(base_url, self.settings)
                checks.append(
                    PreconditionCheckResult(
                        precondition_id="sys_authorised_target",
                        precondition_type="authorised_target",
                        description="Target base URL is authorised by security policy.",
                        status="satisfied",
                        message=f"Authorised target '{sanitise_url(base_url)}'.",
                    )
                )
            except TargetNotAuthorisedError as exc:
                checks.append(
                    PreconditionCheckResult(
                        precondition_id="sys_authorised_target",
                        precondition_type="authorised_target",
                        description="Target base URL authorisation.",
                        status="blocked",
                        message=exc.message,
                    )
                )
        else:
            checks.append(
                PreconditionCheckResult(
                    precondition_id="sys_authorised_target",
                    precondition_type="authorised_target",
                    description="Target base URL authorisation.",
                    status="blocked",
                    message="Application base URL is missing.",
                )
            )

        # 3. Available browser session
        if browser_session_id:
            checks.append(
                PreconditionCheckResult(
                    precondition_id="sys_browser_session",
                    precondition_type="browser_session",
                    description="Isolated browser session is available.",
                    status="satisfied",
                    message="Browser session active.",
                )
            )
        else:
            checks.append(
                PreconditionCheckResult(
                    precondition_id="sys_browser_session",
                    precondition_type="browser_session",
                    description="Isolated browser session required.",
                    status="blocked",
                    message="No active browser session available.",
                )
            )

        # 4. Required user approval on test case (if explicitly rejected / pending in snapshot)
        tc_approval = str(test_case.get("approval_status", "approved"))
        if tc_approval in {"rejected", "changes_requested"}:
            checks.append(
                PreconditionCheckResult(
                    precondition_id="sys_case_approval",
                    precondition_type="user_approval",
                    description="Test case must be approved.",
                    status="blocked",
                    message=f"Test case approval status is '{tc_approval}'.",
                )
            )

        # 5. Required execution capabilities across all steps
        unsupported_actions = [
            str(s.get("action", ""))
            for s in (test_case.get("steps") or [])
            if s.get("is_future_capability") or str(s.get("action", "")) not in _SUPPORTED_ACTIONS
        ]
        if unsupported_actions:
            checks.append(
                PreconditionCheckResult(
                    precondition_id="sys_capabilities",
                    precondition_type="execution_capabilities",
                    description="All step actions must be supported by the browser engine.",
                    status="unsupported",
                    message=f"Unsupported step actions: {sorted(set(unsupported_actions))}.",
                )
            )

        # 6. Required test_data_refs present in steps or case metadata
        for idx, step in enumerate(test_case.get("steps") or [], start=1):
            ref = step.get("test_data_ref")
            if ref and str(ref).startswith("secret://") and step.get("input_value") is None:
                key_raw = str(ref)
                key_stripped = key_raw.removeprefix("secret://")
                if key_raw not in credential_vault and key_stripped not in credential_vault:
                    checks.append(
                        PreconditionCheckResult(
                            precondition_id=f"sys_secret_ref_{idx}",
                            precondition_type="test_data",
                            description=f"Secret vault key for step {idx}.",
                            status="blocked",
                            message=f"Required secret reference '{key_raw}' is missing from test credential vault.",
                        )
                    )

        # 7. Explicitly declared Module 4/6 preconditions on the test case
        for i, raw in enumerate(test_case.get("preconditions") or []):
            if isinstance(raw, str):
                checks.append(
                    PreconditionCheckResult(
                        precondition_id=f"pre_{i}",
                        precondition_type="ambiguous_text",
                        description=raw,
                        status="inconclusive",
                        message="Unstructured text precondition cannot be machine-verified automatically.",
                    )
                )
                continue

            pid = str(raw.get("id", f"pre_{i}"))
            ptype = str(raw.get("precondition_type", "unknown"))
            desc = str(raw.get("description", ""))
            ref = raw.get("test_data_ref")
            required = bool(raw.get("required", True))

            if ptype == "unauthenticated":
                checks.append(
                    PreconditionCheckResult(
                        precondition_id=pid,
                        precondition_type=ptype,
                        description=desc,
                        status="satisfied",
                        message="Isolated browser context starts unauthenticated.",
                    )
                )
            elif ptype == "authenticated_test_account":
                if ref:
                    k = str(ref)
                    ks = k.removeprefix("secret://")
                    ok = k in credential_vault or ks in credential_vault
                    checks.append(
                        PreconditionCheckResult(
                            precondition_id=pid,
                            precondition_type=ptype,
                            description=desc,
                            status="satisfied" if ok else ("blocked" if required else "inconclusive"),
                            message=(
                                f"Test account credential reference '{k}' provided."
                                if ok
                                else f"Missing required test account credential '{k}'."
                            ),
                        )
                    )
                elif credential_vault:
                    checks.append(
                        PreconditionCheckResult(
                            precondition_id=pid,
                            precondition_type=ptype,
                            description=desc,
                            status="satisfied",
                            message="Test account credentials supplied in vault.",
                        )
                    )
                else:
                    checks.append(
                        PreconditionCheckResult(
                            precondition_id=pid,
                            precondition_type=ptype,
                            description=desc,
                            status="blocked" if required else "inconclusive",
                            message="Authenticated test account precondition specified without credentials.",
                        )
                    )
            elif ptype == "navigation":
                expected_url = raw.get("expected_url")
                if expected_url and current_observation:
                    cur = str(current_observation.get("url", ""))
                    if str(expected_url) not in cur:
                        checks.append(
                            PreconditionCheckResult(
                                precondition_id=pid,
                                precondition_type=ptype,
                                description=desc,
                                status="blocked" if bool(raw.get("strict", False)) else "satisfied",
                                message=(
                                    f"Expected starting URL '{expected_url}' mismatch (current '{cur}')."
                                    if raw.get("strict")
                                    else f"Navigation precondition noted: '{desc}'."
                                ),
                            )
                        )
                        continue
                checks.append(
                    PreconditionCheckResult(
                        precondition_id=pid,
                        precondition_type=ptype,
                        description=desc,
                        status="satisfied",
                        message="Navigation starting precondition ready.",
                    )
                )
            elif ptype == "test_data":
                k = str(ref or "")
                ks = k.removeprefix("secret://")
                ok = bool(k) and (k in credential_vault or ks in credential_vault)
                checks.append(
                    PreconditionCheckResult(
                        precondition_id=pid,
                        precondition_type=ptype,
                        description=desc,
                        status="satisfied" if ok else ("blocked" if required else "inconclusive"),
                        message=(
                            f"Test data '{k}' available."
                            if ok
                            else f"Required test data reference '{k or desc}' is missing."
                        ),
                    )
                )
            elif ptype == "seed_data":
                # Backend DB seed state cannot be verified autonomously without explicit endpoint
                checks.append(
                    PreconditionCheckResult(
                        precondition_id=pid,
                        precondition_type=ptype,
                        description=desc,
                        status="inconclusive",
                        message="External seed data precondition cannot be independently verified from browser state.",
                    )
                )
            elif ptype == "environment":
                checks.append(
                    PreconditionCheckResult(
                        precondition_id=pid,
                        precondition_type=ptype,
                        description=desc,
                        status="satisfied",
                        message=f"Environment precondition recorded: {desc}.",
                    )
                )
            else:
                checks.append(
                    PreconditionCheckResult(
                        precondition_id=pid,
                        precondition_type=ptype,
                        description=desc,
                        status="unsupported",
                        message=f"Precondition type '{ptype}' is not supported.",
                    )
                )

        if any(c.status == "blocked" for c in checks):
            first = next(c for c in checks if c.status == "blocked")
            return TestPreconditionSummary(
                all_satisfied=False,
                gate_outcome="blocked",
                checks=checks,
                summary_message=first.message,
            )

        if any(c.status in {"inconclusive", "unsupported"} for c in checks):
            first = next(c for c in checks if c.status in {"inconclusive", "unsupported"})
            return TestPreconditionSummary(
                all_satisfied=False,
                gate_outcome="inconclusive",
                checks=checks,
                summary_message=first.message,
            )

        return TestPreconditionSummary(
            all_satisfied=True,
            gate_outcome="proceed",
            checks=checks,
            summary_message="All test preconditions satisfied.",
        )
