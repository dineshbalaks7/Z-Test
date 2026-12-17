"""Discovery orchestration service coordinating bounded background runs and SQLite persistence."""

import asyncio
from dataclasses import dataclass
import logging

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.browser.engine import BrowserEngine
from app.core.config import Settings
from app.core.exceptions import NotFoundError, ValidationError
from app.core.security import sanitise_url, validate_target_url_async
from app.database.session import SessionLocal
from app.discovery.crawler import BoundedBFSCrawler, CrawlPageRecord, CrawlProgressUpdate
from app.discovery.map_builder import (
    ApplicationMapBuilder,
    edge_model_to_schema,
    form_model_to_schema,
    page_model_to_detail,
    page_model_to_summary,
    workflow_model_to_schema,
)
from app.discovery.url_utils import extract_origin, normalise_url
from app.discovery.workflow_detector import PageAnalysisBundle, WorkflowDetector
from app.models.application import Application
from app.models.discovery import (
    DiscoveredElement,
    DiscoveredForm,
    DiscoveredPage,
    DiscoveryRun,
    NavigationEdge,
    PotentialWorkflow,
)
from app.repositories.application_repository import ApplicationRepository
from app.repositories.discovery_repository import DiscoveryRepository
from app.schemas.discovery import (
    ApplicationMapSchema,
    DiscoveredFormSchema,
    DiscoveredPageDetail,
    DiscoveredPageSummary,
    DiscoveryProgressSchema,
    DiscoveryRunSummary,
    PotentialWorkflowSchema,
    StartDiscoveryRequest,
)
from app.utils.datetime import utc_now

logger = logging.getLogger("ztest.services.discovery")


@dataclass(slots=True)
class _ActiveRunHandle:
    task: asyncio.Task[None]
    cancel_event: asyncio.Event


