"""Dataset generation, validation, versioning, approval, and coverage service for Module 7."""

import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    ExecutionAccessDeniedError,
    NotFoundError,
    PlanApprovalError,
    ValidationError,
)
from app.core.security import redact_sensitive_text
from app.discovery.map_builder import ApplicationMapBuilder
from app.llm.service import LLMService
from app.models.application import Application
from app.models.discovery import DiscoveryRun
from app.models.test_data import (
    BusinessRuleDefinition,
    DatasetApprovalRecord,
    DatasetValidationRecord,
    ExtractedFieldConstraint,
    TestDataGenerationRequest,
    TestDataset,
    TestDatasetEntry,
    TestDatasetVersion,
)
from app.repositories.discovery_repository import DiscoveryRepository
from app.repositories.test_data_repository import TestDataRepository
from app.schemas.discovery import DiscoveredFormSchema
from app.schemas.test_data import (
    BoundaryGenerationRequest,
    BoundaryGenerationResponse,
    BusinessRuleSpec,
    DatasetApprovalRequest,
    DatasetCoverageSchema,
    DatasetEditRequest,
    DatasetExecutionRefSchema,
    DatasetGenerationRequest,
    DatasetRowSchema,
    DatasetValidationReport,
    FieldConstraintSpec,
    PairwiseCoverageReport,
    PairwiseGenerationRequest,
    PairwiseGenerationResponse,
    TestDatasetDetailSchema,
    TestDatasetSummarySchema,
    TestDatasetVersionSchema,
)
from app.test_data.boundary_generator import BoundaryValueGenerator
from app.test_data.business_rules import BusinessRuleEngine
from app.test_data.constraint_extractor import ConstraintExtractor
from app.test_data.equivalence_generator import EquivalencePartitionGenerator
from app.test_data.generators import InvalidDataGenerator, ValidDataGenerator
from app.test_data.pairwise_generator import PairwiseGenerator
from app.test_data.synthetic_generator import SyntheticDataGenerator
from app.test_data.unique_manager import UniqueDataManager
from app.test_data.validator import TestDataValidator
from app.utils.datetime import utc_now

GENERATOR_VERSION = "1.0.0"


def _sanitise_row_values(
    values: dict[str, Any], sensitive_keys: set[str]
) -> dict[str, Any]:
    """Ensure raw passwords or secret literals are never stored inside dataset rows."""
    clean: dict[str, Any] = {}
    for k, v in values.items():
        if k in sensitive_keys or any(
            tok in k.lower() for tok in ("password", "passwd", "secret", "token", "api_key")
        ):
            if isinstance(v, str) and v.startswith("secret://"):
                clean[k] = v
            else:
                clean[k] = f"secret://{k}"
        elif isinstance(v, str):
            clean[k] = redact_sensitive_text(v)
        else:
            clean[k] = v
    return clean


