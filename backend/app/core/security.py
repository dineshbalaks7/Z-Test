"""Security controls for target authorisation, SSRF protection, credential redaction, and bounded execution."""

import asyncio
from dataclasses import dataclass
import ipaddress
import re
import socket
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.core.config import Settings
from app.core.exceptions import ExecutionBoundExceededError, TargetNotAuthorisedError

_METADATA_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
    }
)

_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)

_CGNAT_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")

_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "auth",
        "authorization",
        "password",
        "passwd",
        "pwd",
        "secret",
        "api_key",
        "apikey",
        "key",
        "session",
        "session_id",
        "sid",
        "jwt",
        "code",
        "signature",
        "sig",
        "credential",
        "credentials",
    }
)

_SENSITIVE_TEXT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"\bgsk_[A-Za-z0-9]{10,}\b"), "[REDACTED_API_KEY]"),
    (
        re.compile(
            r"((?:password|passwd|pwd|secret|token|api_key|apikey|authorization)\s*[=:]\s*)([^\s,;\"']+)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
]


@dataclass(frozen=True, slots=True)
class AgentExecutionBounds:
    """Immutable execution limits enforced by future agent orchestrators."""

    max_steps: int
    max_retries: int
    max_llm_calls: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "AgentExecutionBounds":
        """Construct execution bounds from runtime settings."""
        return cls(
            max_steps=settings.AGENT_MAX_STEPS,
            max_retries=settings.AGENT_MAX_RETRIES,
            max_llm_calls=settings.AGENT_MAX_LLM_CALLS,
        )

    def assert_within_limits(self, *, steps: int = 0, retries: int = 0, llm_calls: int = 0) -> None:
        """Raise ExecutionBoundExceededError if any configured bound is exceeded."""
        if steps > self.max_steps:
            raise ExecutionBoundExceededError(
                f"Agent step limit exceeded ({steps} > {self.max_steps})."
            )
        if retries > self.max_retries:
            raise ExecutionBoundExceededError(
                f"Agent retry limit exceeded ({retries} > {self.max_retries})."
            )
        if llm_calls > self.max_llm_calls:
            raise ExecutionBoundExceededError(
                f"Agent LLM call limit exceeded ({llm_calls} > {self.max_llm_calls})."
            )


def redact_sensitive_value(value: str | None, visible_chars: int = 4) -> str:
    """Mask sensitive tokens or credentials before logging or serialisation."""
    if not value:
        return ""
    if len(value) <= visible_chars:
        return "*" * len(value)
    return f"{'*' * (len(value) - visible_chars)}{value[-visible_chars:]}"


def redact_sensitive_text(text: str | None) -> str:
    """Sanitise bearer tokens, JWTs, API keys, and credential assignments from logs/errors."""
    if not text:
        return ""
    sanitised = text
    for pattern, replacement in _SENSITIVE_TEXT_PATTERNS:
        sanitised = pattern.sub(replacement, sanitised)
    return sanitised


def sanitise_url(url: str) -> str:
    """Strip embedded credentials and redact sensitive query parameter values from a URL."""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except Exception:
        return "[INVALID_URL]"

    if parsed.scheme not in {"http", "https"}:
        return f"{parsed.scheme}://[REDACTED]" if parsed.scheme else url

    hostname = parsed.hostname or ""
    netloc = f"[{hostname}]" if ":" in hostname else hostname
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"

    if parsed.query:
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        redacted_pairs = [
            (k, "[REDACTED]" if k.lower() in _SENSITIVE_QUERY_KEYS else v)
            for k, v in pairs
        ]
        query = urlencode(redacted_pairs)
    else:
        query = ""

    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, query, ""))


def _normalize_origin(scheme: str, hostname: str, port: int | None) -> str:
    scheme_l = scheme.lower()
    host_l = hostname.lower()
    if port is None or (scheme_l == "http" and port == 80) or (scheme_l == "https" and port == 443):
        return f"{scheme_l}://{host_l}"
    if ":" in host_l and not host_l.startswith("["):
        host_l = f"[{host_l}]"
    return f"{scheme_l}://{host_l}:{port}"


def _unwrap_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def _is_localhost_allowed(settings: Settings) -> bool:
    return (
        settings.APP_ENV.strip().lower() in {"development", "testing"}
        and settings.BROWSER_ALLOW_LOCALHOST
    )


