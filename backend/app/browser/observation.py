"""Lightweight compact page observation with temporary element references and sensitive-field redaction."""

from dataclasses import dataclass, field
from typing import Any
import uuid

from playwright.async_api import ElementHandle

from app.browser.session import BrowserSession
from app.core.config import Settings
from app.core.security import sanitise_url
from app.schemas.browser import HeadingInfo, ObservedElement, PageObservation
from app.utils.datetime import utc_now

_OBSERVATION_SCRIPT = """
(maxTextLength) => {
  const isVisible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const getLabelText = (el) => {
    const ariaLabel = el.getAttribute('aria-label');
    if (ariaLabel && ariaLabel.trim()) return ariaLabel.trim();

    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy
        .split(/\\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((node) => (node.innerText || node.textContent || '').trim())
        .filter(Boolean);
      if (parts.length > 0) return parts.join(' ');
    }

    if (el.id) {
      const explicitLabel = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (explicitLabel) {
        const text = (explicitLabel.innerText || explicitLabel.textContent || '').trim();
        if (text) return text;
      }
    }

    const parentLabel = el.closest('label');
    if (parentLabel) {
      const clone = parentLabel.cloneNode(true);
      clone.querySelectorAll('input, select, textarea, button').forEach((n) => n.remove());
      const text = (clone.innerText || clone.textContent || '').trim();
      if (text) return text;
    }

    return null;
  };

  const isSensitiveElement = (el) => {
    const tag = el.tagName.toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && (inputType === 'password' || inputType === 'hidden')) {
      return true;
    }
    const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
    if (ac.includes('password') || ac === 'one-time-code') {
      return true;
    }
    const hint = [
      el.getAttribute('name') || '',
      el.getAttribute('id') || '',
      el.getAttribute('aria-label') || '',
      el.getAttribute('placeholder') || '',
    ].join(' ').toLowerCase();
    return /\\b(password|passwd|pwd|secret|token|api_key|apikey|auth)\\b/.test(hint);
  };

  const classifyCategory = (el) => {
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();

    if (tag === 'button' || role === 'button' || (tag === 'input' && ['submit', 'button', 'reset'].includes(inputType))) {
      return 'button';
    }
    if (tag === 'a' || role === 'link') {
      return 'link';
    }
    if (tag === 'select' || role === 'combobox') {
      return 'dropdown';
    }
    if ((tag === 'input' && ['checkbox', 'radio'].includes(inputType)) || role === 'checkbox') {
      return 'checkbox';
    }
    if (tag === 'input' || tag === 'textarea' || role === 'textbox') {
      return 'input';
    }
    return 'interactive';
  };

  const headings = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6'))
    .filter(isVisible)
    .slice(0, 30)
    .map((h) => ({
      level: Number(h.tagName.slice(1)),
      text: (h.innerText || h.textContent || '').trim().slice(0, 200),
    }))
    .filter((h) => h.text.length > 0);

  const rawText = (document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').trim();
  const textTruncated = rawText.length > maxTextLength;
  const visibleText = rawText.slice(0, maxTextLength);

  const candidateSelectors = [
    'button',
    'a[href]',
    'input:not([type="hidden"])',
    'select',
    'textarea',
    '[role="button"]',
    '[role="link"]',
    '[role="textbox"]',
    '[role="combobox"]',
    '[role="checkbox"]',
  ].join(', ');

  const seen = new Set();
  const elements = [];
  const matchedNodes = [];

  for (const el of document.querySelectorAll(candidateSelectors)) {
    if (seen.has(el) || !isVisible(el)) continue;
    seen.add(el);

    const tag = el.tagName.toLowerCase();
    const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : null;
    const category = classifyCategory(el);
    const label = getLabelText(el);
    const placeholder = el.getAttribute('placeholder') || null;
    const rawElemText = (
      (tag === 'input' && ['submit', 'button', 'reset'].includes(inputType))
        ? (el.value || '')
        : (el.innerText || el.textContent || '')
    ).trim();
    const text = rawElemText ? rawElemText.slice(0, 120) : null;
    const role = el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'button' ? 'button' : tag === 'select' ? 'combobox' : tag === 'textarea' ? 'textbox' : (tag === 'input' && ['checkbox', 'radio'].includes(inputType) ? inputType : (tag === 'input' ? 'textbox' : null)));
    const accessibleName = label || text || placeholder || el.getAttribute('title') || null;
    const sensitive = isSensitiveElement(el);
    const htmlId = el.id ? String(el.id).slice(0, 120) : null;
    const testId = el.getAttribute('data-testid') || el.getAttribute('data-test') || el.getAttribute('data-cy') || null;
    const nameAttr = el.getAttribute('name') || null;

    const stableAttrs = {};
    for (const attr of ['name', 'type', 'role', 'data-testid', 'data-test', 'data-cy', 'aria-label', 'title', 'placeholder', 'action']) {
      const av = el.getAttribute(attr);
      if (av && av.trim()) {
        stableAttrs[attr] = av.trim().slice(0, 120);
      }
    }
    const hrefAttr = el.getAttribute('href');
    if (hrefAttr && !hrefAttr.toLowerCase().startsWith('javascript:')) {
      try {
        const u = new URL(hrefAttr, window.location.href);
        stableAttrs['href_path'] = u.pathname.slice(0, 120);
      } catch (_) {}
    }

    let formCtx = null;
    const closestForm = el.closest('form, [role="form"]');
    if (closestForm) {
      formCtx = closestForm.getAttribute('data-testid')
        || closestForm.getAttribute('name')
        || closestForm.getAttribute('id')
        || closestForm.getAttribute('aria-label')
        || 'form';
      if (formCtx) formCtx = String(formCtx).slice(0, 120);
    }

    let parentCtx = null;
    const closestContainer = el.closest('section, article, nav, main, aside, header, footer, [role="dialog"], [role="tabpanel"], form, [data-testid], [id]');
    if (closestContainer && closestContainer !== el) {
      const cTag = closestContainer.tagName.toLowerCase();
      const cId = closestContainer.getAttribute('data-testid') || closestContainer.getAttribute('id') || closestContainer.getAttribute('role') || '';
      parentCtx = cId ? `${cTag}#${String(cId).slice(0, 80)}` : cTag;
    }

    const nearbyHeadings = [];
    const headingNodes = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6')).filter(isVisible);
    const containerScope = closestForm || closestContainer;
    if (containerScope) {
      for (const h of headingNodes) {
        if (containerScope.contains(h)) {
          const ht = (h.innerText || h.textContent || '').trim().slice(0, 120);
          if (ht && !nearbyHeadings.includes(ht)) nearbyHeadings.push(ht);
        }
        if (nearbyHeadings.length >= 3) break;
      }
    }
    if (nearbyHeadings.length === 0) {
      for (const h of headingNodes) {
        if (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) {
          const ht = (h.innerText || h.textContent || '').trim().slice(0, 120);
          if (ht) nearbyHeadings.push(ht);
        }
      }
      if (nearbyHeadings.length > 2) {
        nearbyHeadings.splice(0, nearbyHeadings.length - 2);
      }
    }

    const locCands = [];
    if (testId) {
      locCands.push({strategy: 'test_id', value: testId});
    }
    if (role && accessibleName) {
      locCands.push({strategy: 'role', role: role, name: accessibleName.slice(0, 120), exact: true});
    }
    if (label && tag !== 'button' && tag !== 'a') {
      locCands.push({strategy: 'label', value: label.slice(0, 120), exact: true});
    }
    if (placeholder) {
      locCands.push({strategy: 'placeholder', value: placeholder.slice(0, 120), exact: true});
    }
    if (text && (tag === 'button' || tag === 'a' || role === 'button' || role === 'link')) {
      locCands.push({strategy: 'text', value: text.slice(0, 120), exact: true});
    }
    if (htmlId && !/\\d{5,}|[a-f0-9]{12,}/i.test(htmlId)) {
      locCands.push({strategy: 'css', value: `#${CSS.escape(htmlId)}`});
    }
    if (nameAttr) {
      locCands.push({strategy: 'css', value: `${tag}[name="${nameAttr.replace(/"/g, '')}"]`});
    }

    elements.push({
      category,
      tag,
      role,
      accessible_name: accessibleName ? accessibleName.slice(0, 120) : null,
      label: label ? label.slice(0, 120) : null,
      placeholder: placeholder ? placeholder.slice(0, 120) : null,
      text: sensitive && tag === 'input' ? null : text,
      input_type: inputType,
      required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      checked: category === 'checkbox' ? Boolean(el.checked) : null,
      value_redacted: sensitive,
      html_id: htmlId,
      test_id: testId,
      name_attr: nameAttr,
      stable_attributes: stableAttrs,
      form_context: formCtx,
      parent_container: parentCtx,
      nearby_headings: nearbyHeadings,
      frame_context: 'main',
      locator_candidates: locCands,
    });
    matchedNodes.push(el);

    if (elements.length >= 150) break;
  }

  return {
    title: document.title || '',
    headings,
    visible_text: visibleText,
    text_truncated: textTruncated,
    elements,
    matchedNodes,
  };
}
"""


