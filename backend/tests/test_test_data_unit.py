"""Unit tests for Module 7 — Intelligent Test Data Generation (zero live Groq tokens)."""

from decimal import Decimal
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.exceptions import PlanApprovalError, ValidationError
from app.database.base import Base
from app.llm.mock_provider import MockLLMProvider
from app.llm.service import LLMService
from app.schemas.discovery import DiscoveredFormSchema, FormFieldSchema
from app.schemas.test_data import (
    BusinessRuleSpec,
    DatasetApprovalRequest,
    DatasetEditRequest,
    DatasetGenerationRequest,
    DatasetRowSchema,
    FieldConstraintSpec,
)
from app.services.test_data_service import TestDataService
from app.test_data.boundary_generator import BoundaryValueGenerator
from app.test_data.business_rules import BusinessRuleEngine, LLMCandidateRulesOutput
from app.test_data.constraint_extractor import ConstraintExtractor
from app.test_data.equivalence_generator import EquivalencePartitionGenerator
from app.test_data.generators import InvalidDataGenerator, ValidDataGenerator
from app.test_data.pairwise_generator import PairwiseGenerator
from app.test_data.runtime_resolver import RuntimeDataResolver
from app.test_data.semantic_detector import SemanticFieldDetector
from app.test_data.synthetic_generator import SyntheticDataGenerator
from app.test_data.unique_manager import UniqueDataManager
from app.test_data.validator import TestDataValidator


def _make_memory_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionMaker = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    return SessionMaker()


def test_semantic_field_detection_and_ambiguity_guard() -> None:
    detector = SemanticFieldDetector()

    email_cls = detector.classify(
        field_key="contact_email",
        html_type="email",
        label="Work Email",
        placeholder="user@company.com",
    )
    assert email_cls.semantic_type == "email"
    assert email_cls.confidence >= 0.8
    assert not email_cls.is_sensitive

    pw_cls = detector.classify(field_key="login_pw", html_type="password", label="Password")
    assert pw_cls.semantic_type == "password"
    assert pw_cls.is_sensitive is True

    cur_cls = detector.classify(field_key="order_total", html_type="number", label="Amount (INR)")
    assert cur_cls.semantic_type == "currency_amount"

    phone_cls = detector.classify(field_key="mobile_no", html_type="tel", label="Mobile Phone")
    assert phone_cls.semantic_type == "phone_number"

    # Ambiguous field must stay free_text/unknown without falsely marking sensitive
    ambig_cls = detector.classify(field_key="extra_ref_x9", html_type="text", label="Notes X9")
    assert ambig_cls.semantic_type in {"free_text", "unknown"}
    assert ambig_cls.is_sensitive is False


def test_constraint_extraction_and_conflict_detection() -> None:
    form = DiscoveredFormSchema(
        form_identifier="f1",
        page_id="p1",
        inferred_purpose="order",
        fields=[
            FormFieldSchema(
                element_key="qty_el",
                field_type="number",
                name="quantity",
                label="Quantity",
                required=True,
                observed_constraints={"min": "5", "max": "20", "step": "1"},
                inferred_constraints=["positive_inventory_check"],
            ),
            FormFieldSchema(
                element_key="pw_el",
                field_type="password",
                name="password",
                label="Password",
                required=True,
                sensitive=True,
                observed_constraints={"minlength": "8"},
            ),
        ],
    )
    explicit = [
        FieldConstraintSpec(
            field_key="quantity",
            source="explicit_requirement",
            min_value=1,
            max_value=3,  # Conflicts with HTML min=5? Actually requirement max=3 vs observed min=5 -> conflict!
            required=True,
        )
    ]
    extractor = ConstraintExtractor()
    specs = extractor.extract(discovered_forms=[form], explicit_fields=explicit)
    by_key = {s.field_key: s for s in specs}

    qty = by_key["quantity"]
    assert qty.source == "explicit_requirement"
    assert any("inferred_not_verified:" in u for u in qty.unknown_constraints)
    assert len(qty.conflicts) >= 1
    assert by_key["password"].is_sensitive is True


