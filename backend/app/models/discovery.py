"""SQLAlchemy ORM models for Module 3 website discovery and DOM intelligence."""

from datetime import datetime
from typing import TYPE_CHECKING, Any
import uuid

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.utils.datetime import utc_now

if TYPE_CHECKING:
    from app.models.application import Application


class DiscoveryRun(Base):
    """Tracks lifecycle, bounds, progress, and summary stats of a discovery run."""

    __tablename__ = "discovery_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    application_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    target_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    max_pages: Mapped[int] = mapped_column(Integer, nullable=False)
    max_depth: Mapped[int] = mapped_column(Integer, nullable=False)
    max_duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    pages_discovered: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages_visited: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    warnings_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    limitations_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    stats_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    application: Mapped["Application"] = relationship(back_populates="discovery_runs")
    pages: Mapped[list["DiscoveredPage"]] = relationship(
        back_populates="discovery_run",
        cascade="all, delete-orphan",
    )
    elements: Mapped[list["DiscoveredElement"]] = relationship(
        back_populates="discovery_run",
        cascade="all, delete-orphan",
    )
    forms: Mapped[list["DiscoveredForm"]] = relationship(
        back_populates="discovery_run",
        cascade="all, delete-orphan",
    )
    navigation_edges: Mapped[list["NavigationEdge"]] = relationship(
        back_populates="discovery_run",
        cascade="all, delete-orphan",
    )
    workflows: Mapped[list["PotentialWorkflow"]] = relationship(
        back_populates="discovery_run",
        cascade="all, delete-orphan",
    )


class DiscoveredPage(Base):
    """Stores compact structured intelligence for a single discovered page."""

    __tablename__ = "discovered_pages"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    discovery_run_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovery_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    normalised_url: Mapped[str] = mapped_column(String(2048), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    duplicate_of_page_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown", index=True)
    classification_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    classification_evidence_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    headings_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    visible_text_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    navigation_items_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    tables_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    dialogs_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    validation_messages_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    auth_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    discovery_run: Mapped["DiscoveryRun"] = relationship(back_populates="pages")
    elements: Mapped[list["DiscoveredElement"]] = relationship(
        back_populates="page",
        cascade="all, delete-orphan",
    )
    forms: Mapped[list["DiscoveredForm"]] = relationship(
        back_populates="page",
        cascade="all, delete-orphan",
    )


class DiscoveredElement(Base):
    """Stores an extracted interactive DOM element and ranked stable locator candidates."""

    __tablename__ = "discovered_elements"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    discovery_run_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovery_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    page_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovered_pages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    element_key: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tag: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    accessible_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    label: Mapped[str | None] = mapped_column(String(512), nullable=True)
    placeholder: Mapped[str | None] = mapped_column(String(512), nullable=True)
    test_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    input_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    validation_rules_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    locator_candidates_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    is_destructive_candidate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    discovery_run: Mapped["DiscoveryRun"] = relationship(back_populates="elements")
    page: Mapped["DiscoveredPage"] = relationship(back_populates="elements")


class DiscoveredForm(Base):
    """Stores a native HTML or JS-driven form with observed and inferred field constraints."""

    __tablename__ = "discovered_forms"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    discovery_run_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovery_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    page_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovered_pages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    form_identifier: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    inferred_purpose: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    is_native_form: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    fields_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    submit_controls_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    cancel_controls_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    validation_messages_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    discovery_run: Mapped["DiscoveryRun"] = relationship(back_populates="forms")
    page: Mapped["DiscoveredPage"] = relationship(back_populates="forms")


class NavigationEdge(Base):
    """Represents a discovered navigation relationship or blocked/skipped navigation candidate."""

    __tablename__ = "navigation_edges"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    discovery_run_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovery_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_page_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovered_pages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_page_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("discovered_pages.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    target_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    normalised_target_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    source_type: Mapped[str] = mapped_column(String(64), nullable=False, default="anchor")
    label: Mapped[str | None] = mapped_column(String(256), nullable=True)
    locator_candidates_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="followed")
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    discovery_run: Mapped["DiscoveryRun"] = relationship(back_populates="navigation_edges")


class PotentialWorkflow(Base):
    """Stores an inferred, unverified candidate user workflow identified during discovery."""

    __tablename__ = "potential_workflows"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    discovery_run_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("discovery_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workflow_key: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    workflow_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    related_page_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    relevant_elements_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    observed_evidence_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    inferred_steps_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    confidence_level: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    potential_side_effects_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )

    discovery_run: Mapped["DiscoveryRun"] = relationship(back_populates="workflows")