@dataclass(slots=True)
class ObservationRefEntry:
    """Associates a temporary observation ref_id with an ElementHandle and metadata."""

    ref_id: str
    element_handle: ElementHandle
    element: ObservedElement


@dataclass(slots=True)
class CachedObservation:
    """In-memory observation state scoped to a single navigation generation."""

    observation_id: str
    navigation_generation: int
    refs: dict[str, ObservationRefEntry] = field(default_factory=dict)


class PageObserver:
    """Extracts compact structured observations and assigns temporary element references."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def observe(self, session: BrowserSession) -> PageObservation:
        """Observe the current page state and refresh temporary element references."""
        page = session.page
        max_len = self.settings.BROWSER_OBSERVATION_MAX_TEXT_LENGTH

        # Run single structured read-only inspection via evaluate_handle to capture DOM nodes
        handle = await page.evaluate_handle(_OBSERVATION_SCRIPT, max_len)
        try:
            title = str(await (await handle.get_property("title")).json_value() or "")
            headings_raw: list[dict[str, Any]] = await (
                await handle.get_property("headings")
            ).json_value()
            visible_text = str(await (await handle.get_property("visible_text")).json_value() or "")
            text_truncated = bool(
                await (await handle.get_property("text_truncated")).json_value()
            )
            elements_raw: list[dict[str, Any]] = await (
                await handle.get_property("elements")
            ).json_value()
            nodes_handle = await handle.get_property("matchedNodes")

            observation_id = uuid.uuid4().hex
            cached = CachedObservation(
                observation_id=observation_id,
                navigation_generation=session.navigation_generation,
            )

            observed_elements: list[ObservedElement] = []
            buttons: list[ObservedElement] = []
            links: list[ObservedElement] = []
            inputs: list[ObservedElement] = []
            dropdowns: list[ObservedElement] = []
            checkboxes: list[ObservedElement] = []

            for idx, item in enumerate(elements_raw):
                ref_id = f"el_{idx + 1}"
                prop_handle = await nodes_handle.get_property(str(idx))
                elem_handle = prop_handle.as_element()
                if elem_handle is None:
                    await prop_handle.dispose()
                    continue

                observed = ObservedElement(
                    ref_id=ref_id,
                    category=item["category"],
                    tag=item["tag"],
                    role=item.get("role"),
                    accessible_name=item.get("accessible_name"),
                    label=item.get("label"),
                    placeholder=item.get("placeholder"),
                    text=item.get("text"),
                    input_type=item.get("input_type"),
                    required=bool(item.get("required", False)),
                    disabled=bool(item.get("disabled", False)),
                    checked=item.get("checked"),
                    value_redacted=bool(item.get("value_redacted", False)),
                    html_id=item.get("html_id"),
                    test_id=item.get("test_id"),
                    name_attr=item.get("name_attr"),
                    stable_attributes=dict(item.get("stable_attributes") or {}),
                    form_context=item.get("form_context"),
                    parent_container=item.get("parent_container"),
                    nearby_headings=list(item.get("nearby_headings") or []),
                    frame_context=item.get("frame_context"),
                    locator_candidates=list(item.get("locator_candidates") or []),
                )
                observed_elements.append(observed)
                cached.refs[ref_id] = ObservationRefEntry(
                    ref_id=ref_id,
                    element_handle=elem_handle,
                    element=observed,
                )

                if observed.category == "button":
                    buttons.append(observed)
                elif observed.category == "link":
                    links.append(observed)
                elif observed.category == "input":
                    inputs.append(observed)
                elif observed.category == "dropdown":
                    dropdowns.append(observed)
                elif observed.category == "checkbox":
                    checkboxes.append(observed)

            session.current_observation = cached
            session.touch()

            return PageObservation(
                observation_id=observation_id,
                session_id=session.session_id,
                navigation_generation=session.navigation_generation,
                url=sanitise_url(page.url),
                title=title,
                headings=[HeadingInfo(**h) for h in headings_raw],
                visible_text=visible_text,
                text_truncated=text_truncated,
                elements=observed_elements,
                buttons=buttons,
                links=links,
                inputs=inputs,
                dropdowns=dropdowns,
                checkboxes=checkboxes,
                observed_at=utc_now(),
            )
        finally:
            await handle.dispose()
