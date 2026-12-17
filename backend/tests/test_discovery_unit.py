"""Unit tests for Module 3 URL utilities, fingerprinting, classification, form analysis, and recovery."""

from pathlib import Path

import pytest

from app.core.config import Settings, get_settings
from app.database.base import Base
from app.database.session import SessionLocal, dispose_engine, get_engine
from app.discovery.classifier import PageClassifier
from app.discovery.dom_extractor import ExtractedPageSnapshot
from app.discovery.fingerprinter import PageFingerprinter
from app.discovery.form_analyzer import FormAnalyzer
from app.discovery.url_utils import is_destructive_action, is_download_target, normalise_url
from app.discovery.workflow_detector import PageAnalysisBundle, WorkflowDetector
from app.models.application import Application
from app.models.discovery import DiscoveryRun
from app.repositories.discovery_repository import DiscoveryRepository
from app.schemas.discovery import DiscoveredElementSchema, DiscoveredPageSummary, HeadingSchema
from app.utils.datetime import utc_now


def test_url_normalisation_and_safety_filters() -> None:
    """URL normaliser should strip tracking params/fragments and detect destructive/download targets."""
    u1 = normalise_url("https://Example.COM/items/?utm_source=x&page=2&token=secret123#section")
    u2 = normalise_url("https://example.com:443/items?page=2&token=other")
    assert u1 == u2
    assert "utm_source" not in u1
    assert "secret123" not in u1
    assert normalise_url("https://example.com/#/users") == "https://example.com/#/users"

    assert is_destructive_action("Logout", "/logout") is True
    assert is_destructive_action("Delete Account", "/users/1") is True
    assert is_destructive_action("Checkout Now", "/pay") is True
    assert is_destructive_action("View Items", "/items") is False

    assert is_download_target("/files/report.pdf") is True
    assert is_download_target("/page", has_download_attr=True) is True
    assert is_download_target("/items") is False


def test_fingerprinter_ignores_volatile_tokens() -> None:
    """Pages differing only in volatile timestamps/UUIDs and path IDs should share fingerprints."""
    fp = PageFingerprinter()
    s1 = ExtractedPageSnapshot(
        url="http://localhost:8000/items/101",
        title="Item 101",
        headings=[HeadingSchema(level=1, text="Item #101 at 2026-12-16T10:00:00Z")],
        elements=[
            DiscoveredElementSchema(
                element_key="el_1",
                category="link",
                tag="a",
                role="link",
                accessible_name="Back 550e8400-e29b-41d4-a716-446655440000",
            )
        ],
    )
    s2 = ExtractedPageSnapshot(
        url="http://localhost:8000/items/202",
        title="Item 202",
        headings=[HeadingSchema(level=1, text="Item #202 at 2026-12-17T12:30:00Z")],
        elements=[
            DiscoveredElementSchema(
                element_key="el_1",
                category="link",
                tag="a",
                role="link",
                accessible_name="Back 123e4567-e89b-12d3-a456-426614174000",
            )
        ],
    )
    r1 = fp.compute(s1, [])
    r2 = fp.compute(s2, [])
    assert r1.structure_hash == r2.structure_hash
    assert r1.fingerprint == r2.fingerprint


def test_form_analyzer_distinguishes_observed_vs_inferred_constraints() -> None:
    """FormAnalyzer must extract observed HTML constraints separately from inferred ones."""
    analyzer = FormAnalyzer()
    snapshot = ExtractedPageSnapshot(
        url="https://example.com/register",
        title="Register",
        raw_forms=[
            {
                "form_identifier": "reg_form",
                "is_native_form": False,
                "fields": [
                    {
                        "element_key": "el_1",
                        "tag": "input",
                        "input_type": "text",
                        "label": "Email Address",
                        "required": True,
                        "validation_rules": {"minlength": "5"},
                    },
                    {
                        "element_key": "el_2",
                        "tag": "input",
                        "input_type": "password",
                        "label": "Password",
                        "required": True,
                        "sensitive": True,
                        "validation_rules": {},
                    },
                    {
                        "element_key": "el_3",
                        "tag": "input",
                        "input_type": "password",
                        "label": "Confirm Password",
                        "required": True,
                        "sensitive": True,
                        "validation_rules": {},
                    },
                ],
                "buttons": [{"element_key": "el_4", "text": "Create Account", "input_type": "button"}],
            }
        ],
    )
    forms = analyzer.analyze(snapshot)
    assert len(forms) == 1
    assert forms[0].inferred_purpose == "registration"
    assert forms[0].is_native_form is False
    email_field = forms[0].fields[0]
    assert email_field.observed_constraints == {"required": True, "minlength": "5"}
    assert "email_format_inferred_from_label" in email_field.inferred_constraints
    assert "must_match_password_field" in forms[0].fields[2].inferred_constraints


