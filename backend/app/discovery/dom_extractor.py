"""Read-only Playwright DOM intelligence extraction for Module 3 discovery."""

from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Page

from app.core.config import Settings
from app.core.security import redact_sensitive_text, sanitise_url
from app.discovery.url_utils import is_destructive_action
from app.schemas.discovery import (
    DialogSummarySchema,
    DiscoveredElementSchema,
    HeadingSchema,
    LocatorCandidate,
    TableSummarySchema,
)

_DOM_INTELLIGENCE_SCRIPT = """
({ maxElements, maxTextLength }) => {
  const isVisible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const cleanText = (val, limit = 200) => {
    if (!val) return null;
    const s = String(val).replace(/\\s+/g, ' ').trim();
    return s ? s.slice(0, limit) : null;
  };

  const getTestId = (el) =>
    el.getAttribute('data-testid') ||
    el.getAttribute('data-test') ||
    el.getAttribute('data-cy') ||
    null;

  const getLabelText = (el) => {
    const ariaLabel = cleanText(el.getAttribute('aria-label'), 160);
    if (ariaLabel) return ariaLabel;

    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy
        .split(/\\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((n) => cleanText(n.innerText || n.textContent, 120))
        .filter(Boolean);
      if (parts.length > 0) return parts.join(' ');
    }

    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl) {
          const t = cleanText(lbl.innerText || lbl.textContent, 160);
          if (t) return t;
        }
      } catch (_) {}
    }

    const parentLabel = el.closest('label');
    if (parentLabel) {
      const clone = parentLabel.cloneNode(true);
      clone.querySelectorAll('input, select, textarea, button').forEach((n) => n.remove());
      const t = cleanText(clone.innerText || clone.textContent, 160);
      if (t) return t;
    }
    return null;
  };

  const isSensitive = (el) => {
    const tag = el.tagName.toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && (inputType === 'password' || inputType === 'hidden')) {
      return true;
    }
    const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
    if (ac.includes('password') || ac === 'one-time-code') return true;

    const hint = [
      el.getAttribute('name') || '',
      el.getAttribute('id') || '',
      el.getAttribute('aria-label') || '',
      el.getAttribute('placeholder') || '',
    ].join(' ').toLowerCase();
    return /\\b(password|passwd|pwd|secret|token|api_key|apikey|auth|csrf)\\b/.test(hint);
  };

  const getRole = (el) => {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit.toLowerCase();
    const tag = el.tagName.toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'button' || (tag === 'input' && ['submit', 'button', 'reset'].includes(inputType))) {
      return 'button';
    }
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      if (inputType === 'checkbox') return 'checkbox';
      if (inputType === 'radio') return 'radio';
      if (inputType === 'search') return 'searchbox';
      return 'textbox';
    }
    return null;
  };

  const classifyElement = (el) => {
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();

    if (role === 'tab') return 'tab';
    if (role === 'menuitem') return 'menu_item';
    if (tag === 'button' || role === 'button' || (tag === 'input' && ['submit', 'button', 'reset'].includes(inputType))) {
      return 'button';
    }
    if (tag === 'a' || role === 'link') return 'link';
    if (tag === 'select' || role === 'combobox') return 'dropdown';
    if ((tag === 'input' && inputType === 'checkbox') || role === 'checkbox') return 'checkbox';
    if ((tag === 'input' && inputType === 'radio') || role === 'radio') return 'radio';
    if (tag === 'textarea') return 'textarea';
    if (tag === 'input' || role === 'textbox' || role === 'searchbox') return 'input';
    return 'interactive';
  };

  const getElementText = (el, sensitive) => {
    const tag = el.tagName.toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input') {
      if (['submit', 'button', 'reset'].includes(inputType)) {
        return cleanText(el.value, 140);
      }
      return null;
    }
    if (sensitive || tag === 'textarea' || tag === 'select') return null;
    return cleanText(el.innerText || el.textContent, 140);
  };

  const getStableCss = (el) => {
    const tag = el.tagName.toLowerCase();
    const id = el.getAttribute('id');
    if (id && /^[a-zA-Z][a-zA-Z0-9_-]{0,60}$/.test(id) && !/\\d{5,}/.test(id)) {
      return `#${CSS.escape(id)}`;
    }
    const name = el.getAttribute('name');
    if (name && /^[a-zA-Z0-9_.-]{1,60}$/.test(name)) {
      return `${tag}[name="${name.replace(/"/g, '\\"')}"]`;
    }
    const aria = el.getAttribute('aria-label');
    if (aria && aria.length <= 80) {
      return `${tag}[aria-label="${aria.replace(/"/g, '\\"')}"]`;
    }
    return null;
  };

  const extractValidationRules = (el) => {
    const rules = {};
    const attrs = ['min', 'max', 'minlength', 'maxlength', 'pattern', 'step'];
    for (const attr of attrs) {
      const val = el.getAttribute(attr);
      if (val !== null && val !== '') {
        rules[attr] = val;
      }
    }
    if (el.getAttribute('aria-invalid') === 'true') {
      rules.aria_invalid = true;
    }
    return rules;
  };

  const headings = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6'))
    .filter(isVisible)
    .slice(0, 40)
    .map((h) => ({
      level: Number(h.tagName.slice(1)),
      text: cleanText(h.innerText || h.textContent, 200) || '',
    }))
    .filter((h) => h.text.length > 0);

  const rawBodyText = (document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').trim();
  const visibleText = rawBodyText.slice(0, maxTextLength);

  const selector = [
    'button',
    'a[href]',
    'input:not([type="hidden"])',
    'select',
    'textarea',
    '[role="button"]',
    '[role="link"]',
    '[role="textbox"]',
    '[role="searchbox"]',
    '[role="combobox"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="tab"]',
    '[role="menuitem"]',
  ].join(', ');

  const elements = [];
  const elementMetaMap = new WeakMap();
  const seen = new Set();

  for (const el of document.querySelectorAll(selector)) {
    if (seen.has(el) || !isVisible(el)) continue;
    seen.add(el);

    const tag = el.tagName.toLowerCase();
    const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : null;
    const sensitive = isSensitive(el);
    const category = classifyElement(el);
    const label = getLabelText(el);
    const placeholder = cleanText(el.getAttribute('placeholder'), 140);
    const text = getElementText(el, sensitive);
    const role = getRole(el);
    const testId = getTestId(el);
    const accessibleName = label || text || placeholder || cleanText(el.getAttribute('title'), 140);

    const entry = {
      element_key: `el_${elements.length + 1}`,
      category,
      tag,
      role,
      accessible_name: accessibleName,
      label,
      placeholder,
      text,
      test_id: testId,
      name_attr: cleanText(el.getAttribute('name'), 100),
      input_type: inputType,
      required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      sensitive,
      validation_rules: extractValidationRules(el),
      stable_css: getStableCss(el),
      href: tag === 'a' ? el.getAttribute('href') : null,
      has_download_attr: tag === 'a' && el.hasAttribute('download'),
      options:
        tag === 'select'
          ? Array.from(el.options)
              .slice(0, 50)
              .map((opt) => cleanText(opt.text || opt.value, 80))
              .filter(Boolean)
          : [],
    };
    elements.push(entry);
    elementMetaMap.set(el, entry);
    if (elements.length >= maxElements) break;
  }

  // Extract navigation containers and links
  const navItems = [];
  const classifyNavSource = (el) => {
    if (el.getAttribute('role') === 'tab' || el.closest('[role="tablist"]')) return 'tab';
    if (el.closest('[aria-label*="breadcrumb" i], .breadcrumb, nav.breadcrumbs')) return 'breadcrumb';
    if (el.closest('[aria-label*="pagination" i], .pagination')) return 'pagination';
    if (el.closest('aside, [data-sidebar], .sidebar')) return 'sidebar';
    if (el.closest('nav, [role="navigation"], [role="menubar"], [role="menu"]')) return 'nav_menu';
    return 'anchor';
  };

  for (const el of document.querySelectorAll('a[href], [role="tab"][href], [role="tab"][data-route], [role="menuitem"][href]')) {
    if (!isVisible(el)) continue;
    const href = el.getAttribute('href') || el.getAttribute('data-route');
    if (!href) continue;
    const meta = elementMetaMap.get(el);
    navItems.push({
      source_type: classifyNavSource(el),
      label: cleanText(el.innerText || el.textContent || el.getAttribute('aria-label'), 140),
      href,
      has_download_attr: el.hasAttribute('download'),
      element_key: meta ? meta.element_key : null,
      test_id: getTestId(el),
      role: getRole(el),
      stable_css: getStableCss(el),
    });
    if (navItems.length >= 150) break;
  }

  // Extract forms (native <form> + JS-driven containers)
  const rawForms = [];
  const serializeControl = (el) => {
    const meta = elementMetaMap.get(el);
    if (meta) return meta;
    const tag = el.tagName.toLowerCase();
    const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : null;
    const sensitive = isSensitive(el);
    return {
      element_key: `form_el_${Math.random().toString(36).slice(2, 8)}`,
      category: classifyElement(el),
      tag,
      role: getRole(el),
      accessible_name: getLabelText(el) || cleanText(el.getAttribute('placeholder'), 140),
      label: getLabelText(el),
      placeholder: cleanText(el.getAttribute('placeholder'), 140),
      text: getElementText(el, sensitive),
      test_id: getTestId(el),
      name_attr: cleanText(el.getAttribute('name'), 100),
      input_type: inputType,
      required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      sensitive,
      validation_rules: extractValidationRules(el),
      stable_css: getStableCss(el),
      options:
        tag === 'select'
          ? Array.from(el.options)
              .slice(0, 50)
              .map((opt) => cleanText(opt.text || opt.value, 80))
              .filter(Boolean)
          : [],
    };
  };

  const collectFormRecord = (container, isNative, idx) => {
    const controls = Array.from(
      container.querySelectorAll('input:not([type="hidden"]), select, textarea, button, [role="button"]')
    ).filter(isVisible);
    const fields = [];
    const buttons = [];
    for (const c of controls) {
      const s = serializeControl(c);
      if (s.category === 'button') buttons.push(s);
      else fields.push(s);
    }
    if (fields.length === 0 && buttons.length === 0) return null;

    const formErrors = Array.from(
      container.querySelectorAll('[role="alert"], .error, .error-message, .invalid-feedback, [aria-invalid="true"]')
    )
      .filter(isVisible)
      .map((n) => cleanText(n.innerText || n.textContent, 200))
      .filter(Boolean);

    return {
      form_identifier:
        container.getAttribute('id') ||
        container.getAttribute('data-testid') ||
        container.getAttribute('name') ||
        `${isNative ? 'form' : 'js_form'}_${idx + 1}`,
      name:
        cleanText(container.getAttribute('aria-label'), 140) ||
        cleanText(container.getAttribute('name'), 140) ||
        null,
      action: container.getAttribute('action') || null,
      is_native_form: isNative,
      fields: fields.slice(0, 50),
      buttons: buttons.slice(0, 15),
      validation_messages: formErrors.slice(0, 10),
    };
  };

  const nativeForms = Array.from(document.querySelectorAll('form')).filter(isVisible);
  nativeForms.forEach((formEl, idx) => {
    const rec = collectFormRecord(formEl, true, idx);
    if (rec) rawForms.push(rec);
  });

  // JS-driven forms outside native <form> tags
  const jsContainers = Array.from(
    document.querySelectorAll('[role="form"], dialog[open], [role="dialog"], section, .form-container, .card')
  ).filter((el) => isVisible(el) && !el.closest('form') && !el.querySelector('form'));

  const usedContainers = new Set();
  jsContainers.forEach((container, idx) => {
    // Skip outer container if an inner child was already collected
    for (const other of usedContainers) {
      if (other.contains(container) || container.contains(other)) return;
    }
    const inputs = container.querySelectorAll('input:not([type="hidden"]), select, textarea');
    const btns = container.querySelectorAll('button, [role="button"]');
    if (inputs.length >= 1 && btns.length >= 1) {
      const rec = collectFormRecord(container, false, rawForms.length + idx);
      if (rec) {
        usedContainers.add(container);
        rawForms.push(rec);
      }
    }
  });

  const tables = Array.from(document.querySelectorAll('table'))
    .filter(isVisible)
    .slice(0, 20)
    .map((tbl) => {
      const captionEl = tbl.querySelector('caption');
      const headers = Array.from(tbl.querySelectorAll('thead th, tr:first-child th'))
        .map((th) => cleanText(th.innerText || th.textContent, 80))
        .filter(Boolean);
      const bodyRows = tbl.querySelectorAll('tbody tr').length || Math.max(0, tbl.querySelectorAll('tr').length - (headers.length ? 1 : 0));
      return {
        caption: captionEl ? cleanText(captionEl.innerText || captionEl.textContent, 140) : null,
        headers: headers.slice(0, 30),
        row_count: bodyRows,
      };
    });

  const dialogs = Array.from(document.querySelectorAll('dialog, [role="dialog"], [role="alertdialog"]'))
    .slice(0, 20)
    .map((dlg) => {
      const heading = dlg.querySelector('h1, h2, h3, [role="heading"]');
      return {
        title:
          cleanText(dlg.getAttribute('aria-label'), 120) ||
          (heading ? cleanText(heading.innerText || heading.textContent, 120) : null),
        role: (dlg.getAttribute('role') || 'dialog').toLowerCase(),
        is_open: Boolean(dlg.hasAttribute('open') || isVisible(dlg)),
      };
    });

  const validationMessages = Array.from(
    document.querySelectorAll('[role="alert"], .error, .error-message, .invalid-feedback, .validation-error')
  )
    .filter(isVisible)
    .slice(0, 20)
    .map((n) => cleanText(n.innerText || n.textContent, 200))
    .filter(Boolean);

  return {
    title: cleanText(document.title, 300) || '',
    headings,
    visible_text: visibleText,
    elements,
    nav_items: navItems,
    forms: rawForms,
    tables,
    dialogs,
    validation_messages: validationMessages,
  };
}
"""