def _check_ip_allowed(raw_ip: str, settings: Settings) -> None:
    ip_obj = _unwrap_ip(ipaddress.ip_address(raw_ip))

    if ip_obj in _METADATA_IPS or ip_obj.is_link_local:
        raise TargetNotAuthorisedError(
            f"Target resolved to restricted link-local or metadata IP address '{ip_obj}'."
        )

    if ip_obj.is_loopback:
        if not _is_localhost_allowed(settings):
            raise TargetNotAuthorisedError(
                "Localhost/loopback targets are blocked unless BROWSER_ALLOW_LOCALHOST=true in development/testing."
            )
        return

    if ip_obj.is_unspecified or ip_obj.is_multicast or ip_obj.is_reserved:
        raise TargetNotAuthorisedError(
            f"Target resolved to non-routable IP address '{ip_obj}'."
        )

    is_cgnat = isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NETWORK
    if ip_obj.is_private or is_cgnat:
        if not settings.ALLOW_PRIVATE_NETWORK_TARGETS:
            raise TargetNotAuthorisedError(
                f"Target resolved to private network IP address '{ip_obj}'."
            )


def _validate_url_structure_and_allowlists(url: str, settings: Settings) -> tuple[str, str, int]:
    cleaned = url.strip()
    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise TargetNotAuthorisedError("Malformed target URL.") from exc

    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise TargetNotAuthorisedError("Only valid http:// and https:// URLs are permitted.")

    if parsed.username is not None or parsed.password is not None:
        raise TargetNotAuthorisedError("URLs containing embedded credentials are not permitted.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise TargetNotAuthorisedError("Target URL contains an invalid port.") from exc

    scheme = parsed.scheme.lower()
    hostname = parsed.hostname.lower().rstrip(".")
    resolved_port = port if port is not None else (443 if scheme == "https" else 80)

    if hostname in _METADATA_HOSTNAMES:
        raise TargetNotAuthorisedError(f"Target host '{hostname}' is restricted metadata host.")

    if settings.BROWSER_ALLOWED_ORIGINS:
        target_origin = _normalize_origin(scheme, hostname, port)
        allowed_origins = set()
        for entry in settings.BROWSER_ALLOWED_ORIGINS:
            ep = urlparse(entry)
            if ep.hostname:
                allowed_origins.add(_normalize_origin(ep.scheme, ep.hostname, ep.port))
        if target_origin not in allowed_origins:
            raise TargetNotAuthorisedError(
                f"Target origin '{target_origin}' is not in BROWSER_ALLOWED_ORIGINS."
            )

    if settings.ALLOWED_TARGET_DOMAINS:
        allowed_domains = {domain.lower().rstrip(".") for domain in settings.ALLOWED_TARGET_DOMAINS}
        if hostname not in allowed_domains and not any(
            hostname.endswith(f".{domain}") for domain in allowed_domains
        ):
            raise TargetNotAuthorisedError(
                f"Target host '{hostname}' is not in ALLOWED_TARGET_DOMAINS."
            )

    # Check literal IP or explicit localhost hostname before DNS resolution.
    if hostname == "localhost" or hostname.endswith(".localhost"):
        if not _is_localhost_allowed(settings):
            raise TargetNotAuthorisedError(
                "Localhost targets are disabled. Enable BROWSER_ALLOW_LOCALHOST=true in development/testing."
            )
    else:
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            pass
        else:
            _check_ip_allowed(hostname, settings)

    return cleaned, hostname, resolved_port


def validate_target_url_policy(url: str, settings: Settings) -> str:
    """
    Validate a target URL against scheme, credential, literal-IP SSRF, and origin/domain rules.
    """
    cleaned, _, _ = _validate_url_structure_and_allowlists(url, settings)
    return cleaned


async def validate_target_url_async(url: str, settings: Settings) -> str:
    """
    Validate a target URL including asynchronous DNS resolution checks to mitigate SSRF.
    """
    cleaned, hostname, port = _validate_url_structure_and_allowlists(url, settings)

    # If hostname is already a literal IP, static check already validated it.
    try:
        ipaddress.ip_address(hostname)
        return cleaned
    except ValueError:
        pass

    loop = asyncio.get_running_loop()
    try:
        addrinfo = await loop.getaddrinfo(
            hostname,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise TargetNotAuthorisedError(
            f"Unable to resolve target host '{hostname}' safely."
        ) from exc

    if not addrinfo:
        raise TargetNotAuthorisedError(f"Target host '{hostname}' resolved to no addresses.")

    for entry in addrinfo:
        sockaddr = entry[4]
        if sockaddr:
            raw_ip = str(sockaddr[0]).split("%")[0]
            _check_ip_allowed(raw_ip, settings)

    return cleaned
