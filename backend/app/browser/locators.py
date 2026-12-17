"""Deterministic semantic locator resolution with ambiguity and staleness detection."""

from dataclasses import dataclass
import re
from typing import Any

from playwright.async_api import ElementHandle, Locator, Page

from app.browser.session import BrowserSession
from app.core.exceptions import (
    AmbiguousLocatorError,
    BrowserError,
    StaleElementReferenceError,
    ValidationError,
)
from app.schemas.browser import AmbiguousCandidate, LocatorSpec

_DISALLOWED_CSS_PATTERNS = (
    re.compile(r"^\s*//"),
    re.compile(r"^\s*xpath\s*=", re.IGNORECASE),
    re.compile(r">>"),
)


@dataclass(slots=True)
class ResolvedTarget:
    """Resolved Playwright Locator or ElementHandle for a single unique DOM element."""

    locator: Locator | None = None
    element_handle: ElementHandle | None = None
    strategy_used: str = ""

    async def is_connected(self) -> bool:
        """Verify whether the resolved element is still attached to the DOM."""
        if self.element_handle is not None:
            try:
                return bool(await self.element_handle.evaluate("el => Boolean(el && el.isConnected)"))
            except Exception:
                return False
        if self.locator is not None:
            try:
                return (await self.locator.count()) == 1
            except Exception:
                return False
        return False


