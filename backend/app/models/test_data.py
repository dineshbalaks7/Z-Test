"""SQLAlchemy ORM models for Module 7 test data generation, constraints, rules, versions, and approvals."""

from datetime import datetime
from typing import Any
import uuid

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.utils.datetime import utc_now


class TestDataset(Base):
    """Top-level generated test dataset bound to an owner and optional application/plan/case."""

    __tablename__ = "test_datasets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    application_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("applications.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    discovery_run_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("discovery_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    test_plan_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("test_plans.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    test_case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default", index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    strategy: Mapped[str] = mapped_column(String(32), nullable=False, default="mixed")
    locale: Mapped[str] = mapped_column(String(32), nullable=False, default="en_IN")
    seed: Mapped[int] = mapped_column(Integer, nullable=False, default=42)
    generator_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    current_version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    approved_version_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    constraint_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    validation_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    approval_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    llm_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_tokens_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warnings_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    pairwise_report_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    constraints: Mapped[list["ExtractedFieldConstraint"]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan"
    )
    business_rules: Mapped[list["BusinessRuleDefinition"]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan"
    )
    entries: Mapped[list["TestDatasetEntry"]] = relationship(
        back_populates="dataset",
        cascade="all, delete-orphan",
        order_by="TestDatasetEntry.row_index",
    )
    versions: Mapped[list["TestDatasetVersion"]] = relationship(
        back_populates="dataset",
        cascade="all, delete-orphan",
        order_by="TestDatasetVersion.version_number",
    )
    validation_records: Mapped[list["DatasetValidationRecord"]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan"
    )
    approvals: Mapped[list["DatasetApprovalRecord"]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan"
    )
    execution_links: Mapped[list["DatasetExecutionLink"]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan"
    )


class TestDataGenerationRequest(Base):
    """Audit record for a test data generation request and execution bounds."""

    __tablename__ = "test_data_generation_requests"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    dataset_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    locale: Mapped[str] = mapped_column(String(32), nullable=False)
    request_payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class ExtractedFieldConstraint(Base):
    """Persisted semantic classification and extracted constraint spec per field."""

    __tablename__ = "extracted_field_constraints"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    dataset_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    field_key: Mapped[str] = mapped_column(String(128), nullable=False)
    semantic_type: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    constraint_source: Mapped[str] = mapped_column(String(32), nullable=False, default="observed_html")
    is_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    spec_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    dataset: Mapped["TestDataset"] = relationship(back_populates="constraints")


class BusinessRuleDefinition(Base):
    """Restricted typed cross-field business rule attached to a dataset."""

    __tablename__ = "business_rule_definitions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    dataset_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    spec_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    dataset: Mapped["TestDataset"] = relationship(back_populates="business_rules")


class TestDatasetEntry(Base):
    """Single generated test data row containing only non-sensitive or masked/secret-ref values."""

    __tablename__ = "test_dataset_entries"
    __table_args__ = (
        UniqueConstraint("dataset_id", "row_index", name="uq_dataset_row_index"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    dataset_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    row_index: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_validity: Mapped[str] = mapped_column(String(16), nullable=False)
    strategy_tag: Mapped[str] = mapped_column(String(32), nullable=False)
    intended_violated_constraint: Mapped[str | None] = mapped_column(String(256), nullable=True)
    partition_label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    delivery_channel: Mapped[str] = mapped_column(String(32), nullable=False, default="ui")
    values_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    expected_outcomes_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    unique_resource_keys_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    dataset: Mapped["TestDataset"] = relationship(back_populates="entries")


class TestDatasetVersion(Base):
    """Immutable approved snapshot enabling exact bug reproduction and replay."""

    __tablename__ = "test_dataset_versions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "version_number", name="uq_dataset_version_number"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    dataset_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    is_immutable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    generator_version: Mapped[str] = mapped_column(String(32), nullable=False)
    constraint_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    approved_by: Mapped[str] = mapped_column(String(128), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    dataset: Mapped["TestDataset"] = relationship(back_populates="versions")


class DatasetValidationRecord(Base):
    """Persisted local constraint-validation summary for a generated dataset."""

    __tablename__ = "dataset_validation_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    dataset_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    report_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    dataset: Mapped["TestDataset"] = relationship(back_populates="validation_records")


class DatasetApprovalRecord(Base):
    """Audit record of dataset approvals or rejections."""

    __tablename__ = "dataset_approval_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    dataset_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    reviewer: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    dataset: Mapped["TestDataset"] = relationship(back_populates="approvals")


class DatasetExecutionLink(Base):
    """Associates an execution and test case instance with an immutable dataset version and row."""

    __tablename__ = "dataset_execution_links"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    dataset_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dataset_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    execution_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("test_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    test_case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    dataset_row_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    generated_unique_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    dataset: Mapped["TestDataset"] = relationship(back_populates="execution_links")
