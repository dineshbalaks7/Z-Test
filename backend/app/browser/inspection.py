"""Read-only DOM, form validity, and table inspection reusing Module 2 security & locators."""

from typing import Any

from app.browser.locators import LocatorResolver
from app.browser.session import BrowserSession
from app.core.config import Settings
from app.core.exceptions import AmbiguousLocatorError, ZTestException
from app.core.security import redact_sensitive_text
from app.schemas.browser import LocatorSpec


class BrowserInspectionService:
    """
    Fixed-probe read-only DOM/form/table inspector for Module 6 assertions.

    Invariant: never accepts arbitrary caller JavaScript; only runs fixed internal
    read-only DOM queries and always redacts password/hidden/secret input values.
    """

    def __init__(self, settings: Settings, locator_resolver: LocatorResolver) -> None:
        self.settings = settings
        self.locator_resolver = locator_resolver

    async def count_elements(self, session: BrowserSession, locator_spec: LocatorSpec) -> dict[str, Any]:
        """Count elements matching LocatorSpec without masking invalid selectors."""
        async with session.execution_lock:
            session.touch()
            locator, strategy_used = await self.locator_resolver._build_locator(session.page, locator_spec)
            count = await locator.count()
            return {"count": count, "strategy": strategy_used}

    async def inspect_element_state(
        self,
        session: BrowserSession,
        locator_spec: LocatorSpec,
        *,
        attribute_name: str | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Resolve a unique element and read visibility, enabled, checked, value, selection, and attr state."""
        t = timeout_ms or self.settings.BROWSER_ACTION_TIMEOUT_MS
        async with session.execution_lock:
            session.touch()
            resolved = await self.locator_resolver.resolve(session, locator_spec)
            target = resolved.element_handle or resolved.locator
            assert target is not None

            js_probe = """(el, attrName) => {
                const tag = (el.tagName || '').toLowerCase();
                const typeAttr = (el.getAttribute('type') || '').toLowerCase();
                const hint = [el.name || '', el.id || '', el.getAttribute('aria-label') || ''].join(' ').toLowerCase();
                const isSensitive = (tag === 'input' && (typeAttr === 'password' || typeAttr === 'hidden'))
                    || /\\b(password|passwd|pwd|secret|token|api_key|apikey|auth)\\b/.test(hint);

                const rawValue = ('value' in el && el.value !== undefined) ? String(el.value) : null;
                let selectedOptions = [];
                if (tag === 'select' && el.selectedOptions) {
                    selectedOptions = Array.from(el.selectedOptions).map(opt => ({
                        value: String(opt.value || ''),
                        label: String(opt.textContent || '').trim()
                    }));
                }
                const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
                const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
                const computedVisible = Boolean(
                    el.isConnected
                    && style
                    && style.display !== 'none'
                    && style.visibility !== 'hidden'
                    && parseFloat(style.opacity || '1') > 0
                    && rect
                    && (rect.width > 0 || rect.height > 0)
                );
                return {
                    tag,
                    input_type: typeAttr,
                    is_sensitive: isSensitive,
                    visible: computedVisible,
                    enabled: !Boolean(el.disabled),
                    checked: ('checked' in el) ? Boolean(el.checked) : null,
                    text: isSensitive ? '[REDACTED]' : String(el.innerText || el.textContent || ''),
                    value: isSensitive ? '[REDACTED]' : rawValue,
                    selected_options: selectedOptions,
                    attribute_value: attrName ? el.getAttribute(attrName) : null,
                };
            }"""

            info: dict[str, Any] = await target.evaluate(js_probe, attribute_name)
            info["strategy"] = resolved.strategy_used
            if not info.get("is_sensitive"):
                if isinstance(info.get("text"), str):
                    info["text"] = redact_sensitive_text(info["text"])
                if isinstance(info.get("value"), str):
                    info["value"] = redact_sensitive_text(info["value"])
            if info.get("is_sensitive") and (attribute_name or "").lower() == "value":
                info["attribute_value"] = "[REDACTED]"
            elif isinstance(info.get("attribute_value"), str):
                info["attribute_value"] = redact_sensitive_text(info["attribute_value"])
            return info

    async def inspect_form_validity(
        self,
        session: BrowserSession,
        locator_spec: LocatorSpec,
        *,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Inspect native HTML5 ValidityState plus nearby custom/server validation text."""
        _ = timeout_ms
        async with session.execution_lock:
            session.touch()
            resolved = await self.locator_resolver.resolve(session, locator_spec)
            target = resolved.element_handle or resolved.locator
            assert target is not None

            js_probe = """el => {
                const tag = (el.tagName || '').toLowerCase();
                const typeAttr = (el.getAttribute('type') || '').toLowerCase();
                const hint = [el.name || '', el.id || '', el.getAttribute('aria-label') || ''].join(' ').toLowerCase();
                const isSensitive = (tag === 'input' && (typeAttr === 'password' || typeAttr === 'hidden'))
                    || /\\b(password|passwd|pwd|secret|token|api_key|apikey|auth)\\b/.test(hint);

                let validity = null;
                let validationMessage = '';
                let checkValidityResult = null;
                if (typeof el.checkValidity === 'function' && el.validity) {
                    checkValidityResult = Boolean(el.checkValidity());
                    validationMessage = String(el.validationMessage || '');
                    validity = {
                        valid: Boolean(el.validity.valid),
                        valueMissing: Boolean(el.validity.valueMissing),
                        typeMismatch: Boolean(el.validity.typeMismatch),
                        patternMismatch: Boolean(el.validity.patternMismatch),
                        tooShort: Boolean(el.validity.tooShort),
                        tooLong: Boolean(el.validity.tooLong),
                        rangeUnderflow: Boolean(el.validity.rangeUnderflow),
                        rangeOverflow: Boolean(el.validity.rangeOverflow),
                        stepMismatch: Boolean(el.validity.stepMismatch),
                        customError: Boolean(el.validity.customError),
                    };
                }

                // Collect aria-errormessage or enclosing alert/error nodes (custom JS/server validation)
                const customErrors = [];
                const ariaErrId = el.getAttribute('aria-errormessage');
                if (ariaErrId) {
                    const errNode = document.getElementById(ariaErrId);
                    if (errNode && errNode.textContent) customErrors.push(errNode.textContent.trim());
                }
                const scope = el.closest('form, [role="form"], fieldset, .field, .form-group') || el.parentElement;
                if (scope) {
                    const alertNodes = scope.querySelectorAll('[role="alert"], .error, .error-message, .invalid-feedback, [aria-invalid="true"]');
                    for (const node of alertNodes) {
                        if (node === el) continue;
                        const txt = (node.innerText || node.textContent || '').trim();
                        if (txt) customErrors.push(txt);
                    }
                }

                return {
                    tag,
                    input_type: typeAttr,
                    required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
                    aria_invalid: el.getAttribute('aria-invalid'),
                    min: el.getAttribute('min'),
                    max: el.getAttribute('max'),
                    min_length: el.getAttribute('minlength'),
                    max_length: el.getAttribute('maxlength'),
                    pattern: el.getAttribute('pattern'),
                    value: isSensitive ? '[REDACTED]' : (el.value !== undefined ? String(el.value) : null),
                    native_valid: checkValidityResult,
                    validity,
                    native_validation_message: validationMessage,
                    custom_error_messages: Array.from(new Set(customErrors)).slice(0, 10),
                };
            }"""

            data: dict[str, Any] = await target.evaluate(js_probe)
            if isinstance(data.get("value"), str) and data["value"] != "[REDACTED]":
                data["value"] = redact_sensitive_text(data["value"])
            data["custom_error_messages"] = [
                redact_sensitive_text(m) for m in (data.get("custom_error_messages") or [])
            ]
            data["strategy"] = resolved.strategy_used
            return data

    async def inspect_table(
        self,
        session: BrowserSession,
        locator_spec: LocatorSpec | None = None,
        *,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        """Inspect scoped HTML/ARIA table headings, rows, loading state, pagination, and virtualisation."""
        async with session.execution_lock:
            session.touch()
            spec = locator_spec or LocatorSpec(strategy="css", value="table, [role='table'], [role='grid']")
            resolved = await self.locator_resolver.resolve(session, spec)
            target = resolved.element_handle or resolved.locator
            assert target is not None

            js_probe = """(el, maxRows) => {
                const headingNodes = el.querySelectorAll('thead th, tr th, [role="columnheader"]');
                const headings = Array.from(headingNodes)
                    .map(h => String(h.innerText || h.textContent || '').trim())
                    .filter(Boolean);

                let rowNodes = Array.from(el.querySelectorAll('tbody tr'));
                if (rowNodes.length === 0) {
                    rowNodes = Array.from(el.querySelectorAll('tr')).filter(r => !r.querySelector('th'));
                }
                if (rowNodes.length === 0) {
                    rowNodes = Array.from(el.querySelectorAll('[role="row"]')).filter(
                        r => !r.querySelector('[role="columnheader"]')
                    );
                }

                const totalDomRows = rowNodes.length;
                const rows = [];
                for (const r of rowNodes.slice(0, maxRows)) {
                    const cellNodes = Array.from(r.querySelectorAll('td, [role="cell"], [role="gridcell"]'));
                    const cells = cellNodes.map(c => String(c.innerText || c.textContent || '').trim());
                    rows.push({
                        cells,
                        text: String(r.innerText || r.textContent || '').trim(),
                        row_id: r.getAttribute('data-row-id') || r.getAttribute('data-id') || r.id || null,
                    });
                }

                const container = el.parentElement || document.body;
                const loadingDetected = Boolean(
                    el.getAttribute('aria-busy') === 'true'
                    || el.querySelector('[aria-busy="true"], .loading, .spinner, [data-loading="true"]')
                );
                const paginationEl = container.querySelector(
                    'nav[aria-label*="pag" i], .pagination, [data-testid*="pagination" i], [data-pagination]'
                );
                const hasNextControl = Boolean(
                    container.querySelector('a[rel="next"], button[aria-label*="next" i], [data-testid*="next-page" i]')
                );
                const ariaRowCount = el.getAttribute('aria-rowcount');
                const isVirtualized = Boolean(
                    el.getAttribute('data-virtualized') === 'true'
                    || (ariaRowCount && Number(ariaRowCount) > totalDomRows)
                );

                return {
                    headings,
                    row_count: totalDomRows,
                    rows,
                    truncated_rows: totalDomRows > maxRows,
                    loading_detected: loadingDetected,
                    has_pagination: Boolean(paginationEl || hasNextControl),
                    is_virtualized: isVirtualized,
                    aria_rowcount: ariaRowCount ? Number(ariaRowCount) : null,
                };
            }"""

            table_data: dict[str, Any] = await target.evaluate(js_probe, max_rows)
            for row in table_data.get("rows") or []:
                row["text"] = redact_sensitive_text(row.get("text", ""))
                row["cells"] = [redact_sensitive_text(c) for c in (row.get("cells") or [])]
            table_data["strategy"] = resolved.strategy_used
            return table_data