class TestDataService:
    """Manages constraint extraction, deterministic/bounded generation, validation, versioning, and approval."""

    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        llm_service: LLMService | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.repo = TestDataRepository(db)
        self.llm_service = llm_service

    def _require_owned_dataset(self, dataset_id: str, owner_id: str) -> TestDataset:
        ds = self.repo.get_by_id(dataset_id)
        if ds is None:
            raise NotFoundError(f"Test dataset '{dataset_id}' was not found.")
        if ds.owner_id != owner_id:
            raise ExecutionAccessDeniedError(dataset_id)
        return ds

    def _load_discovered_forms(
        self,
        *,
        discovery_run_id: str | None,
        form_identifier: str | None,
    ) -> tuple[str | None, list[DiscoveredFormSchema]]:
        if not discovery_run_id:
            return None, []
        run = self.db.get(DiscoveryRun, discovery_run_id)
        if run is None:
            raise NotFoundError(f"Discovery run '{discovery_run_id}' was not found.")
        d_repo = DiscoveryRepository(self.db)
        app_obj = self.db.get(Application, run.application_id)
        if app_obj is None:
            raise NotFoundError(f"Application '{run.application_id}' was not found.")
        app_map = ApplicationMapBuilder().build(repo=d_repo, application=app_obj, run=run)
        forms = list(app_map.forms)
        if form_identifier:
            forms = [f for f in forms if f.form_identifier == form_identifier]
        return run.application_id, forms

    @staticmethod
    def _compute_constraint_fingerprint(
        *,
        fields: list[FieldConstraintSpec],
        rules: list[BusinessRuleSpec],
        locale: str,
        seed: int,
    ) -> str:
        payload = {
            "generator_version": GENERATOR_VERSION,
            "locale": locale,
            "seed": seed,
            "fields": [f.model_dump(mode="json") for f in fields],
            "rules": [r.model_dump(mode="json") for r in rules],
        }
        encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    async def generate_dataset(
        self, payload: DatasetGenerationRequest
    ) -> TestDatasetDetailSchema:
        """Extract constraints, run selected deterministic generation strategy, validate, and persist."""
        locale = (payload.locale or self.settings.TEST_DATA_DEFAULT_LOCALE).strip()
        seed = (
            payload.seed
            if payload.seed is not None
            else self.settings.TEST_DATA_DEFAULT_SEED
        )
        if (
            payload.max_rows is not None
            and payload.max_rows > self.settings.TEST_DATA_MAX_DATASETS_PER_TEST
        ):
            raise ValidationError(
                f"Requested max_rows ({payload.max_rows}) exceeds configured limit "
                f"TEST_DATA_MAX_DATASETS_PER_TEST={self.settings.TEST_DATA_MAX_DATASETS_PER_TEST}."
            )
        max_rows = payload.max_rows or self.settings.TEST_DATA_MAX_DATASETS_PER_TEST

        disc_app_id, discovered_forms = self._load_discovered_forms(
            discovery_run_id=payload.discovery_run_id,
            form_identifier=payload.form_identifier,
        )
        effective_app_id = payload.application_id or disc_app_id

        extractor = ConstraintExtractor()
        fields = extractor.extract(
            discovered_forms=discovered_forms,
            explicit_fields=payload.explicit_fields,
            business_rules=payload.business_rules,
        )
        if not fields:
            raise ValidationError(
                "No fields found to generate test data. Provide explicit_fields or a discovery_run_id with forms."
            )

        rule_engine = BusinessRuleEngine(self.settings, llm_service=self.llm_service)
        all_rules = list(payload.business_rules)
        llm_calls_used = 0
        llm_tokens_used = 0
        warnings: list[str] = []

        if payload.use_llm_for_rules and payload.requirements_text:
            if not self.settings.TEST_DATA_LLM_ENABLED:
                warnings.append(
                    "TEST_DATA_LLM_ENABLED is false; skipped optional Groq business rule interpretation."
                )
            elif self.llm_service is not None:
                cands, calls, toks = await rule_engine.interpret_candidate_rules(
                    requirements_text=payload.requirements_text,
                    fields=fields,
                )
                all_rules.extend(cands)
                llm_calls_used += calls
                llm_tokens_used += toks
                if cands:
                    warnings.append(
                        f"Generated {len(cands)} candidate LLM business rule(s) requiring human approval before activation."
                    )

        for f in fields:
            for conf in f.conflicts:
                warnings.append(f"Constraint conflict on '{conf.field_key}': {conf.message}")

        synthetic = SyntheticDataGenerator(locale=locale, seed=seed)
        bva_gen = BoundaryValueGenerator(self.settings)
        eq_gen = EquivalencePartitionGenerator()
        pairwise_gen = PairwiseGenerator()
        validator = TestDataValidator(rule_engine=rule_engine)
        valid_gen = ValidDataGenerator(self.settings, synthetic, rule_engine, validator)
        invalid_gen = InvalidDataGenerator(self.settings, bva_gen, eq_gen, rule_engine)
        unique_mgr = UniqueDataManager(
            prefix=self.settings.TEST_DATA_UNIQUE_PREFIX,
            execution_id=payload.unique_scope_key or "gen",
            dataset_id=str(seed),
        )

        sensitive_keys = {f.field_key for f in fields if f.is_sensitive}
        rows: list[DatasetRowSchema] = []
        pairwise_report: PairwiseCoverageReport | None = None

        # Always start with a validated valid baseline unless strategy == 'invalid' only
        baseline_row: DatasetRowSchema | None = None
        if payload.strategy in {"valid", "mixed", "boundary", "equivalence_partition", "business_rule", "invalid"}:
            baseline_row = valid_gen.generate_valid_row(
                fields=fields,
                business_rules=all_rules,
                row_index=0,
                approved_notification_targets=payload.approved_notification_targets,
            )
            # Apply deterministic unique identifiers for unique_required fields
            for f in fields:
                if f.unique_required and f.field_key in baseline_row.values:
                    uid_val = unique_mgr.generate_unique_id(key=f.field_key, deterministic_only=True)
                    baseline_row.values[f.field_key] = uid_val
                    baseline_row.unique_resource_keys.append(uid_val)

        if payload.strategy == "valid":
            assert baseline_row is not None
            rows.append(baseline_row)
            target_count = min(max_rows, 3)
            for idx in range(1, target_count):
                r = valid_gen.generate_valid_row(
                    fields=fields,
                    business_rules=all_rules,
                    row_index=idx,
                    approved_notification_targets=payload.approved_notification_targets,
                )
                for f in fields:
                    if f.unique_required and f.field_key in r.values:
                        uid_val = unique_mgr.generate_unique_id(key=f.field_key, deterministic_only=True)
                        r.values[f.field_key] = uid_val
                        r.unique_resource_keys.append(uid_val)
                rows.append(r)

        elif payload.strategy == "pairwise":
            if not self.settings.TEST_DATA_PAIRWISE_ENABLED:
                raise ValidationError("Pairwise generation is disabled by TEST_DATA_PAIRWISE_ENABLED=false.")
            factors: dict[str, list[Any]] = {}
            for f in fields:
                if f.disabled or f.is_sensitive:
                    continue
                if f.options:
                    factors[f.field_key] = list(f.options[: self.settings.TEST_DATA_MAX_VALUES_PER_FIELD])
                elif f.allowed_values:
                    factors[f.field_key] = list(f.allowed_values[: self.settings.TEST_DATA_MAX_VALUES_PER_FIELD])
                elif f.semantic_type == "boolean":
                    factors[f.field_key] = [True, False]
            combos, pairwise_report = pairwise_gen.generate(
                factors=factors,
                max_combinations=min(max_rows, self.settings.TEST_DATA_MAX_COMBINATIONS),
            )
            base_vals = (
                valid_gen.generate_valid_row(
                    fields=fields,
                    business_rules=all_rules,
                    row_index=0,
                    approved_notification_targets=payload.approved_notification_targets,
                ).values
                if all(not f.conflicts for f in fields)
                else {}
            )
            for idx, combo in enumerate(combos):
                merged = {**base_vals, **combo}
                rows.append(
                    DatasetRowSchema(
                        row_index=idx,
                        expected_validity="valid",
                        strategy_tag="pairwise",
                        values=_sanitise_row_values(merged, sensitive_keys),
                        partition_label="pairwise_2way",
                        expected_outcomes=["Verify pairwise categorical combination succeeds."],
                    )
                )

        elif payload.strategy == "boundary":
            assert baseline_row is not None
            bva_cases, skipped = bva_gen.generate_for_fields(fields)
            for k, reason in skipped.items():
                warnings.append(f"BVA skipped for '{k}': {reason}")
            for idx, bc in enumerate(bva_cases[:max_rows]):
                row_vals = dict(baseline_row.values)
                row_vals[bc.field_key] = bc.value
                rows.append(
                    DatasetRowSchema(
                        row_index=idx,
                        expected_validity="valid" if bc.expected_valid else "invalid",
                        strategy_tag=f"bva_{bc.boundary_position}",
                        values=_sanitise_row_values(row_vals, sensitive_keys),
                        intended_violated_constraint=(
                            None if bc.expected_valid else f"{bc.field_key}:{bc.constraint_ref}:{bc.boundary_position}"
                        ),
                        partition_label=f"bva_{bc.boundary_position}",
                        delivery_channel=bc.delivery_channel,
                        expected_outcomes=[
                            f"Expect {'valid acceptance' if bc.expected_valid else 'rejection'} for {bc.boundary_position}."
                        ],
                    )
                )

        elif payload.strategy == "equivalence_partition":
            assert baseline_row is not None
            eq_cases = eq_gen.generate(
                fields,
                synthetic=synthetic,
                approved_notification_targets=payload.approved_notification_targets,
            )
            for idx, eq in enumerate(eq_cases[:max_rows]):
                row_vals = dict(baseline_row.values)
                row_vals[eq.field_key] = eq.value
                rows.append(
                    DatasetRowSchema(
                        row_index=idx,
                        expected_validity="valid" if eq.expected_valid else "invalid",
                        strategy_tag="equivalence_partition",
                        values=_sanitise_row_values(row_vals, sensitive_keys),
                        intended_violated_constraint=(
                            None if eq.expected_valid else f"{eq.field_key}:{eq.constraint_ref}"
                        ),
                        partition_label=eq.partition_label,
                        delivery_channel=eq.delivery_channel,
                        expected_outcomes=[
                            f"Expect {'valid acceptance' if eq.expected_valid else 'validation failure'} ({eq.partition_label})."
                        ],
                    )
                )

        elif payload.strategy == "invalid":
            assert baseline_row is not None
            inv_rows = invalid_gen.generate_invalid_rows(
                fields=fields,
                baseline_valid_values=baseline_row.values,
                business_rules=all_rules,
                synthetic=synthetic,
                start_row_index=0,
                max_rows=max_rows,
                approved_notification_targets=payload.approved_notification_targets,
            )
            rows.extend(inv_rows)

        elif payload.strategy == "business_rule":
            assert baseline_row is not None
            rows.append(baseline_row)
            for rule in all_rules:
                if len(rows) >= max_rows:
                    break
                vrow = rule_engine.build_rule_violation_row(baseline_row.values, rule)
                if vrow is not None:
                    rows.append(
                        DatasetRowSchema(
                            row_index=len(rows),
                            expected_validity="invalid",
                            strategy_tag="business_rule_violation",
                            values=_sanitise_row_values(vrow, sensitive_keys),
                            intended_violated_constraint=f"rule:{rule.rule_id}",
                            partition_label=f"rule_{rule.rule_type}",
                            expected_outcomes=[f"Expect cross-field rule rejection: {rule.description}"],
                        )
                    )

        else:  # mixed (valid baseline + boundary + invalid partitions + rule violations)
            assert baseline_row is not None
            rows.append(baseline_row)
            # Valid BVA points first
            bva_cases, _ = bva_gen.generate_for_fields(fields)
            for bc in bva_cases:
                if len(rows) >= max_rows:
                    break
                if bc.expected_valid:
                    rv = dict(baseline_row.values)
                    rv[bc.field_key] = bc.value
                    rows.append(
                        DatasetRowSchema(
                            row_index=len(rows),
                            expected_validity="valid",
                            strategy_tag=f"bva_{bc.boundary_position}",
                            values=_sanitise_row_values(rv, sensitive_keys),
                            partition_label=f"bva_{bc.boundary_position}",
                            delivery_channel=bc.delivery_channel,
                            expected_outcomes=[f"Expect boundary acceptance ({bc.boundary_position})."],
                        )
                    )
            remaining_slots = max(0, max_rows - len(rows))
            if remaining_slots > 0:
                inv_rows = invalid_gen.generate_invalid_rows(
                    fields=fields,
                    baseline_valid_values=baseline_row.values,
                    business_rules=all_rules,
                    synthetic=synthetic,
                    start_row_index=len(rows),
                    max_rows=remaining_slots,
                    approved_notification_targets=payload.approved_notification_targets,
                )
                rows.extend(inv_rows)

        # Final sanitisation + validation pass
        for idx, r in enumerate(rows):
            r.row_index = idx
            r.values = _sanitise_row_values(r.values, sensitive_keys)

        validation_report = validator.validate_dataset(
            fields=fields,
            rows=rows,
            business_rules=all_rules,
        )
        validation_status = "valid" if validation_report.is_valid else "invalid"
        fingerprint = self._compute_constraint_fingerprint(
            fields=fields, rules=all_rules, locale=locale, seed=seed
        )

        has_unapproved_llm_rules = any(
            not r.approved and r.source == "llm_candidate" for r in all_rules
        )
        auto_approve = (
            not self.settings.TEST_DATA_REQUIRE_APPROVAL
            and validation_status == "valid"
            and not has_unapproved_llm_rules
        )

        ds = TestDataset(
            application_id=effective_app_id,
            discovery_run_id=payload.discovery_run_id,
            test_plan_id=payload.test_plan_id,
            test_case_id=payload.test_case_id,
            owner_id=payload.owner_id,
            name=payload.name,
            strategy=payload.strategy,
            locale=locale,
            seed=seed,
            generator_version=GENERATOR_VERSION,
            current_version_number=1,
            approved_version_number=1 if auto_approve else None,
            constraint_fingerprint=fingerprint,
            validation_status=validation_status,
            approval_status="approved" if auto_approve else "pending",
            llm_calls_used=llm_calls_used,
            llm_tokens_used=llm_tokens_used,
            warnings_json=warnings,
            pairwise_report_json=(pairwise_report.model_dump(mode="json") if pairwise_report else None),
        )
        self.db.add(ds)
        self.db.flush()

        self.db.add(
            TestDataGenerationRequest(
                dataset_id=ds.id,
                owner_id=payload.owner_id,
                strategy=payload.strategy,
                seed=seed,
                locale=locale,
                request_payload_json={
                    "max_rows": max_rows,
                    "use_llm_for_rules": payload.use_llm_for_rules,
                    "form_identifier": payload.form_identifier,
                },
                status="completed",
            )
        )

        for f in fields:
            self.db.add(
                ExtractedFieldConstraint(
                    dataset_id=ds.id,
                    field_key=f.field_key,
                    semantic_type=f.semantic_type,
                    confidence=f.classification_confidence,
                    constraint_source=f.source,
                    is_sensitive=f.is_sensitive,
                    spec_json=f.model_dump(mode="json"),
                )
            )

        for r_spec in all_rules:
            self.db.add(
                BusinessRuleDefinition(
                    dataset_id=ds.id,
                    rule_id=r_spec.rule_id,
                    rule_type=r_spec.rule_type,
                    source=r_spec.source,
                    approved=r_spec.approved,
                    spec_json=r_spec.model_dump(mode="json"),
                )
            )

        for row in rows:
            self.db.add(
                TestDatasetEntry(
                    dataset_id=ds.id,
                    row_index=row.row_index,
                    expected_validity=row.expected_validity,
                    strategy_tag=row.strategy_tag,
                    intended_violated_constraint=row.intended_violated_constraint,
                    partition_label=row.partition_label,
                    delivery_channel=row.delivery_channel,
                    values_json=row.values,
                    expected_outcomes_json=row.expected_outcomes,
                    unique_resource_keys_json=row.unique_resource_keys,
                )
            )

        self.db.add(
            DatasetValidationRecord(
                dataset_id=ds.id,
                is_valid=validation_report.is_valid,
                report_json=validation_report.model_dump(mode="json"),
            )
        )

        if auto_approve:
            self._create_immutable_version(ds=ds, fields=fields, rules=all_rules, rows=rows, reviewer="system_auto")

        self.db.commit()
        self.db.refresh(ds)
        return self.get_dataset(ds.id, owner_id=payload.owner_id)

    def _create_immutable_version(
        self,
        *,
        ds: TestDataset,
        fields: list[FieldConstraintSpec],
        rules: list[BusinessRuleSpec],
        rows: list[DatasetRowSchema],
        reviewer: str,
    ) -> TestDatasetVersion:
        snapshot = {
            "dataset_id": ds.id,
            "version_number": ds.current_version_number,
            "application_id": ds.application_id,
            "test_plan_id": ds.test_plan_id,
            "test_case_id": ds.test_case_id,
            "strategy": ds.strategy,
            "locale": ds.locale,
            "seed": ds.seed,
            "generator_version": ds.generator_version,
            "constraint_fingerprint": ds.constraint_fingerprint,
            "fields": [f.model_dump(mode="json") for f in fields],
            "business_rules": [r.model_dump(mode="json") for r in rules],
            "rows": [r.model_dump(mode="json") for r in rows],
        }
        ver = TestDatasetVersion(
            dataset_id=ds.id,
            version_number=ds.current_version_number,
            is_immutable=True,
            seed=ds.seed,
            generator_version=ds.generator_version,
            constraint_fingerprint=ds.constraint_fingerprint,
            snapshot_json=snapshot,
            approved_by=reviewer,
        )
        self.db.add(ver)
        return ver

    def list_datasets(
        self,
        *,
        owner_id: str,
        application_id: str | None = None,
        test_plan_id: str | None = None,
        approval_status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[TestDatasetSummarySchema]:
        rows = self.repo.list_datasets(
            owner_id=owner_id,
            application_id=application_id,
            test_plan_id=test_plan_id,
            approval_status=approval_status,
            limit=limit,
            offset=offset,
        )
        return [self._to_summary(d) for d in rows]

    def get_dataset(self, dataset_id: str, *, owner_id: str) -> TestDatasetDetailSchema:
        ds = self._require_owned_dataset(dataset_id, owner_id)
        return self._to_detail(ds)

    def preview_dataset(self, dataset_id: str, *, owner_id: str) -> list[DatasetRowSchema]:
        detail = self.get_dataset(dataset_id, owner_id=owner_id)
        return detail.rows

    def validate_dataset_by_id(
        self, dataset_id: str, *, owner_id: str
    ) -> DatasetValidationReport:
        ds = self._require_owned_dataset(dataset_id, owner_id)
        detail = self._to_detail(ds)
        validator = TestDataValidator(rule_engine=BusinessRuleEngine(self.settings))
        report = validator.validate_dataset(
            fields=detail.fields,
            rows=detail.rows,
            business_rules=detail.business_rules,
        )
        ds.validation_status = "valid" if report.is_valid else "invalid"
        self.db.add(
            DatasetValidationRecord(
                dataset_id=ds.id,
                is_valid=report.is_valid,
                report_json=report.model_dump(mode="json"),
            )
        )
        self.db.commit()
        return report

    def edit_dataset(
        self, dataset_id: str, payload: DatasetEditRequest, *, owner_id: str
    ) -> TestDatasetDetailSchema:
        ds = self._require_owned_dataset(dataset_id, owner_id)
        if ds.approval_status == "approved":
            raise PlanApprovalError(
                f"Test dataset '{dataset_id}' is approved and immutable."
            )
        if payload.name is not None:
            ds.name = payload.name

        fields = [FieldConstraintSpec.model_validate(c.spec_json) for c in ds.constraints]
        sensitive_keys = {f.field_key for f in fields if f.is_sensitive}
        rules = [BusinessRuleSpec.model_validate(r.spec_json) for r in ds.business_rules]

        if payload.rows is not None:
            if len(payload.rows) > self.settings.TEST_DATA_MAX_DATASETS_PER_TEST:
                raise ValidationError(
                    f"Row count exceeds TEST_DATA_MAX_DATASETS_PER_TEST={self.settings.TEST_DATA_MAX_DATASETS_PER_TEST}."
                )
            for existing in list(ds.entries):
                self.db.delete(existing)
            self.db.flush()
            for idx, r in enumerate(payload.rows):
                r.row_index = idx
                r.values = _sanitise_row_values(r.values, sensitive_keys)
                self.db.add(
                    TestDatasetEntry(
                        dataset_id=ds.id,
                        row_index=idx,
                        expected_validity=r.expected_validity,
                        strategy_tag=r.strategy_tag,
                        intended_violated_constraint=r.intended_violated_constraint,
                        partition_label=r.partition_label,
                        delivery_channel=r.delivery_channel,
                        values_json=r.values,
                        expected_outcomes_json=r.expected_outcomes,
                        unique_resource_keys_json=r.unique_resource_keys,
                    )
                )

        ds.current_version_number += 1
        self.db.flush()
        self.db.refresh(ds)

        updated_rows = [
            DatasetRowSchema(
                row_index=e.row_index,
                expected_validity=e.expected_validity,  # type: ignore[arg-type]
                strategy_tag=e.strategy_tag,
                values=dict(e.values_json or {}),
                intended_violated_constraint=e.intended_violated_constraint,
                partition_label=e.partition_label,
                delivery_channel=e.delivery_channel,  # type: ignore[arg-type]
                expected_outcomes=list(e.expected_outcomes_json or []),
                unique_resource_keys=list(e.unique_resource_keys_json or []),
            )
            for e in ds.entries
        ]
        report = TestDataValidator(BusinessRuleEngine(self.settings)).validate_dataset(
            fields=fields, rows=updated_rows, business_rules=rules
        )
        ds.validation_status = "valid" if report.is_valid else "invalid"
        self.db.add(
            DatasetValidationRecord(
                dataset_id=ds.id,
                is_valid=report.is_valid,
                report_json=report.model_dump(mode="json"),
            )
        )
        self.db.commit()
        return self.get_dataset(ds.id, owner_id=owner_id)

    def approve_dataset(
        self, dataset_id: str, payload: DatasetApprovalRequest, *, owner_id: str
    ) -> TestDatasetDetailSchema:
        ds = self._require_owned_dataset(dataset_id, owner_id)
        if ds.validation_status != "valid":
            raise PlanApprovalError(
                f"Cannot approve dataset '{dataset_id}' with validation_status='{ds.validation_status}'."
            )
        detail = self._to_detail(ds)
        if not detail.rows:
            raise PlanApprovalError("Cannot approve an empty dataset.")

        # Approving the dataset also marks any reviewed LLM candidate rules active for this immutable version
        approved_rules: list[BusinessRuleSpec] = []
        for rule_row in ds.business_rules:
            rule_row.approved = True
            spec = BusinessRuleSpec.model_validate(rule_row.spec_json)
            spec.approved = True
            rule_row.spec_json = spec.model_dump(mode="json")
            approved_rules.append(spec)

        ds.approval_status = "approved"
        ds.approved_version_number = ds.current_version_number
        self._create_immutable_version(
            ds=ds,
            fields=detail.fields,
            rules=approved_rules,
            rows=detail.rows,
            reviewer=payload.reviewer,
        )
        self.db.add(
            DatasetApprovalRecord(
                dataset_id=ds.id,
                decision="approved",
                reviewer=payload.reviewer,
                comment=payload.comment,
            )
        )
        self.db.commit()
        return self.get_dataset(ds.id, owner_id=owner_id)

    def reject_dataset(
        self, dataset_id: str, payload: DatasetApprovalRequest, *, owner_id: str
    ) -> TestDatasetDetailSchema:
        ds = self._require_owned_dataset(dataset_id, owner_id)
        if ds.approval_status == "approved":
            raise PlanApprovalError("Approved dataset version is immutable.")
        ds.approval_status = "rejected"
        self.db.add(
            DatasetApprovalRecord(
                dataset_id=ds.id,
                decision="rejected",
                reviewer=payload.reviewer,
                comment=payload.comment,
            )
        )
        self.db.commit()
        return self.get_dataset(ds.id, owner_id=owner_id)

    def get_coverage(self, dataset_id: str, *, owner_id: str) -> DatasetCoverageSchema:
        detail = self.get_dataset(dataset_id, owner_id=owner_id)
        all_constraints = 0
        covered_constraints = 0
        covered_fields = 0
        all_conflicts = []
        for f in detail.fields:
            all_conflicts.extend(f.conflicts)
            f_c = sum(
                1
                for cond in (
                    f.required,
                    f.min_value is not None,
                    f.max_value is not None,
                    f.min_length is not None,
                    f.max_length is not None,
                    f.pattern is not None,
                    bool(f.options),
                    f.min_date is not None,
                    f.max_date is not None,
                )
                if cond
            )
            all_constraints += f_c
            present_in_rows = any(f.field_key in r.values for r in detail.rows)
            if present_in_rows:
                covered_fields += 1
                covered_constraints += f_c

        partitions = sorted({r.partition_label for r in detail.rows if r.partition_label})
        return DatasetCoverageSchema(
            dataset_id=detail.id,
            total_fields=len(detail.fields),
            covered_fields=covered_fields,
            total_constraints=all_constraints,
            covered_constraints=covered_constraints,
            valid_row_count=sum(1 for r in detail.rows if r.expected_validity == "valid"),
            invalid_row_count=sum(1 for r in detail.rows if r.expected_validity == "invalid"),
            boundary_row_count=sum(1 for r in detail.rows if r.strategy_tag.startswith("bva_")),
            partitions_covered=partitions,
            conflicts=all_conflicts,
        )

    def list_versions(
        self, dataset_id: str, *, owner_id: str
    ) -> list[TestDatasetVersionSchema]:
        self._require_owned_dataset(dataset_id, owner_id)
        rows = self.repo.list_versions(dataset_id)
        return [
            TestDatasetVersionSchema(
                id=v.id,
                dataset_id=v.dataset_id,
                version_number=v.version_number,
                is_immutable=v.is_immutable,
                seed=v.seed,
                generator_version=v.generator_version,
                constraint_fingerprint=v.constraint_fingerprint,
                approved_by=v.approved_by,
                approved_at=v.approved_at,
                created_at=v.created_at,
            )
            for v in rows
        ]

    def list_execution_history(
        self, dataset_id: str, *, owner_id: str
    ) -> list[DatasetExecutionRefSchema]:
        self._require_owned_dataset(dataset_id, owner_id)
        links = self.repo.list_execution_links(dataset_id)
        return [
            DatasetExecutionRefSchema(
                id=l.id,
                dataset_id=l.dataset_id,
                dataset_version_id=l.dataset_version_id,
                execution_id=l.execution_id,
                test_case_id=l.test_case_id,
                dataset_row_index=l.dataset_row_index,
                outcome=l.outcome,
                generated_unique_ids=list(l.generated_unique_ids_json or []),
                executed_at=l.executed_at,
            )
            for l in links
        ]

    def generate_boundary_values(
        self, payload: BoundaryGenerationRequest
    ) -> BoundaryGenerationResponse:
        extractor = ConstraintExtractor()
        fields = extractor.extract(explicit_fields=payload.fields)
        cases, skipped = BoundaryValueGenerator(self.settings).generate_for_fields(
            fields,
            max_values_per_field=payload.max_values_per_field,
        )
        return BoundaryGenerationResponse(cases=cases, skipped_fields=skipped)

    def generate_pairwise_combinations(
        self, payload: PairwiseGenerationRequest
    ) -> PairwiseGenerationResponse:
        if not self.settings.TEST_DATA_PAIRWISE_ENABLED:
            raise ValidationError("Pairwise generation is disabled by TEST_DATA_PAIRWISE_ENABLED=false.")
        limit = min(
            payload.max_combinations or self.settings.TEST_DATA_MAX_COMBINATIONS,
            self.settings.TEST_DATA_MAX_COMBINATIONS,
        )
        combos, cov = PairwiseGenerator().generate(
            factors=payload.factors,
            required_combinations=payload.required_combinations,
            excluded_combinations=payload.excluded_combinations,
            max_combinations=limit,
        )
        return PairwiseGenerationResponse(combinations=combos, coverage=cov)

    def _to_summary(self, ds: TestDataset) -> TestDatasetSummarySchema:
        return TestDatasetSummarySchema(
            id=ds.id,
            application_id=ds.application_id,
            discovery_run_id=ds.discovery_run_id,
            test_plan_id=ds.test_plan_id,
            test_case_id=ds.test_case_id,
            owner_id=ds.owner_id,
            name=ds.name,
            strategy=ds.strategy,  # type: ignore[arg-type]
            locale=ds.locale,
            seed=ds.seed,
            generator_version=ds.generator_version,
            current_version_number=ds.current_version_number,
            approved_version_number=ds.approved_version_number,
            constraint_fingerprint=ds.constraint_fingerprint,
            validation_status=ds.validation_status,  # type: ignore[arg-type]
            approval_status=ds.approval_status,  # type: ignore[arg-type]
            row_count=len(ds.entries),
            llm_calls_used=ds.llm_calls_used,
            llm_tokens_used=ds.llm_tokens_used,
            warnings=list(ds.warnings_json or []),
            created_at=ds.created_at,
            updated_at=ds.updated_at,
        )

    def _to_detail(self, ds: TestDataset) -> TestDatasetDetailSchema:
        base = self._to_summary(ds)
        latest_val = ds.validation_records[-1].report_json if ds.validation_records else None
        return TestDatasetDetailSchema(
            **base.model_dump(),
            fields=[FieldConstraintSpec.model_validate(c.spec_json) for c in ds.constraints],
            business_rules=[BusinessRuleSpec.model_validate(r.spec_json) for r in ds.business_rules],
            rows=[
                DatasetRowSchema(
                    row_index=e.row_index,
                    expected_validity=e.expected_validity,  # type: ignore[arg-type]
                    strategy_tag=e.strategy_tag,
                    values=dict(e.values_json or {}),
                    intended_violated_constraint=e.intended_violated_constraint,
                    partition_label=e.partition_label,
                    delivery_channel=e.delivery_channel,  # type: ignore[arg-type]
                    expected_outcomes=list(e.expected_outcomes_json or []),
                    unique_resource_keys=list(e.unique_resource_keys_json or []),
                )
                for e in ds.entries
            ],
            validation_report=(DatasetValidationReport.model_validate(latest_val) if latest_val else None),
            pairwise_report=(PairwiseCoverageReport.model_validate(ds.pairwise_report_json) if ds.pairwise_report_json else None),
            versions=[
                TestDatasetVersionSchema(
                    id=v.id,
                    dataset_id=v.dataset_id,
                    version_number=v.version_number,
                    is_immutable=v.is_immutable,
                    seed=v.seed,
                    generator_version=v.generator_version,
                    constraint_fingerprint=v.constraint_fingerprint,
                    approved_by=v.approved_by,
                    approved_at=v.approved_at,
                    created_at=v.created_at,
                )
                for v in ds.versions
            ],
        )
