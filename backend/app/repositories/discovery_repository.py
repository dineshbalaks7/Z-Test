"""Repository for persisting and querying Module 3 discovery runs and artifacts."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.discovery import (
    DiscoveredElement,
    DiscoveredForm,
    DiscoveredPage,
    DiscoveryRun,
    NavigationEdge,
    PotentialWorkflow,
)
from app.repositories.base import BaseRepository
from app.utils.datetime import utc_now


class DiscoveryRepository(BaseRepository[DiscoveryRun]):
    """Data access methods for DiscoveryRun and related discovery entities."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, DiscoveryRun)

    def list_runs(
        self,
        *,
        application_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Sequence[DiscoveryRun]:
        """List discovery runs ordered newest first with optional filters."""
        stmt = select(DiscoveryRun).order_by(DiscoveryRun.created_at.desc())
        if application_id:
            stmt = stmt.where(DiscoveryRun.application_id == application_id)
        if status:
            stmt = stmt.where(DiscoveryRun.status == status)
        stmt = stmt.offset(offset).limit(limit)
        return self.session.scalars(stmt).all()

    def mark_stale_active_runs_recovered(self) -> int:
        """Mark any runs left pending/running after an unexpected restart as failed."""
        stmt = select(DiscoveryRun).where(DiscoveryRun.status.in_(["pending", "running"]))
        stale_runs = self.session.scalars(stmt).all()
        now = utc_now()
        for run in stale_runs:
            has_partial = run.pages_visited > 0
            run.status = "partially_completed" if has_partial else "failed"
            run.completed_at = now
            run.error_message = (
                "Discovery run interrupted by backend restart before completion."
            )
            warnings = list(run.warnings_json or [])
            warnings.append(
                "Run was interrupted by an unexpected server restart and recovered on startup."
            )
            run.warnings_json = warnings
            limitations = list(run.limitations_json or [])
            limitations.append("Incomplete coverage due to server restart during discovery.")
            run.limitations_json = limitations
        if stale_runs:
            self.session.flush()
        return len(stale_runs)

    def get_page(self, run_id: str, page_id: str) -> DiscoveredPage | None:
        """Fetch a single discovered page scoped to a discovery run."""
        stmt = select(DiscoveredPage).where(
            DiscoveredPage.discovery_run_id == run_id,
            DiscoveredPage.id == page_id,
        )
        return self.session.scalar(stmt)

    def list_pages(
        self,
        run_id: str,
        *,
        page_id: str | None = None,
        category: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[DiscoveredPage]:
        """List discovered pages for a run with optional filtering."""
        stmt = (
            select(DiscoveredPage)
            .where(DiscoveredPage.discovery_run_id == run_id)
            .order_by(DiscoveredPage.depth.asc(), DiscoveredPage.discovered_at.asc())
        )
        if page_id:
            stmt = stmt.where(DiscoveredPage.id == page_id)
        if category:
            stmt = stmt.where(DiscoveredPage.category == category)
        stmt = stmt.offset(offset).limit(limit)
        return self.session.scalars(stmt).all()

    def list_elements(
        self,
        run_id: str,
        *,
        page_id: str | None = None,
        category: str | None = None,
    ) -> Sequence[DiscoveredElement]:
        """List discovered interactive elements for a run or page."""
        stmt = select(DiscoveredElement).where(DiscoveredElement.discovery_run_id == run_id)
        if page_id:
            stmt = stmt.where(DiscoveredElement.page_id == page_id)
        if category:
            stmt = stmt.where(DiscoveredElement.category == category)
        return self.session.scalars(stmt).all()

    def list_forms(
        self,
        run_id: str,
        *,
        page_id: str | None = None,
        form_id: str | None = None,
        purpose: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[DiscoveredForm]:
        """List discovered forms for a run with optional page/form/purpose filters."""
        stmt = select(DiscoveredForm).where(DiscoveredForm.discovery_run_id == run_id)
        if page_id:
            stmt = stmt.where(DiscoveredForm.page_id == page_id)
        if form_id:
            stmt = stmt.where(DiscoveredForm.id == form_id)
        if purpose:
            stmt = stmt.where(DiscoveredForm.inferred_purpose == purpose)
        stmt = stmt.offset(offset).limit(limit)
        return self.session.scalars(stmt).all()

    def list_edges(
        self,
        run_id: str,
        *,
        source_page_id: str | None = None,
    ) -> Sequence[NavigationEdge]:
        """List navigation relationships discovered during a run."""
        stmt = select(NavigationEdge).where(NavigationEdge.discovery_run_id == run_id)
        if source_page_id:
            stmt = stmt.where(NavigationEdge.source_page_id == source_page_id)
        return self.session.scalars(stmt).all()

    def list_workflows(
        self,
        run_id: str,
        *,
        workflow_id: str | None = None,
        workflow_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[PotentialWorkflow]:
        """List potential workflows detected for a run with optional filters."""
        stmt = select(PotentialWorkflow).where(PotentialWorkflow.discovery_run_id == run_id)
        if workflow_id:
            stmt = stmt.where(PotentialWorkflow.id == workflow_id)
        if workflow_type:
            stmt = stmt.where(PotentialWorkflow.workflow_type == workflow_type)
        stmt = stmt.offset(offset).limit(limit)
        return self.session.scalars(stmt).all()
