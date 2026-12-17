"""Navigation discovery and safety classification for internal links, menus, tabs, and pagination."""

from dataclasses import dataclass
from urllib.parse import urljoin

from app.core.config import Settings
from app.core.security import redact_sensitive_text, sanitise_url
from app.discovery.dom_extractor import ExtractedPageSnapshot, build_locator_candidates
from app.discovery.url_utils import (
    is_destructive_action,
    is_download_target,
    is_same_origin,
    normalise_url,
)
from app.schemas.discovery import LocatorCandidate


@dataclass(slots=True)
class NavigationCandidate:
    """Represents a discovered navigation control/link and whether it is safe to crawl."""

    source_type: str
    label: str | None
    target_url: str
    normalised_url: str
    locator_candidates: list[LocatorCandidate]
    followable: bool
    skip_reason: str | None
    requires_approval: bool


class NavigationAnalyzer:
    """Identifies safe authorised internal navigation targets while blocking destructive/external links."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def analyze(
        self,
        snapshot: ExtractedPageSnapshot,
        *,
        base_origin_url: str,
    ) -> list[NavigationCandidate]:
        """Classify extracted links and menu items into followable vs skipped/approval-gated targets."""
        candidates: list[NavigationCandidate] = []
        seen_pairs: set[tuple[str, str]] = set()

        for item in snapshot.raw_nav_items:
            raw_href = str(item.get("href") or "").strip()
            if not raw_href or raw_href.startswith("#") and not raw_href.startswith("#/"):
                continue

            lower_href = raw_href.lower()
            if lower_href.startswith(("javascript:", "mailto:", "tel:", "data:")):
                continue

            resolved_url = urljoin(snapshot.url, raw_href)
            clean_url = sanitise_url(resolved_url)
            norm_url = normalise_url(resolved_url)
            source_type = str(item.get("source_type") or "anchor")
            label = redact_sensitive_text(item.get("label")) or None
            has_download = bool(item.get("has_download_attr", False))

            dedup_key = (norm_url, source_type)
            if dedup_key in seen_pairs:
                continue
            seen_pairs.add(dedup_key)

            locators = build_locator_candidates(
                {
                    "test_id": item.get("test_id"),
                    "role": item.get("role") or "link",
                    "accessible_name": label,
                    "text": label,
                    "category": "link",
                    "stable_css": item.get("stable_css"),
                }
            )

            if is_download_target(resolved_url, has_download_attr=has_download):
                candidates.append(
                    NavigationCandidate(
                        source_type=source_type,
                        label=label,
                        target_url=clean_url,
                        normalised_url=norm_url,
                        locator_candidates=locators,
                        followable=False,
                        skip_reason="skipped_download",
                        requires_approval=False,
                    )
                )
                continue

            if is_destructive_action(label, resolved_url):
                candidates.append(
                    NavigationCandidate(
                        source_type=source_type,
                        label=label,
                        target_url=clean_url,
                        normalised_url=norm_url,
                        locator_candidates=locators,
                        followable=False,
                        skip_reason="skipped_destructive",
                        requires_approval=True,
                    )
                )
                continue

            if not self.settings.DISCOVERY_ALLOW_EXTERNAL_LINKS and not is_same_origin(
                resolved_url, base_origin_url
            ):
                candidates.append(
                    NavigationCandidate(
                        source_type=source_type,
                        label=label,
                        target_url=clean_url,
                        normalised_url=norm_url,
                        locator_candidates=locators,
                        followable=False,
                        skip_reason="skipped_external",
                        requires_approval=False,
                    )
                )
                continue

            candidates.append(
                NavigationCandidate(
                    source_type=source_type,
                    label=label,
                    target_url=clean_url,
                    normalised_url=norm_url,
                    locator_candidates=locators,
                    followable=True,
                    skip_reason=None,
                    requires_approval=False,
                )
            )

        return candidates