def build_locator_candidates(raw_el: dict[str, Any]) -> list[LocatorCandidate]:
    """Generate ranked stable LocatorSpec-compatible candidates preferring accessibility."""
    candidates: list[LocatorCandidate] = []
    priority = 1

    test_id = raw_el.get("test_id")
    if test_id:
        candidates.append(
            LocatorCandidate(strategy="test_id", value=str(test_id), priority=priority)
        )
        priority += 1

    role = raw_el.get("role")
    name = raw_el.get("accessible_name")
    if role and name:
        candidates.append(
            LocatorCandidate(
                strategy="role",
                role=str(role),
                name=str(name),
                exact=False,
                priority=priority,
            )
        )
        priority += 1

    label = raw_el.get("label")
    if label:
        candidates.append(
            LocatorCandidate(strategy="label", value=str(label), exact=False, priority=priority)
        )
        priority += 1

    placeholder = raw_el.get("placeholder")
    if placeholder:
        candidates.append(
            LocatorCandidate(
                strategy="placeholder",
                value=str(placeholder),
                exact=False,
                priority=priority,
            )
        )
        priority += 1

    text = raw_el.get("text")
    if text and raw_el.get("category") in {"button", "link", "tab", "menu_item"}:
        candidates.append(
            LocatorCandidate(strategy="text", value=str(text), exact=False, priority=priority)
        )
        priority += 1

    stable_css = raw_el.get("stable_css")
    if stable_css:
        candidates.append(
            LocatorCandidate(strategy="css", value=str(stable_css), priority=priority)
        )

    return candidates