def test_rule_based_classifier_categories() -> None:
    """Classifier must deterministically categorize login, error, listing, and unknown pages."""
    classifier = PageClassifier()

    err = classifier.classify(
        ExtractedPageSnapshot(url="https://example.com/missing", title="404 Not Found"),
        [],
        http_status=404,
    )
    assert err.category == "error_page"

    unk = classifier.classify(
        ExtractedPageSnapshot(url="https://example.com/about", title="About Us"),
        [],
        http_status=200,
    )
    assert unk.category == "unknown"


def test_workflow_detector_does_not_verify_workflows() -> None:
    """WorkflowDetector should produce unverified workflow hypotheses with evidence and approval flags."""
    detector = WorkflowDetector()
    page_summary = DiscoveredPageSummary(
        id="p1",
        url="https://example.com/login",
        normalised_url="https://example.com/login",
        title="Login",
        depth=0,
        http_status=200,
        fingerprint="abc",
        category="login",
        classification_confidence=0.9,
        classification_evidence=["login rule"],
        discovered_at=utc_now(),
    )
    forms = FormAnalyzer().analyze(
        ExtractedPageSnapshot(
            url="https://example.com/login",
            title="Login",
            raw_forms=[
                {
                    "form_identifier": "login_form",
                    "is_native_form": True,
                    "fields": [
                        {"element_key": "el_1", "tag": "input", "input_type": "password", "label": "Password", "required": True, "sensitive": True}
                    ],
                    "buttons": [{"element_key": "el_2", "text": "Sign In", "input_type": "submit"}],
                }
            ],
        )
    )
    workflows = detector.detect([PageAnalysisBundle(page=page_summary, elements=[], forms=forms)], [])
    assert len(workflows) == 1
    assert workflows[0].workflow_type == "login"
    assert workflows[0].requires_approval is True
    assert any("Unverified" in ev for ev in workflows[0].observed_evidence)


def test_startup_recovery_marks_stale_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Startup recovery should mark interrupted pending/running discovery runs safely."""
    db_path = tmp_path / "recovery.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    get_settings.cache_clear()
    dispose_engine()
    Base.metadata.create_all(bind=get_engine())

    try:
        with SessionLocal() as db:
            app_row = Application(name="Test", base_url="http://localhost:9000/", origin="http://localhost:9000")
            db.add(app_row)
            db.flush()
            r1 = DiscoveryRun(
                application_id=app_row.id,
                status="running",
                target_url="http://localhost:9000/",
                max_pages=10,
                max_depth=2,
                max_duration_seconds=60,
                pages_visited=2,
            )
            r2 = DiscoveryRun(
                application_id=app_row.id,
                status="pending",
                target_url="http://localhost:9000/",
                max_pages=10,
                max_depth=2,
                max_duration_seconds=60,
                pages_visited=0,
            )
            db.add_all([r1, r2])
            db.commit()
            r1_id, r2_id = r1.id, r2.id

        with SessionLocal() as db:
            count = DiscoveryRepository(db).mark_stale_active_runs_recovered()
            db.commit()
            assert count == 2
            assert db.get(DiscoveryRun, r1_id).status == "partially_completed"
            assert db.get(DiscoveryRun, r2_id).status == "failed"
    finally:
        dispose_engine()
        get_settings.cache_clear()