class DiscoveryCoordinator:
    """Tracks background discovery tasks, supports cancellation, and recovers stale runs."""

    def __init__(self, browser_engine: BrowserEngine, settings: Settings) -> None:
        self.browser_engine = browser_engine
        self.settings = settings
        self._active_runs: dict[str, _ActiveRunHandle] = {}

    def recover_on_startup(self) -> int:
        """Mark any leftover pending/running runs from a prior process crash as recovered."""
        with SessionLocal() as db:
            inspector = inspect(db.get_bind())
            if not inspector.has_table("discovery_runs"):
                return 0
            repo = DiscoveryRepository(db)
            recovered = repo.mark_stale_active_runs_recovered()
            db.commit()
            if recovered:
                logger.warning(
                    "Recovered interrupted discovery runs on startup",
                    extra={"recovered_count": recovered},
                )
            return recovered

    def start_background_run(
        self,
        *,
        run_id: str,
        target_url: str,
        max_pages: int,
        max_depth: int,
        max_duration_seconds: int,
    ) -> None:
        """Spawn a bounded background asyncio task for a persisted DiscoveryRun."""
        cancel_event = asyncio.Event()
        task = asyncio.create_task(
            self._execute_run(
                run_id=run_id,
                target_url=target_url,
                max_pages=max_pages,
                max_depth=max_depth,
                max_duration_seconds=max_duration_seconds,
                cancel_event=cancel_event,
            ),
            name=f"ztest-discovery-{run_id[:8]}",
        )
        self._active_runs[run_id] = _ActiveRunHandle(task=task, cancel_event=cancel_event)
        task.add_done_callback(lambda _t: self._active_runs.pop(run_id, None))

    def request_cancel(self, run_id: str) -> bool:
        """Signal an active background discovery run to stop cleanly."""
        handle = self._active_runs.get(run_id)
        if handle is None:
            return False
        handle.cancel_event.set()
        return True

    async def await_run(self, run_id: str) -> None:
        """Await completion of an active background discovery task (useful in tests)."""
        handle = self._active_runs.get(run_id)
        if handle is not None:
            await handle.task

    async def shutdown(self) -> None:
        """Cancel and await all active discovery tasks during application shutdown."""
        handles = list(self._active_runs.values())
        for handle in handles:
            handle.cancel_event.set()
        for handle in handles:
            try:
                await handle.task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug("Ignored discovery task shutdown error", extra={"error": str(exc)})
        self._active_runs.clear()

    async def _execute_run(
        self,
        *,
        run_id: str,
        target_url: str,
        max_pages: int,
        max_depth: int,
        max_duration_seconds: int,
        cancel_event: asyncio.Event,
    ) -> None:
        crawler = BoundedBFSCrawler(self.browser_engine, self.settings)
        workflow_detector = WorkflowDetector()
        bundles: list[PageAnalysisBundle] = []

        with SessionLocal() as db:
            run = db.get(DiscoveryRun, run_id)
            if run is None:
                return
            run.status = "running"
            run.started_at = utc_now()
            db.commit()

        async def _on_progress(progress: CrawlProgressUpdate) -> None:
            with SessionLocal() as db:
                run = db.get(DiscoveryRun, run_id)
                if run is None:
                    return
                run.pages_discovered = progress.pages_discovered
                run.pages_visited = progress.pages_visited
                run.pages_failed = progress.pages_failed
                run.current_depth = progress.current_depth
                run.current_url = progress.current_url
                run.warnings_json = progress.warnings
                run.limitations_json = progress.limitations
                db.commit()

        async def _on_page_captured(
            record: CrawlPageRecord, progress: CrawlProgressUpdate
        ) -> None:
            with SessionLocal() as db:
                run = db.get(DiscoveryRun, run_id)
                if run is None:
                    return

                page_row = DiscoveredPage(
                    id=record.page_summary.id,
                    discovery_run_id=run_id,
                    url=record.page_summary.url,
                    normalised_url=record.page_summary.normalised_url,
                    title=record.page_summary.title,
                    depth=record.page_summary.depth,
                    http_status=record.http_status,
                    fingerprint=record.page_summary.fingerprint,
                    duplicate_of_page_id=record.duplicate_of_page_id,
                    category=record.page_summary.category,
                    classification_confidence=record.page_summary.classification_confidence,
                    classification_evidence_json=record.page_summary.classification_evidence,
                    headings_json=[h.model_dump() for h in record.snapshot.headings],
                    visible_text_excerpt=record.snapshot.visible_text_excerpt,
                    navigation_items_json=[
                        {
                            "source_type": c.source_type,
                            "label": c.label,
                            "target_url": c.target_url,
                            "requires_approval": c.requires_approval,
                        }
                        for c in record.nav_candidates[:80]
                    ],
                    tables_json=[t.model_dump() for t in record.snapshot.tables],
                    dialogs_json=[d.model_dump() for d in record.snapshot.dialogs],
                    validation_messages_json=record.snapshot.validation_messages,
                    auth_required=record.auth_required,
                    discovered_at=record.page_summary.discovered_at,
                )
                db.add(page_row)

                persisted_elements = []
                for el in record.snapshot.elements:
                    el_row = DiscoveredElement(
                        discovery_run_id=run_id,
                        page_id=page_row.id,
                        element_key=el.element_key,
                        category=el.category,
                        tag=el.tag,
                        role=el.role,
                        accessible_name=el.accessible_name,
                        label=el.label,
                        placeholder=el.placeholder,
                        test_id=el.test_id,
                        input_type=el.input_type,
                        required=el.required,
                        disabled=el.disabled,
                        sensitive=el.sensitive,
                        validation_rules_json=el.validation_rules,
                        locator_candidates_json=[c.model_dump() for c in el.locator_candidates],
                        is_destructive_candidate=el.is_destructive_candidate,
                        requires_approval=el.requires_approval,
                    )
                    db.add(el_row)
                    el_copy = el.model_copy(update={"id": el_row.id, "page_id": page_row.id})
                    persisted_elements.append(el_copy)

                persisted_forms: list[DiscoveredFormSchema] = []
                for form in record.forms:
                    form_row = DiscoveredForm(
                        discovery_run_id=run_id,
                        page_id=page_row.id,
                        form_identifier=form.form_identifier,
                        name=form.name,
                        inferred_purpose=form.inferred_purpose,
                        is_native_form=form.is_native_form,
                        fields_json=[f.model_dump() for f in form.fields],
                        submit_controls_json=form.submit_controls,
                        cancel_controls_json=form.cancel_controls,
                        validation_messages_json=form.validation_messages,
                    )
                    db.add(form_row)
                    persisted_forms.append(
                        form.model_copy(update={"id": form_row.id, "page_id": page_row.id})
                    )

                run.pages_discovered = progress.pages_discovered
                run.pages_visited = progress.pages_visited
                run.pages_failed = progress.pages_failed
                run.current_depth = progress.current_depth
                run.current_url = progress.current_url
                run.warnings_json = progress.warnings
                run.limitations_json = progress.limitations
                db.commit()

                bundles.append(
                    PageAnalysisBundle(
                        page=record.page_summary,
                        elements=persisted_elements,
                        forms=persisted_forms,
                    )
                )

        try:
            outcome = await crawler.crawl(
                target_url=target_url,
                max_pages=max_pages,
                max_depth=max_depth,
                max_duration_seconds=max_duration_seconds,
                cancel_event=cancel_event,
                on_page_captured=_on_page_captured,
                on_progress=_on_progress,
            )

            workflows = workflow_detector.detect(bundles, outcome.edges)

            with SessionLocal() as db:
                run = db.get(DiscoveryRun, run_id)
                if run is None:
                    return

                for edge in outcome.edges:
                    db.add(
                        NavigationEdge(
                            discovery_run_id=run_id,
                            source_page_id=edge.source_page_id,
                            target_page_id=edge.target_page_id,
                            target_url=edge.target_url,
                            normalised_target_url=edge.normalised_target_url,
                            source_type=edge.source_type,
                            label=edge.label,
                            locator_candidates_json=[
                                c.model_dump() for c in edge.locator_candidates
                            ],
                            status=edge.status,
                            requires_approval=edge.requires_approval,
                        )
                    )

                for wf in workflows:
                    db.add(
                        PotentialWorkflow(
                            discovery_run_id=run_id,
                            workflow_key=wf.workflow_key,
                            name=wf.name,
                            workflow_type=wf.workflow_type,
                            related_page_ids_json=wf.related_page_ids,
                            relevant_elements_json=wf.relevant_elements,
                            observed_evidence_json=wf.observed_evidence,
                            inferred_steps_json=wf.inferred_steps,
                            confidence_level=wf.confidence_level,
                            confidence_score=wf.confidence_score,
                            requires_approval=wf.requires_approval,
                            potential_side_effects_json=wf.potential_side_effects,
                        )
                    )

                total_elements = sum(len(b.elements) for b in bundles)
                total_forms = sum(len(b.forms) for b in bundles)
                run.status = outcome.status
                run.warnings_json = outcome.warnings
                run.limitations_json = outcome.limitations
                run.error_message = outcome.error_message
                run.completed_at = utc_now()
                run.stats_json = {
                    "pages_visited": len(outcome.pages),
                    "total_elements": total_elements,
                    "total_forms": total_forms,
                    "total_navigation_edges": len(outcome.edges),
                    "total_workflows": len(workflows),
                    "duplicate_pages": sum(
                        1 for p in outcome.pages if p.duplicate_of_page_id is not None
                    ),
                    "elapsed_seconds": outcome.elapsed_seconds,
                }
                db.commit()

                logger.info(
                    "Discovery run finished",
                    extra={
                        "run_id": run_id,
                        "status": outcome.status,
                        "pages_visited": len(outcome.pages),
                        "elapsed_seconds": outcome.elapsed_seconds,
                    },
                )
        except Exception as exc:
            logger.exception("Discovery background task failed", extra={"run_id": run_id})
            with SessionLocal() as db:
                run = db.get(DiscoveryRun, run_id)
                if run is not None:
                    run.status = "partially_completed" if run.pages_visited > 0 else "failed"
                    run.error_message = str(exc)
                    run.completed_at = utc_now()
                    db.commit()


