"""URL normalisation, origin helpers, and destructive/download link safety heuristics."""

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.core.security import sanitise_url

_TRACKING_QUERY_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
    }
)

_DESTRUCTIVE_KEYWORDS_RE = re.compile(
    r"\b("
    r"log\s*out|logout|sign\s*out|signout|"
    r"delete|remove|destroy|purge|drop|erase|terminate|"
    r"pay|checkout|purchase|buy\s+now|charge|billing|subscribe|cancel\s+subscription|"
    r"revoke|disable\s+account|deactivate"
    r")\b",
    re.IGNORECASE,
)

_DOWNLOAD_EXTENSIONS = frozenset(
    {
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".7z",
        ".rar",
        ".exe",
        ".msi",
        ".dmg",
        ".pkg",
        ".deb",
        ".rpm",
        ".csv",
        ".xlsx",
        ".xls",
        ".docx",
        ".doc",
        ".pptx",
        ".mp4",
        ".mp3",
    }
)


def extract_origin(url: str) -> str:
    """Return canonical scheme://host[:port] origin for a valid HTTP(S) URL."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{host}"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{scheme}://{host}:{port}"


def is_same_origin(url_a: str, url_b: str) -> bool:
    """Return True if two HTTP(S) URLs share the exact same canonical origin."""
    try:
        return extract_origin(url_a) == extract_origin(url_b)
    except Exception:
        return False


def normalise_url(url: str) -> str:
    """Normalise an HTTP(S) URL for duplicate detection without mutating route semantics."""
    orig_parsed = urlparse(url.strip())
    clean = sanitise_url(url.strip())
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return clean

    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        netloc = f"[{host}]" if ":" in host else host
    else:
        netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    # Preserve SPA hash routes like "#/users", drop plain anchor fragments like "#section".
    fragment = orig_parsed.fragment if orig_parsed.fragment.startswith("/") else ""

    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    filtered = sorted(
        (k, v) for k, v in pairs if k.lower() not in _TRACKING_QUERY_PARAMS
    )
    query = urlencode(filtered)

    return urlunparse((scheme, netloc, path, "", query, fragment))


def is_destructive_action(label: str | None = None, href: str | None = None) -> bool:
    """Detect labels or URLs indicating logout, deletion, payment, or data-modifying admin actions."""
    combined = " ".join(part for part in (label, href) if part)
    if not combined:
        return False
    return bool(_DESTRUCTIVE_KEYWORDS_RE.search(combined))


def is_download_target(href: str | None = None, *, has_download_attr: bool = False) -> bool:
    """Return True if a link targets a downloadable binary/document rather than an HTML page."""
    if has_download_attr:
        return True
    if not href:
        return False
    parsed = urlparse(href.strip())
    path_lower = (parsed.path or "").lower()
    return any(path_lower.endswith(ext) for ext in _DOWNLOAD_EXTENSIONS)