def test_synthetic_faker_en_in_reserved_domains_and_notification_guard() -> None:
    synth = SyntheticDataGenerator(locale="en_IN", seed=42)
    email_spec = FieldConstraintSpec(field_key="email", semantic_type="email", required=True)
    email = synth.generate_for_field(email_spec, row_offset=0)
    assert "@" in email
    assert email.endswith(("@example.com", "@example.org", "@example.net"))

    pw_spec = FieldConstraintSpec(field_key="password", semantic_type="password", is_sensitive=True)
    assert synth.generate_for_field(pw_spec) == "secret://password"

    notif_spec = FieldConstraintSpec(
        field_key="recipient_email",
        semantic_type="email",
        notification_target=True,
    )
    with pytest.raises(ValidationError, match="approved_notification_targets"):
        synth.generate_for_field(notif_spec, approved_notification_targets=None)

    safe_target = synth.generate_for_field(
        notif_spec,
        approved_notification_targets=["qa-sink@example.com"],
    )
    assert safe_target == "qa-sink@example.com"


def test_boundary_value_analysis_integer_decimal_length_dates_and_contradictions() -> None:
    bva = BoundaryValueGenerator(Settings())

    fields = [
        FieldConstraintSpec(
            field_key="age",
            semantic_type="integer",
            min_value=18,
            max_value=65,
            step=1,
        ),
        FieldConstraintSpec(
            field_key="price",
            semantic_type="currency_amount",
            min_value="0.01",
            max_value="99.99",
            step="0.01",
            decimal_places=2,
        ),
        FieldConstraintSpec(
            field_key="exclusive_score",
            semantic_type="integer",
            min_value=0,
            max_value=10,
            min_inclusive=False,
            max_inclusive=False,
            step=1,
        ),
        FieldConstraintSpec(
            field_key="username",
            semantic_type="username",
            min_length=3,
            max_length=8,
        ),
        FieldConstraintSpec(
            field_key="start_date",
            semantic_type="date",
            min_date="2026-01-10",
            max_date="2026-01-20",
        ),
        FieldConstraintSpec(
            field_key="meeting_dt",
            semantic_type="datetime",
            min_date="2026-05-01T09:00",
            max_date="2026-05-01T17:00",
        ),
        FieldConstraintSpec(
            field_key="exact_pin",
            semantic_type="integer",
            min_value=5,
            max_value=5,
            step=1,
        ),
        FieldConstraintSpec(
            field_key="missing_bounds",
            semantic_type="free_text",
        ),
        FieldConstraintSpec(
            field_key="broken",
            semantic_type="integer",
            min_value=50,
            max_value=10,
        ),
    ]
    cases, skipped = bva.generate_for_fields(fields)

    age_map = {(c.boundary_position, c.expected_valid): c.value for c in cases if c.field_key == "age"}
    assert age_map[("below_min", False)] == 17
    assert age_map[("at_min", True)] == 18
    assert age_map[("above_min", True)] == 19
    assert age_map[("below_max", True)] == 64
    assert age_map[("at_max", True)] == 65
    assert age_map[("above_max", False)] == 66

    # Decimal exact string formatting without floating-point error (0.01 - 0.01 == 0.00)
    price_map = {c.boundary_position: (c.value, c.expected_valid) for c in cases if c.field_key == "price"}
    assert price_map["below_min"] == ("0.00", False)
    assert price_map["at_min"] == ("0.01", True)
    assert price_map["above_min"] == ("0.02", True)
    assert price_map["below_max"] == ("99.98", True)
    assert price_map["at_max"] == ("99.99", True)
    assert price_map["above_max"] == ("100.00", False)

    # Exclusive boundaries: at_min and at_max must be invalid!
    excl_map = {c.boundary_position: (c.value, c.expected_valid) for c in cases if c.field_key == "exclusive_score"}
    assert excl_map["at_min"] == (0, False)
    assert excl_map["above_min"] == (1, True)
    assert excl_map["below_max"] == (9, True)
    assert excl_map["at_max"] == (10, False)

    # Length boundaries
    user_cases = [c for c in cases if c.field_key == "username"]
    assert any(len(c.value) == 2 and not c.expected_valid for c in user_cases)
    assert any(len(c.value) == 3 and c.expected_valid for c in user_cases)
    assert any(len(c.value) == 8 and c.expected_valid for c in user_cases)
    assert any(len(c.value) == 9 and not c.expected_valid for c in user_cases)

    # Date & datetime boundaries
    date_vals = {c.boundary_position: (c.value, c.expected_valid) for c in cases if c.field_key == "start_date"}
    assert date_vals["below_min"] == ("2026-01-09", False)
    assert date_vals["at_min"] == ("2026-01-10", True)
    assert date_vals["above_max"] == ("2026-01-21", False)
    assert any(c.field_key == "meeting_dt" and c.data_type == "datetime" for c in cases)

    # Single-point min == max
    pin_vals = [c for c in cases if c.field_key == "exact_pin"]
    assert any(c.boundary_position == "single_point" and c.value == 5 and c.expected_valid for c in pin_vals)

    # Missing boundaries and contradictory boundaries reported in skipped
    assert "missing_bounds" in skipped
    assert "broken" in skipped


