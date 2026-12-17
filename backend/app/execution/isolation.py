"""Configurable test isolation manager handling per-test vs explicitly shared sessions."""

import inspect
from typing import Any

from app.core.config import Settings


class TestIsolationManager:
    """
    Manages isolated browser contexts across test cases.

    Limitation note: Browser-context isolation clears cookies, localStorage, sessionStorage,
    and monitors per context, but cannot isolate shared backend server database state if tests
    mutate the same target records on the backend application.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def should_isolate_before_case(
        self,
        *,
        test_index: int,
        test_case: dict[str, Any],
        current_session_id: str | None,
    ) -> bool:
        """Return True if an existing session should be closed and recreated cleanly before this case."""
        if test_index <= 0 or not current_session_id:
            return False
        if bool(test_case.get("requires_shared_session", False)) or bool(
            test_case.get("depends_on_previous_case", False)
        ):
            return False
        if bool(test_case.get("force_fresh_session", False)):
            return True
        return self.settings.EXECUTION_ISOLATION_MODE == "per_test"

    async def prepare_case_session(
        self,
        *,
        browser_adapter: Any,
        owner_id: str,
        test_index: int,
        test_case: dict[str, Any],
        current_session_id: str | None,
        session_options: dict[str, Any] | None = None,
    ) -> tuple[str | None, bool]:
        """
        Return (session_id, recreated). If isolation applies, close old context and create a fresh one.
        """
        opts = dict(session_options or {})
        try:
            sig = inspect.signature(browser_adapter.create_session)
            supports_kwargs = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            call_opts = opts if supports_kwargs else {k: v for k, v in opts.items() if k in sig.parameters}
        except Exception:
            call_opts = {}
        if not self.should_isolate_before_case(
            test_index=test_index,
            test_case=test_case,
            current_session_id=current_session_id,
        ):
            if current_session_id:
                return current_session_id, False
            new_sid = await browser_adapter.create_session(owner_id=owner_id, **call_opts)
            return new_sid, True

        if current_session_id:
            try:
                await browser_adapter.close_session(current_session_id, owner_id=owner_id)
            except Exception:
                pass
        fresh_sid = await browser_adapter.create_session(owner_id=owner_id, **call_opts)
        return fresh_sid, True