class LocatorResolver:
    """Resolves structured LocatorSpec targets deterministically without guessing on ambiguity."""

    async def resolve(self, session: BrowserSession, spec: LocatorSpec) -> ResolvedTarget:
        """Resolve a LocatorSpec to a single unique DOM target or raise a structured error."""
        if spec.strategy == "ref_id" or (spec.strategy == "auto" and spec.ref_id):
            ref_id = spec.ref_id or spec.value
            if not ref_id:
                raise ValidationError("ref_id is required when using ref_id locator strategy.")
            return await self._resolve_ref_id(session, ref_id)

        locator, strategy_used = await self._build_locator(session.page, spec)
        count = await locator.count()

        if count == 0:
            raise BrowserError(
                "No matching element found for locator.",
                status_code=404,
                error_code="ELEMENT_NOT_FOUND",
                details={"strategy": strategy_used, "spec": spec.model_dump(exclude_none=True)},
            )

        if count > 1:
            candidates = await self._collect_ambiguity_candidates(locator, count)
            raise AmbiguousLocatorError(
                f"Locator matched {count} elements; refusing to guess.",
                details={
                    "strategy": strategy_used,
                    "match_count": count,
                    "candidates": [c.model_dump() for c in candidates],
                },
            )

        return ResolvedTarget(locator=locator, strategy_used=strategy_used)

    async def wait_for(
        self,
        session: BrowserSession,
        spec: LocatorSpec,
        *,
        state: str = "visible",
        timeout_ms: int = 10000,
    ) -> str:
        """Wait for an element matching LocatorSpec to reach state, checking ambiguity."""
        if spec.strategy == "ref_id" or (spec.strategy == "auto" and spec.ref_id):
            resolved = await self.resolve(session, spec)
            assert resolved.element_handle is not None
            await resolved.element_handle.wait_for_element_state(state, timeout=timeout_ms)  # type: ignore[arg-type]
            return "ref_id"

        locator, strategy_used = await self._build_locator(session.page, spec)
        try:
            await locator.wait_for(state=state, timeout=timeout_ms)  # type: ignore[arg-type]
        except Exception as exc:
            count = await locator.count()
            if count > 1:
                candidates = await self._collect_ambiguity_candidates(locator, count)
                raise AmbiguousLocatorError(
                    f"Locator matched {count} elements while waiting; refusing to guess.",
                    details={
                        "strategy": strategy_used,
                        "match_count": count,
                        "candidates": [c.model_dump() for c in candidates],
                    },
                ) from exc
            raise

        count = await locator.count()
        if count > 1:
            candidates = await self._collect_ambiguity_candidates(locator, count)
            raise AmbiguousLocatorError(
                f"Locator matched {count} elements; refusing to guess.",
                details={
                    "strategy": strategy_used,
                    "match_count": count,
                    "candidates": [c.model_dump() for c in candidates],
                },
            )
        return strategy_used

    async def _resolve_ref_id(self, session: BrowserSession, ref_id: str) -> ResolvedTarget:
        obs = session.current_observation
        if obs is None or obs.navigation_generation != session.navigation_generation:
            raise StaleElementReferenceError(
                ref_id,
                details={"reason": "No active observation for current navigation generation."},
            )

        entry = obs.refs.get(ref_id)
        if entry is None:
            raise StaleElementReferenceError(
                ref_id,
                details={"reason": "Reference ID does not exist in the current observation."},
            )

        try:
            connected = bool(
                await entry.element_handle.evaluate("el => Boolean(el && el.isConnected)")
            )
        except Exception:
            connected = False

        if not connected:
            raise StaleElementReferenceError(
                ref_id,
                details={"reason": "Referenced DOM element is no longer attached."},
            )

        return ResolvedTarget(element_handle=entry.element_handle, strategy_used="ref_id")

    async def _build_locator(self, page: Page, spec: LocatorSpec) -> tuple[Locator, str]:
        strategy = spec.strategy

        if strategy == "test_id":
            value = self._require_value(spec, "test_id")
            return page.get_by_test_id(value), "test_id"

        if strategy == "role":
            if not spec.role:
                raise ValidationError("role is required when using role locator strategy.")
            return page.get_by_role(spec.role, name=spec.name, exact=spec.exact), "role"  # type: ignore[arg-type]

        if strategy == "label":
            value = self._require_value(spec, "label")
            return page.get_by_label(value, exact=spec.exact), "label"

        if strategy == "placeholder":
            value = self._require_value(spec, "placeholder")
            return page.get_by_placeholder(value, exact=spec.exact), "placeholder"

        if strategy == "text":
            value = self._require_value(spec, "text")
            return page.get_by_text(value, exact=spec.exact), "text"

        if strategy == "css":
            value = self._require_value(spec, "css")
            self._validate_css_selector(value)
            return page.locator(f"css={value}"), "css"

        # Auto semantic cascade
        if spec.role:
            return page.get_by_role(spec.role, name=spec.name, exact=spec.exact), "role"  # type: ignore[arg-type]

        value = self._require_value(spec, "auto")
        candidates: list[tuple[str, Locator]] = [
            ("test_id", page.get_by_test_id(value)),
            ("label", page.get_by_label(value, exact=spec.exact)),
            ("placeholder", page.get_by_placeholder(value, exact=spec.exact)),
            ("text", page.get_by_text(value, exact=spec.exact)),
        ]
        if self._looks_like_css(value):
            self._validate_css_selector(value)
            candidates.append(("css", page.locator(f"css={value}")))

        for candidate_strategy, candidate_locator in candidates:
            if await candidate_locator.count() > 0:
                return candidate_locator, candidate_strategy

        return page.get_by_text(value, exact=spec.exact), "text"

    @staticmethod
    def _require_value(spec: LocatorSpec, strategy: str) -> str:
        if not spec.value or not spec.value.strip():
            raise ValidationError(f"value is required for '{strategy}' locator strategy.")
        return spec.value.strip()

    @staticmethod
    def _validate_css_selector(selector: str) -> None:
        if len(selector) > 500:
            raise ValidationError("CSS selector exceeds maximum allowed length (500).")
        for pattern in _DISALLOWED_CSS_PATTERNS:
            if pattern.search(selector):
                raise ValidationError(
                    "Restricted CSS selector: XPath or chained Playwright engine syntax is not permitted."
                )

    @staticmethod
    def _looks_like_css(value: str) -> bool:
        return value.startswith(("#", ".", "[")) or bool(
            re.match(r"^[a-zA-Z][a-zA-Z0-9_-]*([.#\[][^\s]+)$", value)
        )

    @staticmethod
    async def _collect_ambiguity_candidates(
        locator: Locator, total_count: int, max_candidates: int = 5
    ) -> list[AmbiguousCandidate]:
        limit = min(total_count, max_candidates)
        candidates: list[AmbiguousCandidate] = []
        for idx in range(limit):
            try:
                info: dict[str, Any] = await locator.nth(idx).evaluate(
                    """el => ({
                        tag: el.tagName ? el.tagName.toLowerCase() : 'unknown',
                        role: el.getAttribute('role'),
                        name: el.getAttribute('aria-label') || el.getAttribute('name'),
                        text: (el.innerText || el.textContent || '').trim().slice(0, 80) || null,
                        test_id: el.getAttribute('data-testid')
                    })"""
                )
                candidates.append(
                    AmbiguousCandidate(
                        index=idx,
                        tag=str(info.get("tag", "unknown")),
                        role=info.get("role"),
                        name=info.get("name"),
                        text=info.get("text"),
                        test_id=info.get("test_id"),
                    )
                )
            except Exception:
                candidates.append(AmbiguousCandidate(index=idx, tag="unknown"))
        return candidates