def test_equivalence_partitioning_and_single_constraint_invalid_isolation() -> None:
    settings = Settings()
    synth = SyntheticDataGenerator(locale="en_IN", seed=42)
    bva = BoundaryValueGenerator(settings)
    eq = EquivalencePartitionGenerator()
    rule_engine = BusinessRuleEngine(settings)
    validator = TestDataValidator(rule_engine)

    fields = [
        FieldConstraintSpec(field_key="email", semantic_type="email", required=True),
        FieldConstraintSpec(field_key="qty", semantic_type="integer", required=True, min_value=1, max_value=10, step=1),
        FieldConstraintSpec(field_key="env", semantic_type="dropdown", options=["dev", "qa"]),
    ]

    valid_gen = ValidDataGenerator(settings, synth, rule_engine, validator)
    base_row = valid_gen.generate_valid_row(fields=fields, business_rules=[], row_index=0)
    assert base_row.expected_validity == "valid"

    invalid_gen = InvalidDataGenerator(settings, bva, eq, rule_engine)
    invalids = invalid_gen.generate_invalid_rows(
        fields=fields,
        baseline_valid_values=base_row.values,
        business_rules=[],
        synthetic=synth,
        max_rows=20,
    )
    assert len(invalids) >= 4
    assert any(r.delivery_channel == "api_required" and r.values.get("env") == "__UNSUPPORTED_OPTION__" for r in invalids)

    # Validate every invalid row hits ONLY its intended violated field (zero unintended breaks)
    report = validator.validate_dataset(fields=fields, rows=[base_row, *invalids], business_rules=[])
    assert report.is_valid is True
    assert report.unintended_violations_count == 0


def test_contradictory_valid_generation_fails_cleanly() -> None:
    settings = Settings()
    synth = SyntheticDataGenerator(locale="en_IN", seed=42)
    rule_engine = BusinessRuleEngine(settings)
    validator = TestDataValidator(rule_engine)
    valid_gen = ValidDataGenerator(settings, synth, rule_engine, validator)

    extractor = ConstraintExtractor()
    specs = extractor.extract(
        explicit_fields=[
            FieldConstraintSpec(
                field_key="count",
                semantic_type="integer",
                min_value=20,
                max_value=5,  # Impossible range
            )
        ]
    )
    assert specs[0].conflicts
    with pytest.raises(ValidationError, match="contradictory"):
        valid_gen.generate_valid_row(fields=specs, business_rules=[], row_index=0)