@dataclass
class ExtractedPageSnapshot:
    """In-memory DOM intelligence snapshot produced from a single Playwright page."""

    url: str
    title: str
    headings: list[HeadingSchema] = field(default_factory=list)
    visible_text_excerpt: str = ""
    elements: list[DiscoveredElementSchema] = field(default_factory=list)
    raw_elements: list[dict[str, Any]] = field(default_factory=list)
    raw_nav_items: list[dict[str, Any]] = field(default_factory=list)
    raw_forms: list[dict[str, Any]] = field(default_factory=list)
    tables: list[TableSummarySchema] = field(default_factory=list)
    dialogs: list[DialogSummarySchema] = field(default_factory=list)
    validation_messages: list[str] = field(default_factory=list)


class DomIntelligenceExtractor:
    """Extracts structured semantic DOM metadata from a Playwright Page without raw HTML."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def extract(self, page: Page) -> ExtractedPageSnapshot:
        """Run bounded read-only DOM extraction on the active Playwright page."""
        raw: dict[str, Any] = await page.evaluate(
            _DOM_INTELLIGENCE_SCRIPT,
            {
                "maxElements": self.settings.DISCOVERY_MAX_ELEMENTS_PER_PAGE,
                "maxTextLength": self.settings.DISCOVERY_MAX_TEXT_LENGTH,
            },
        )

        elements: list[DiscoveredElementSchema] = []
        for raw_el in raw.get("elements", []):
            accessible_name = redact_sensitive_text(raw_el.get("accessible_name")) or None
            label = redact_sensitive_text(raw_el.get("label")) or None
            placeholder = redact_sensitive_text(raw_el.get("placeholder")) or None
            text = redact_sensitive_text(raw_el.get("text")) or None
            destructive = is_destructive_action(
                accessible_name or text or label,
                raw_el.get("href"),
            )
            requires_approval = destructive or (
                raw_el.get("category") == "button"
                and raw_el.get("input_type") != "submit"
                and not raw_el.get("href")
            )

            elements.append(
                DiscoveredElementSchema(
                    element_key=str(raw_el["element_key"]),
                    category=str(raw_el["category"]),
                    tag=str(raw_el["tag"]),
                    role=raw_el.get("role"),
                    accessible_name=accessible_name,
                    label=label,
                    placeholder=placeholder,
                    test_id=raw_el.get("test_id"),
                    input_type=raw_el.get("input_type"),
                    required=bool(raw_el.get("required", False)),
                    disabled=bool(raw_el.get("disabled", False)),
                    sensitive=bool(raw_el.get("sensitive", False)),
                    validation_rules=raw_el.get("validation_rules") or {},
                    locator_candidates=build_locator_candidates(raw_el),
                    is_destructive_candidate=destructive,
                    requires_approval=requires_approval,
                )
            )

        return ExtractedPageSnapshot(
            url=sanitise_url(page.url),
            title=redact_sensitive_text(raw.get("title", "")),
            headings=[
                HeadingSchema(level=int(h["level"]), text=redact_sensitive_text(h["text"]))
                for h in raw.get("headings", [])
            ],
            visible_text_excerpt=redact_sensitive_text(raw.get("visible_text", "")),
            elements=elements,
            raw_elements=raw.get("elements", []),
            raw_nav_items=raw.get("nav_items", []),
            raw_forms=raw.get("forms", []),
            tables=[TableSummarySchema(**t) for t in raw.get("tables", [])],
            dialogs=[DialogSummarySchema(**d) for d in raw.get("dialogs", [])],
            validation_messages=[
                redact_sensitive_text(m) for m in raw.get("validation_messages", []) if m
            ],
        )