class DiscoveryService:
    """Application service handling discovery lifecycle, queries, and cancellation."""

    def __init__(
        self,
        *,
        db: Session,
        coordinator: DiscoveryCoordinator,
        settings: Settings,
    ) -> None:
        self.db = db
        self.coordinator = coordinator
        self.settings = settings
        self.app_repo = ApplicationRepository(db)
        self.discovery_repo = DiscoveryRepository(db)
        self.map_builder = ApplicationMapBuilder()

    async def start_discovery(self, payload: StartDiscoveryRequest) -> DiscoveryRunSummary:
        """Validate target URL, persist Application & DiscoveryRun, and start background crawl."""
        validated_url = await validate_target_url_async(payload.target_url, self.settings)
        clean_url = sanitise_url(validated_url)
        norm_base = normalise_url(validated_url)
        origin = extract_origin(validated_url)

        max_pages = min(
            payload.max_pages or self.settings.DISCOVERY_MAX_PAGES,
            self.settings.DISCOVERY_MAX_PAGES,
        )
        max_depth = min(
            payload.max_depth if payload.max_depth is not None else self.settings.DISCOVERY_MAX_DEPTH,
            self.settings.DISCOVERY_MAX_DEPTH,
        )
        max_duration = min(
            payload.max_duration_seconds or self.settings.DISCOVERY_MAX_DURATION_SECONDS,
            self.settings.DISCOVERY_MAX_DURATION_SECONDS,
        )

        app_name = (payload.application_name or "").strip() or origin
        app_record = self.app_repo.get_or_create(
            name=app_name,
            base_url=norm_base,
            origin=origin,
            description=payload.description,
        )

        run = DiscoveryRun(
            application_id=app_record.id,
            status="pending",
            target_url=clean_url,
            max_pages=max_pages,
            max_depth=max_depth,
            max_duration_seconds=max_duration,
        )
        self.db.add(run)
        self.db.commit()
        self.db.refresh(run)

        self.coordinator.start_background_run(
            run_id=run.id,
            target_url=validated_url,
            max_pages=max_pages,
            max_depth=max_depth,
            max_duration_seconds=max_duration,
        )
        return self._to_run_summary(run)

    def get_run(self, run_id: str) -> DiscoveryRunSummary:
        """Retrieve a discovery run summary."""
        run = self.discovery_repo.get_by_id(run_id)
        if run is None:
            raise NotFoundError(f"Discovery run '{run_id}' was not found.")
        return self._to_run_summary(run)

    def list_runs(
        self,
        *,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[DiscoveryRunSummary]:
        """List previous discovery runs."""
        runs = self.discovery_repo.list_runs(
            application_id=application_id,
            status=status,
            limit=limit,
            offset=offset,
        )
        return [self._to_run_summary(r) for r in runs]

    def get_progress(self, run_id: str) -> DiscoveryProgressSchema:
        """Retrieve structured live progress for a discovery run."""
        run = self.discovery_repo.get_by_id(run_id)
        if run is None:
            raise NotFoundError(f"Discovery run '{run_id}' was not found.")

        elapsed = 0.0
        if run.started_at is not None:
            end_time = run.completed_at or utc_now()
            started = run.started_at
            if started.tzinfo is None:
                end_time = end_time.replace(tzinfo=None)
            elapsed = round(max(0.0, (end_time - started).total_seconds()), 2)

        return DiscoveryProgressSchema(
            run_id=run.id,
            status=run.status,  # type: ignore[arg-type]
            pages_discovered=run.pages_discovered,
            pages_visited=run.pages_visited,
            pages_failed=run.pages_failed,
            current_depth=run.current_depth,
            current_url=run.current_url,
            max_pages=run.max_pages,
            max_depth=run.max_depth,
            max_duration_seconds=run.max_duration_seconds,
            elapsed_seconds=elapsed,
            warnings=list(run.warnings_json or []),
        )

    def get_application_map(
        self,
        run_id: str,
        *,
        page_id: str | None = None,
        form_id: str | None = None,
        workflow_id: str | None = None,
        category: str | None = None,
    ) -> ApplicationMapSchema:
        """Retrieve a compact or filtered ApplicationMap for the discovery run."""
        run = self.discovery_repo.get_by_id(run_id)
        if run is None:
            raise NotFoundError(f"Discovery run '{run_id}' was not found.")
        app = self.app_repo.get_by_id(run.application_id)
        if app is None:
            raise NotFoundError(f"Application '{run.application_id}' was not found.")
        return self.map_builder.build(
            repo=self.discovery_repo,
            application=app,
            run=run,
            page_id=page_id,
            form_id=form_id,
            workflow_id=workflow_id,
            category=category,
        )

    def list_pages(
        self,
        run_id: str,
        *,
        category: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[DiscoveredPageSummary]:
        """List discovered pages for a run."""
        self._require_run(run_id)
        pages = self.discovery_repo.list_pages(
            run_id, category=category, limit=limit, offset=offset
        )
        return [page_model_to_summary(p) for p in pages]

    def get_page_detail(self, run_id: str, page_id: str) -> DiscoveredPageDetail:
        """Retrieve full structured details for a single discovered page."""
        self._require_run(run_id)
        page = self.discovery_repo.get_page(run_id, page_id)
        if page is None:
            raise NotFoundError(f"Page '{page_id}' was not found in discovery run '{run_id}'.")
        elements = list(self.discovery_repo.list_elements(run_id, page_id=page_id))
        forms = list(self.discovery_repo.list_forms(run_id, page_id=page_id))
        edges = list(self.discovery_repo.list_edges(run_id, source_page_id=page_id))
        return page_model_to_detail(page, elements, forms, edges)

    def list_forms(
        self,
        run_id: str,
        *,
        page_id: str | None = None,
        purpose: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[DiscoveredFormSchema]:
        """List discovered forms for a run."""
        self._require_run(run_id)
        forms = self.discovery_repo.list_forms(
            run_id, page_id=page_id, purpose=purpose, limit=limit, offset=offset
        )
        return [form_model_to_schema(f) for f in forms]

    def list_workflows(
        self,
        run_id: str,
        *,
        workflow_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[PotentialWorkflowSchema]:
        """List potential workflows for a run."""
        self._require_run(run_id)
        workflows = self.discovery_repo.list_workflows(
            run_id, workflow_type=workflow_type, limit=limit, offset=offset
        )
        return [workflow_model_to_schema(w) for w in workflows]

    def cancel_run(self, run_id: str) -> DiscoveryRunSummary:
        """Request cancellation of a pending or running discovery run."""
        run = self.discovery_repo.get_by_id(run_id)
        if run is None:
            raise NotFoundError(f"Discovery run '{run_id}' was not found.")
        if run.status not in {"pending", "running"}:
            raise ValidationError(
                f"Cannot cancel discovery run in terminal status '{run.status}'."
            )

        signalled = self.coordinator.request_cancel(run_id)
        if not signalled:
            run.status = "cancelled"
            run.completed_at = utc_now()
            warnings = list(run.warnings_json or [])
            warnings.append("Discovery run was cancelled while not actively running.")
            run.warnings_json = warnings
            self.db.commit()
            self.db.refresh(run)
        return self._to_run_summary(run)

    def _require_run(self, run_id: str) -> DiscoveryRun:
        run = self.discovery_repo.get_by_id(run_id)
        if run is None:
            raise NotFoundError(f"Discovery run '{run_id}' was not found.")
        return run

    @staticmethod
    def _to_run_summary(run: DiscoveryRun) -> DiscoveryRunSummary:
        return DiscoveryRunSummary(
            id=run.id,
            application_id=run.application_id,
            status=run.status,  # type: ignore[arg-type]
            target_url=run.target_url,
            max_pages=run.max_pages,
            max_depth=run.max_depth,
            max_duration_seconds=run.max_duration_seconds,
            pages_discovered=run.pages_discovered,
            pages_visited=run.pages_visited,
            pages_failed=run.pages_failed,
            current_depth=run.current_depth,
            current_url=run.current_url,
            warnings=list(run.warnings_json or []),
            coverage_limitations=list(run.limitations_json or []),
            statistics=dict(run.stats_json or {}),
            error_message=run.error_message,
            started_at=run.started_at,
            completed_at=run.completed_at,
            created_at=run.created_at,
        )
