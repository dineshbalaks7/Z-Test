"""Bounded Breadth-First Search (BFS) website crawler using Module 2 Playwright engine."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
import time
import uuid

from app.browser.engine import BrowserEngine
from app.core.config import Settings
from app.core.exceptions import BrowserUnavailableError, TargetNotAuthorisedError
from app.core.security import sanitise_url, validate_target_url_async
from app.discovery.classifier import PageClassifier
from app.discovery.dom_extractor import DomIntelligenceExtractor, ExtractedPageSnapshot
from app.discovery.fingerprinter import PageFingerprinter
from app.discovery.form_analyzer import FormAnalyzer
from app.discovery.navigation_analyzer import NavigationAnalyzer, NavigationCandidate
from app.discovery.url_utils import extract_origin, is_same_origin, normalise_url
from app.schemas.discovery import (
    DiscoveredFormSchema,
    DiscoveredPageSummary,
    DiscoveryStatus,
    NavigationEdgeSchema,
)
from app.utils.datetime import utc_now

logger = logging.getLogger("ztest.discovery.crawler")


@dataclass(slots=True)
class CrawlPageRecord:
    """In-memory captured result for a single crawled page."""

    page_summary: DiscoveredPageSummary
    snapshot: ExtractedPageSnapshot
    forms: list[DiscoveredFormSchema]
    nav_candidates: list[NavigationCandidate]
    http_status: int | None
    auth_required: bool
    duplicate_of_page_id: str | None
    structure_hash: str


@dataclass(slots=True)
class CrawlProgressUpdate:
    """Incremental crawl telemetry sent to persistence/progress callbacks."""

    pages_discovered: int
    pages_visited: int
    pages_failed: int
    current_depth: int
    current_url: str | None
    warnings: list[str]
    limitations: list[str]


@dataclass(slots=True)
class CrawlOutcome:
    """Complete result returned by BoundedBFSCrawler."""

    status: DiscoveryStatus
    pages: list[CrawlPageRecord] = field(default_factory=list)
    edges: list[NavigationEdgeSchema] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    error_message: str | None = None
    elapsed_seconds: float = 0.0


@dataclass(slots=True)
class _QueueItem:
    url: str
    normalised_url: str
    depth: int
    source_page_id: str | None
    nav_candidate: NavigationCandidate | None = None


class BoundedBFSCrawler:
    """Explores authorised internal web pages via bounded BFS without form submission."""

    def __init__(self, browser_engine: BrowserEngine, settings: Settings) -> None:
        self.browser_engine = browser_engine
        self.settings = settings
        self.dom_extractor = DomIntelligenceExtractor(settings)
        self.form_analyzer = FormAnalyzer()
        self.nav_analyzer = NavigationAnalyzer(settings)
        self.fingerprinter = PageFingerprinter()
        self.classifier = PageClassifier()

    async def crawl(
        self,
        *,
        target_url: str,
        max_pages: int,
        max_depth: int,
        max_duration_seconds: int,
        cancel_event: asyncio.Event,
        on_page_captured: Callable[[CrawlPageRecord, CrawlProgressUpdate], Awaitable[None]] | None = None,
        on_progress: Callable[[CrawlProgressUpdate], Awaitable[None]] | None = None,
    ) -> CrawlOutcome:
        """Execute bounded BFS crawl and return collected pages, edges, and coverage limits."""
        start_monotonic = time.monotonic()
        warnings: list[str] = []
        limitations: list[str] = []

        if self.settings.DISCOVERY_ALLOW_FORM_SUBMISSION:
            warnings.append(
                "DISCOVERY_ALLOW_FORM_SUBMISSION is enabled in config, but Module 3 strictly prohibits form submission during discovery."
            )

        validated_start = await validate_target_url_async(target_url, self.settings)
        base_origin = extract_origin(validated_start)
        start_norm = normalise_url(validated_start)

        queue: deque[_QueueItem] = deque(
            [_QueueItem(url=validated_start, normalised_url=start_norm, depth=0, source_page_id=None)]
        )
        enqueued_or_visited: set[str] = {start_norm}
        visited_pages_by_norm: dict[str, str] = {}
        seen_structures: dict[str, str] = {}

        pages: list[CrawlPageRecord] = []
        edges: list[NavigationEdgeSchema] = []
        pages_failed = 0
        truncated = False
        session = await self.browser_engine.session_manager.create_session(
            owner_id=f"discovery_{uuid.uuid4().hex[:8]}"
        )

        try:
            while queue:
                if cancel_event.is_set():
                    warnings.append("Discovery run was cancelled by user request.")
                    limitations.append("Incomplete coverage due to run cancellation.")
                    break

                elapsed = time.monotonic() - start_monotonic
                if elapsed >= max_duration_seconds:
                    truncated = True
                    limitations.append(
                        f"Stopped after reaching max discovery duration ({max_duration_seconds}s)."
                    )
                    break

                if len(pages) >= max_pages:
                    truncated = True
                    limitations.append(
                        f"Stopped after reaching max page count ({max_pages})."
                    )
                    break

                item = queue.popleft()

                # Ensure BrowserSession is still healthy; attempt one safe browser restart if crashed.
                if not self.browser_engine.browser_manager.is_healthy():
                    warnings.append("Browser crashed during crawl; attempting safe restart.")
                    try:
                        await self.browser_engine.browser_manager.restart()
                        await self.browser_engine.session_manager.close_session(
                            session.session_id, owner_id=session.owner_id
                        )
                        session = await self.browser_engine.session_manager.create_session(
                            owner_id=session.owner_id
                        )
                    except Exception as exc:
                        limitations.append("Discovery stopped after browser crash could not recover.")
                        return CrawlOutcome(
                            status="partially_completed" if pages else "failed",
                            pages=pages,
                            edges=edges,
                            warnings=warnings,
                            limitations=limitations,
                            error_message=f"Browser unavailable: {exc}",
                            elapsed_seconds=round(time.monotonic() - start_monotonic, 2),
                        )

                if on_progress:
                    await on_progress(
                        CrawlProgressUpdate(
                            pages_discovered=len(enqueued_or_visited),
                            pages_visited=len(pages),
                            pages_failed=pages_failed,
                            current_depth=item.depth,
                            current_url=sanitise_url(item.url),
                            warnings=list(warnings),
                            limitations=list(limitations),
                        )
                    )

                # Re-validate destination right before navigation (handles external/SSRF checks)
                try:
                    if not self.settings.DISCOVERY_ALLOW_EXTERNAL_LINKS and not is_same_origin(
                        item.url, base_origin
                    ):
                        if item.source_page_id and item.nav_candidate:
                            edges.append(
                                self._edge_from_candidate(
                                    item.source_page_id,
                                    None,
                                    item.nav_candidate,
                                    "skipped_external",
                                )
                            )
                        continue
                    await validate_target_url_async(item.url, self.settings)
                except TargetNotAuthorisedError as exc:
                    pages_failed += 1
                    warnings.append(f"Blocked unauthorised URL '{sanitise_url(item.url)}': {exc.message}")
                    if item.source_page_id and item.nav_candidate:
                        edges.append(
                            self._edge_from_candidate(
                                item.source_page_id,
                                None,
                                item.nav_candidate,
                                "failed",
                            )
                        )
                    continue

                nav_result = await self.browser_engine.actions.navigate(
                    session, item.url, wait_until="domcontentloaded"
                )
                if nav_result.status != "success":
                    pages_failed += 1
                    err_msg = nav_result.error_message or nav_result.error_code or "Navigation failed"
                    warnings.append(f"Failed to load '{sanitise_url(item.url)}': {err_msg}")
                    if item.source_page_id and item.nav_candidate:
                        edges.append(
                            self._edge_from_candidate(
                                item.source_page_id,
                                None,
                                item.nav_candidate,
                                "failed",
                            )
                        )
                    continue

                # Short non-blocking settle for SPA/dynamic rendering without brittle long waits
                await asyncio.sleep(0.05)

                final_url = session.page.url
                final_norm = normalise_url(final_url)
                if not self.settings.DISCOVERY_ALLOW_EXTERNAL_LINKS and not is_same_origin(
                    final_url, base_origin
                ):
                    warnings.append(
                        f"Redirected to external origin '{sanitise_url(final_url)}'; skipping page."
                    )
                    limitations.append("Skipped external redirect target outside application origin.")
                    continue

                # If redirect landed on an already-visited URL, link the edge and skip re-extracting
                if final_norm in visited_pages_by_norm and item.depth > 0:
                    existing_page_id = visited_pages_by_norm[final_norm]
                    if item.source_page_id and item.nav_candidate:
                        edges.append(
                            self._edge_from_candidate(
                                item.source_page_id,
                                existing_page_id,
                                item.nav_candidate,
                                "followed",
                            )
                        )
                    continue

                http_status = nav_result.data.get("status_code")
                try:
                    snapshot = await self.dom_extractor.extract(session.page)
                except BrowserUnavailableError:
                    pages_failed += 1
                    warnings.append(f"Browser disconnected while analyzing '{sanitise_url(final_url)}'.")
                    continue
                except Exception as exc:
                    pages_failed += 1
                    warnings.append(f"DOM extraction failed on '{sanitise_url(final_url)}': {exc}")
                    continue

                forms = self.form_analyzer.analyze(snapshot)
                nav_candidates = self.nav_analyzer.analyze(snapshot, base_origin_url=base_origin)
                fp = self.fingerprinter.compute(snapshot, forms)
                classification = self.classifier.classify(snapshot, forms, http_status=http_status)

                auth_required = bool(
                    http_status in {401, 403}
                    or (classification.category == "login" and final_norm != start_norm)
                )
                if auth_required:
                    limitations.append(
                        f"Authentication required at '{sanitise_url(final_url)}'; protected routes were not bypassed."
                    )

                duplicate_of_page_id = seen_structures.get(fp.structure_hash)
                page_id = uuid.uuid4().hex
                if duplicate_of_page_id is None:
                    seen_structures[fp.structure_hash] = page_id
                else:
                    warnings.append(
                        f"Page '{final_norm}' shares layout fingerprint with page '{duplicate_of_page_id}'; skipping redundant link expansion (layout equivalence does not guarantee identical business behaviour)."
                    )

                visited_pages_by_norm[final_norm] = page_id
                visited_pages_by_norm[item.normalised_url] = page_id

                page_summary = DiscoveredPageSummary(
                    id=page_id,
                    url=snapshot.url,
                    normalised_url=final_norm,
                    title=snapshot.title,
                    depth=item.depth,
                    http_status=http_status,
                    fingerprint=fp.fingerprint,
                    duplicate_of_page_id=duplicate_of_page_id,
                    category=classification.category,
                    classification_confidence=classification.heuristic_confidence,
                    classification_evidence=classification.evidence,
                    headings=snapshot.headings,
                    auth_required=auth_required,
                    discovered_at=utc_now(),
                )

                record = CrawlPageRecord(
                    page_summary=page_summary,
                    snapshot=snapshot,
                    forms=forms,
                    nav_candidates=nav_candidates,
                    http_status=http_status,
                    auth_required=auth_required,
                    duplicate_of_page_id=duplicate_of_page_id,
                    structure_hash=fp.structure_hash,
                )
                pages.append(record)

                if item.source_page_id and item.nav_candidate:
                    edges.append(
                        self._edge_from_candidate(
                            item.source_page_id,
                            page_id,
                            item.nav_candidate,
                            "followed",
                        )
                    )

                # Enqueue followable links if not duplicate structure and within max_depth
                for candidate in nav_candidates:
                    if not candidate.followable:
                        edges.append(
                            self._edge_from_candidate(
                                page_id,
                                None,
                                candidate,
                                candidate.skip_reason or "requires_approval",
                            )
                        )
                        continue

                    if candidate.normalised_url in visited_pages_by_norm:
                        edges.append(
                            self._edge_from_candidate(
                                page_id,
                                visited_pages_by_norm[candidate.normalised_url],
                                candidate,
                                "followed",
                            )
                        )
                        continue

                    if duplicate_of_page_id is not None:
                        edges.append(
                            self._edge_from_candidate(
                                page_id,
                                None,
                                candidate,
                                "skipped_duplicate",
                            )
                        )
                        continue

                    if item.depth >= max_depth:
                        truncated = True
                        edges.append(
                            self._edge_from_candidate(
                                page_id,
                                None,
                                candidate,
                                "queued_skipped_limit",
                            )
                        )
                        continue

                    if candidate.normalised_url not in enqueued_or_visited:
                        enqueued_or_visited.add(candidate.normalised_url)
                        queue.append(
                            _QueueItem(
                                url=candidate.target_url,
                                normalised_url=candidate.normalised_url,
                                depth=item.depth + 1,
                                source_page_id=page_id,
                                nav_candidate=candidate,
                            )
                        )

                if on_page_captured:
                    await on_page_captured(
                        record,
                        CrawlProgressUpdate(
                            pages_discovered=len(enqueued_or_visited),
                            pages_visited=len(pages),
                            pages_failed=pages_failed,
                            current_depth=item.depth,
                            current_url=snapshot.url,
                            warnings=list(warnings),
                            limitations=list(limitations),
                        ),
                    )

            if truncated and any(e.status == "queued_skipped_limit" for e in edges):
                msg = f"Links beyond max crawl depth ({max_depth}) were not followed."
                if msg not in limitations:
                    limitations.append(msg)

            final_status: DiscoveryStatus
            if cancel_event.is_set():
                final_status = "cancelled"
            elif not pages and pages_failed > 0:
                final_status = "failed"
            elif truncated or pages_failed > 0:
                final_status = "partially_completed"
            else:
                final_status = "completed"

            return CrawlOutcome(
                status=final_status,
                pages=pages,
                edges=edges,
                warnings=list(dict.fromkeys(warnings)),
                limitations=list(dict.fromkeys(limitations)),
                elapsed_seconds=round(time.monotonic() - start_monotonic, 2),
            )
        finally:
            try:
                await self.browser_engine.session_manager.close_session(
                    session.session_id, owner_id=session.owner_id
                )
            except Exception as exc:
                logger.debug("Ignored session close error after crawl", extra={"error": str(exc)})

    @staticmethod
    def _edge_from_candidate(
        source_page_id: str,
        target_page_id: str | None,
        candidate: NavigationCandidate,
        status: str,
    ) -> NavigationEdgeSchema:
        return NavigationEdgeSchema(
            source_page_id=source_page_id,
            target_page_id=target_page_id,
            target_url=candidate.target_url,
            normalised_target_url=candidate.normalised_url,
            source_type=candidate.source_type,
            label=candidate.label,
            locator_candidates=candidate.locator_candidates,
            status=status,
            requires_approval=candidate.requires_approval,
        )