def test_bounded_pairwise_generation_coverage_and_exclusions() -> None:
    pg = PairwiseGenerator()
    factors = {
        "browser": ["chrome", "firefox", "webkit"],
        "os": ["windows", "linux"],
        "tier": ["free", "pro", "enterprise"],
    }
    combos, report = pg.generate(
        factors=factors,
        required_combinations=[{"browser": "chrome", "os": "windows", "tier": "pro"}],
        excluded_combinations=[{"browser": "webkit", "os": "windows"}],
        max_combinations=20,
    )
    assert report.excluded_incompatible_pairs == 1
    assert report.complete_coverage_achieved is True
    assert report.uncovered_pairs == 0
    assert any(c == {"browser": "chrome", "os": "windows", "tier": "pro"} for c in combos)
    assert not any(c["browser"] == "webkit" and c["os"] == "windows" for c in combos)

    # Bounded cap below minimum pairwise count must report incomplete coverage truthfully
    _, bounded_report = pg.generate(factors=factors, max_combinations=2)
    assert bounded_report.generated_combination_count == 2
    assert bounded_report.complete_coverage_achieved is False
    assert bounded_report.uncovered_pairs > 0


@pytest.mark.asyncio
async def test_business_rules_and_mocked_llm_candidate_interpretation() -> None:
    settings = Settings(TEST_DATA_LLM_ENABLED=True, TEST_DATA_MAX_LLM_CALLS=2)
    candidate_output = LLMCandidateRulesOutput(
        rules=[
            BusinessRuleSpec(
                rule_id="rule_date_order",
                rule_type="date_before",
                description="Start date must precede end date",
                source_field="start_date",
                target_field="end_date",
                source="llm_candidate",
                approved=True,  # Engine must downgrade LLM output to approved=False!
            )
        ]
    )
    provider = MockLLMProvider(
        responses=[json.dumps(candidate_output.model_dump(mode="json"))]
    )
    llm_service = LLMService(settings, provider=provider)
    engine = BusinessRuleEngine(settings, llm_service=llm_service)

    fields = [
        FieldConstraintSpec(field_key="start_date", semantic_type="date"),
        FieldConstraintSpec(field_key="end_date", semantic_type="date"),
        FieldConstraintSpec(field_key="password", semantic_type="password", is_sensitive=True),
        FieldConstraintSpec(field_key="confirm_password", semantic_type="password", is_sensitive=True),
    ]
    candidates, calls, tokens = await engine.interpret_candidate_rules(
        requirements_text="Start date must be before end date",
        fields=fields,
    )
    assert calls == 1
    assert tokens > 0  # Mocked usage counter tracked without hitting live Groq
    assert len(candidates) == 1
    assert candidates[0].approved is False
    assert candidates[0].source == "llm_candidate"

    # Once approved, deterministic engine validates & constructs valid + violation rows
    approved_rule = candidates[0].model_copy(update={"approved": True})
    match_rule = BusinessRuleSpec(
        rule_id="pw_match",
        rule_type="fields_equal",
        description="Confirm password must match password",
        source_field="password",
        target_field="confirm_password",
        approved=True,
    )
    base = {
        "start_date": "2026-02-01",
        "end_date": "2026-01-01",
        "password": "secret://password",
        "confirm_password": "secret://confirm_password",
    }
    fixed, applied = engine.apply_rules_to_valid_row(base, [approved_rule, match_rule])
    assert fixed["end_date"] > fixed["start_date"]
    assert fixed["confirm_password"] == "secret://password"
    assert len(applied) == 2

    bad_date = engine.build_rule_violation_row(fixed, approved_rule)
    assert bad_date is not None
    ok, err = engine.validate_row_against_rule(bad_date, approved_rule)
    assert ok is False
    assert err is not None


def test_validator_detects_unintended_additional_violations() -> None:
    validator = TestDataValidator()
    fields = [
        FieldConstraintSpec(field_key="email", semantic_type="email", required=True),
        FieldConstraintSpec(field_key="qty", semantic_type="integer", required=True, min_value=1, max_value=10),
    ]
    # Intended invalid on email, but qty ALSO breaks (0 < 1) -> unintended violation detected!
    row = DatasetRowSchema(
        row_index=0,
        expected_validity="invalid",
        strategy_tag="invalid_test",
        values={"email": "not-an-email", "qty": 0},
        intended_violated_constraint="email:format",
    )
    report = validator.validate_dataset(fields=fields, rows=[row])
    assert report.unintended_violations_count >= 1


def test_unique_data_manager_and_runtime_data_resolver_credential_protection() -> None:
    mgr = UniqueDataManager(prefix="ZTEST", execution_id="exec12345", dataset_id="ds98765")
    u1 = mgr.generate_unique_id(key="item_name", deterministic_only=True)
    u2 = mgr.generate_unique_id(key="item_name", deterministic_only=True)
    assert u1 != u2
    assert u1.startswith("ZTEST_exec1234_ds98765_0001_")
    assert mgr.tracked_values() == [u1, u2]

    resolver = RuntimeDataResolver(
        dataset_values={"email": "arjun@example.com", "pw": "secret://user_pw"},
        credential_vault={"user_pw": "RawSecretValue!99"},
        captured_outputs={"order_id": "ORD-42"},
        unique_manager=mgr,
    )
    assert resolver.validate_step_references(
        [
            {"test_data_ref": "dataset://email"},
            {"test_data_ref": "dataset://pw"},
            {"test_data_ref": "unique://order"},
            {"test_data_ref": "capture://order_id"},
        ]
    ) == []

    val_pw, is_sens = resolver.resolve_step_input({"test_data_ref": "dataset://pw"})
    assert val_pw == "RawSecretValue!99"
    assert is_sens is True

    # Missing secret fails validation before step execution
    missing_resolver = RuntimeDataResolver(dataset_values={"pw": "secret://missing_pw"}, credential_vault={})
    errs = missing_resolver.validate_step_references([{"test_data_ref": "dataset://pw"}])
    assert len(errs) == 1


@pytest.mark.asyncio
async def test_dataset_reproducibility_versioning_approval_immutability_and_limits() -> None:
    settings = Settings(TEST_DATA_DEFAULT_SEED=777, TEST_DATA_MAX_DATASETS_PER_TEST=10)
    db1 = _make_memory_db()
    db2 = _make_memory_db()
    svc1 = TestDataService(db=db1, settings=settings)
    svc2 = TestDataService(db=db2, settings=settings)

    req = DatasetGenerationRequest(
        owner_id="owner-a",
        name="Repro Check",
        strategy="mixed",
        max_rows=6,
        explicit_fields=[
            FieldConstraintSpec(field_key="email", semantic_type="email", required=True),
            FieldConstraintSpec(field_key="password", semantic_type="password", is_sensitive=True, required=True),
            FieldConstraintSpec(field_key="qty", semantic_type="integer", required=True, min_value=1, max_value=5, step=1),
        ],
    )
    ds1 = await svc1.generate_dataset(req)
    ds2 = await svc2.generate_dataset(req)

    # Identical seed + inputs -> identical generated non-sensitive rows & fingerprint
    assert ds1.constraint_fingerprint == ds2.constraint_fingerprint
    assert [r.values for r in ds1.rows] == [r.values for r in ds2.rows]
    # Credential protection: raw secret never stored
    assert all(r.values["password"] == "secret://password" for r in ds1.rows)

    # Exceeding max_rows > TEST_DATA_MAX_DATASETS_PER_TEST raises ValidationError
    with pytest.raises(ValidationError, match="TEST_DATA_MAX_DATASETS_PER_TEST"):
        await svc1.generate_dataset(req.model_copy(update={"max_rows": 50}))

    # Draft edit works before approval, rejected after approval (immutability!)
    edited = svc1.edit_dataset(
        ds1.id,
        DatasetEditRequest(name="Repro Check Edited"),
        owner_id="owner-a",
    )
    assert edited.name == "Repro Check Edited"

    approved = svc1.approve_dataset(
        ds1.id,
        DatasetApprovalRequest(reviewer="qa-lead", comment="Verified"),
        owner_id="owner-a",
    )
    assert approved.approval_status == "approved"
    assert approved.approved_version_number == edited.current_version_number
    assert len(approved.versions) == 1
    assert approved.versions[0].is_immutable is True

    with pytest.raises(PlanApprovalError, match="immutable"):
        svc1.edit_dataset(
            ds1.id,
            DatasetEditRequest(name="Mutate Attempt"),
            owner_id="owner-a",
        )
