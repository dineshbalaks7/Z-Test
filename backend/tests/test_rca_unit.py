"""Comprehensive unit tests for Module 10 AI-Powered Root Cause Analysis (0 Groq tokens)."""

from datetime import timedelta
import json
from pathlib import Path
import uuid

import pytest

from app.core.config import Settings, get_settings
from app.core.exceptions import LLMRateLimitError, LLMStructuredOutputError, LLMTimeoutError
from app.core.storage import ensure_storage_directories
from app.database.base import Base
from app.database.session import SessionLocal, dispose_engine, get_engine
from app.llm.mock_provider import MockLLMProvider
from app.llm.service import LLMCallBudget, LLMService
from app.models.application import Application
from app.models.discovery import DiscoveryRun
from app.models.evidence import (
    CollectedConsoleEvent,
    CollectedNetworkEvent,
    EvidenceArtifact,
    EvidenceSession,
)
from app.models.execution import (
    FailureClassification,
    TestAssertionExecution as TestAssertionExecutionModel,
    TestCaseExecution as TestCaseExecutionModel,
    TestExecution as TestExecutionModel,
    TestStepExecution as TestStepExecutionModel,
)
from app.models.planning import TestPlan as TestPlanModel, TestPlanVersion as TestPlanVersionModel
from app.models.rca import DefectDraft, PotentialDuplicateDefect
from app.rca import RCAService
from app.rca.classifier import FailureClassifier, HypothesisGenerator
from app.rca.defect_draft_and_cache import (
    AnalysisCacheManager,
    DefectDraftGenerator,
    RCAMetricsCalculator,
    evaluate_labelled_rca_benchmark,
)
from app.rca.evaluators import EvidenceStrengthEvaluator, SeverityEvaluator
from app.rca.fingerprint_and_duplicates import (
    FailureFingerprintGenerator,
    PotentialDuplicateDetector,
)
from app.rca.llm_analyzer import LLMAnalysisService
from app.rca.rule_engine import DeterministicRuleEngine
from app.rca.validator import EvidenceValidator
from app.schemas.rca import (
    FailureContextSchema,
    LLMHypothesisItem,
    LLMInvestigationRecItem,
    LLMObsFactInput,
    LLMRCAAnalysisOutput,
    RCAEvidenceItemSchema,
    ReviewAnalysisRequest,
    ReviewSeverityRequest,
)
from app.utils.datetime import utc_now


@pytest.fixture
def rca_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    db_path = tmp_path / "rca_unit.db"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("RCA_ENABLED", "true")
    monkeypatch.setenv("RCA_RULE_ENGINE_ENABLED", "true")
    monkeypatch.setenv("RCA_LLM_ENABLED", "true")
    monkeypatch.setenv("RCA_MAX_LLM_CALLS_PER_FAILURE", "1")
    monkeypatch.setenv("RCA_MAX_LLM_CALLS_PER_EXECUTION", "5")
    monkeypatch.setenv("AGENT_MAX_LLM_CALLS", "10")
    monkeypatch.setenv("RCA_CACHE_ENABLED", "true")
    monkeypatch.setenv("RCA_DUPLICATE_DETECTION_ENABLED", "true")
    monkeypatch.setenv("RCA_HUMAN_REVIEW_ENABLED", "true")

    get_settings.cache_clear()
    dispose_engine()
    settings = get_settings()
    ensure_storage_directories(settings)
    Base.metadata.create_all(bind=get_engine())
    return settings


def _make_base_ctx(
    *,
    execution_id: str = "exec1",
    test_case_id: str = "tc1",
    outcome: str = "failed",
    application_version: str | None = "1.0.0",
) -> FailureContextSchema:
    return FailureContextSchema(
        execution_id=execution_id,
        test_case_id=test_case_id,
        test_case_title="Verify Checkout Submission",
        application_id="app1",
        application_version=application_version,
        environment="testing",
        original_test_objective="Ensure checkout submission saves order.",
        approved_requirement_refs=["REQ-CHECKOUT-01"],
        approved_business_importance="high",
        original_test_outcome=outcome,
        expected_result="HTTP 201 returned and confirmation displayed",
        actual_observed_result="Order confirmation assertion failed",
        evidence_items={},
        valid_evidence_ids=[],
        context_fingerprint=uuid.uuid4().hex,
    )


def _seed_execution_with_case(
    *,
    owner_id: str = "owner_a",
    outcome: str = "failed",
    http_status: int | None = 500,
    status_category: str = "unexpected_http_error",
    expected_status: int | None = None,
    endpoint_path: str = "/api/orders/12345",
    console_type: str | None = None,
    console_msg: str | None = None,
    assertion_type: str = "http_status",
    assertion_status: str = "failed",
    assertion_msg: str = "Expected 200 but observed 500",
    step_failure_category: str | None = None,
    step_error_code: str | None = None,
    contradictory_ui_banner: bool = False,
) -> tuple[str, str, dict[str, str]]:
    exec_id = uuid.uuid4().hex
    app_id = uuid.uuid4().hex
    disc_id = uuid.uuid4().hex
    plan_id = uuid.uuid4().hex
    ver_id = uuid.uuid4().hex
    tc_id = f"tc_{uuid.uuid4().hex[:6]}"
    ev_sess_id = uuid.uuid4().hex
    ids: dict[str, str] = {}

    with SessionLocal() as db:
        base_url = "http://127.0.0.1:9999"
        app_row = db.query(Application).filter(Application.base_url == base_url).first()
        if app_row is None:
            app_row = Application(
                id=app_id,
                name="Unit Test App",
                base_url=base_url,
                origin=base_url,
            )
            db.add(app_row)
            db.flush()
        else:
            app_id = app_row.id

        disc_row = DiscoveryRun(
            id=disc_id,
            application_id=app_id,
            target_url=base_url,
            status="completed",
            max_pages=10,
            max_depth=2,
            max_duration_seconds=60,
        )
        db.add(disc_row)
        db.flush()

        plan_row = TestPlanModel(
            id=plan_id,
            application_id=app_id,
            discovery_run_id=disc_id,
            owner_id=owner_id,
            name="RCA Unit Plan",
            requirements_text="Verify checkout order persistence and error handling",
            status="approved",
        )
        db.add(plan_row)
        db.flush()

        ver_row = TestPlanVersionModel(
            id=ver_id,
            test_plan_id=plan_id,
            version_number=1,
            approved_by="qa",
            snapshot_json={
                "business_importance": "high",
                "test_cases": [
                    {
                        "id": tc_id,
                        "title": "Checkout Order Case",
                        "description": "Validate checkout order endpoint",
                        "requirement_ids": ["REQ-ORD-01"],
                        "expected_result": "Expected valid application state",
                        "approved_expected_http_statuses": [expected_status] if expected_status else [],
                    }
                ],
            },
        )
        db.add(ver_row)
        db.flush()

        ex_row = TestExecutionModel(
            id=exec_id,
            application_id=app_id,
            test_plan_id=plan_id,
            approved_version_id=ver_id,
            approved_version_number=1,
            owner_id=owner_id,
            thread_id=f"thread_{exec_id}",
            status="failed",
        )
        db.add(ex_row)
        db.flush()

        tce = TestCaseExecutionModel(
            execution_id=exec_id,
            test_case_id=tc_id,
            title="Checkout Order Case",
            order_index=0,
            outcome=outcome,
        )
        db.add(tce)
        db.flush()

        step = TestStepExecutionModel(
            execution_id=exec_id,
            test_case_execution_id=tce.id,
            test_case_id=tc_id,
            idempotency_key=f"step_{uuid.uuid4().hex}",
            step_order=0,
            action="click",
            status="failed" if step_failure_category else "passed",
            error_code=step_error_code,
            error_message=assertion_msg if step_failure_category else None,
        )
        db.add(step)
        db.flush()
        ids["step"] = f"step_{step.id}"

        if step_failure_category:
            fcls = FailureClassification(
                execution_id=exec_id,
                test_case_execution_id=tce.id,
                step_order=0,
                category=step_failure_category,
                is_application_defect=(step_failure_category == "assertion_failure"),
                message="Step failure classified by Module 5/6",
            )
            db.add(fcls)
            db.flush()
            ids["fcls"] = f"fcls_{fcls.id}"

        asrt = TestAssertionExecutionModel(
            execution_id=exec_id,
            test_case_execution_id=tce.id,
            test_case_id=tc_id,
            idempotency_key=f"asrt_{uuid.uuid4().hex}",
            assertion_id="asrt_1",
            assertion_type=assertion_type,
            status=assertion_status,
            expected_value_json=str(expected_status or "200"),
            actual_value_json=str(http_status or assertion_msg),
            failure_reason=assertion_msg if assertion_status == "failed" else None,
            message=assertion_msg,
            requirement_id="REQ-ORD-01",
            critical=True,
        )
        db.add(asrt)
        db.flush()
        ids["assert"] = f"assert_{asrt.id}"

        if contradictory_ui_banner:
            asrt_ui = TestAssertionExecutionModel(
                execution_id=exec_id,
                test_case_execution_id=tce.id,
                test_case_id=tc_id,
                idempotency_key=f"asrt_{uuid.uuid4().hex}",
                assertion_id="asrt_ui_ok",
                assertion_type="text_visible",
                status="passed",
                expected_value_json="Settings Saved OK",
                actual_value_json="Settings Saved OK",
                requirement_id="REQ-ORD-01",
                critical=False,
            )
            db.add(asrt_ui)
            db.flush()
            ids["assert_ui"] = f"assert_{asrt_ui.id}"

        ev_sess = EvidenceSession(
            id=ev_sess_id,
            execution_id=exec_id,
            application_id=app_id,
            owner_id=owner_id,
            status="finalised",
        )
        db.add(ev_sess)
        db.flush()

        if http_status is not None or status_category == "transport_failure":
            net = CollectedNetworkEvent(
                evidence_session_id=ev_sess_id,
                execution_id=exec_id,
                application_id=app_id,
                owner_id=owner_id,
                test_case_id=tc_id,
                request_id="req_1",
                method="POST",
                sanitised_url=f"http://127.0.0.1:9999{endpoint_path}",
                endpoint_path=endpoint_path,
                resource_type="fetch",
                status_code=http_status,
                status_category=status_category,
                duration_ms=42.5,
                failure_reason="net::ERR_CONNECTION_REFUSED" if status_category == "transport_failure" else None,
                timestamp=utc_now(),
            )
            db.add(net)
            db.flush()
            ids["net"] = f"net_{net.id}"

        if console_type and console_msg:
            con = CollectedConsoleEvent(
                evidence_session_id=ev_sess_id,
                execution_id=exec_id,
                application_id=app_id,
                owner_id=owner_id,
                test_case_id=tc_id,
                event_type=console_type,
                message=console_msg,
                first_seen_at=utc_now(),
                last_seen_at=utc_now(),
            )
            db.add(con)
            db.flush()
            ids["con"] = f"con_{con.id}"

        db.commit()
    return exec_id, tc_id, ids


def test_deterministic_rules_http_5xx_vs_expected_400_and_js_error(rca_settings: Settings) -> None:
    engine = DeterministicRuleEngine(rca_settings)

    # 1. Unexpected HTTP 500 -> backend_api_failure
    ctx_500 = _make_base_ctx()
    ctx_500.relevant_network_events = [
        {
            "evidence_id": "net_1",
            "method": "POST",
            "endpoint_path": "/api/orders",
            "status_code": 500,
            "status_category": "unexpected_http_error",
        }
    ]
    ctx_500.evidence_items["net_1"] = RCAEvidenceItemSchema(
        evidence_id="net_1",
        evidence_kind="network_event",
        summary="POST /api/orders -> 500",
        attributes={"status_code": 500, "endpoint_path": "/api/orders", "status_category": "unexpected_http_error"},
    )
    ctx_500.valid_evidence_ids = ["net_1"]
    r_500 = engine.evaluate(ctx_500)
    assert any("backend_api_failure" in rr.failure_categories for rr in r_500)

    # 2. Expected HTTP 400 in negative test -> must NOT trigger unexpected 4xx defect!
    ctx_400 = _make_base_ctx(outcome="failed")
    ctx_400.expected_http_errors = [
        {
            "evidence_id": "net_exp",
            "method": "POST",
            "endpoint_path": "/api/validate-bad",
            "status_code": 400,
            "status_category": "expected_http_error",
        }
    ]
    ctx_400.failed_assertions = [
        {
            "evidence_id": "assert_1",
            "assertion_type": "text_visible",
            "expected_value": "Invalid input message",
            "actual_value": "Blank banner",
            "failure_reason": "Validation message text missing",
        }
    ]
    r_400 = engine.evaluate(ctx_400)
    cats_400 = {c for rr in r_400 for c in rr.failure_categories}
    assert "backend_api_failure" not in cats_400

    # 3. Unhandled JS pageerror -> frontend_failure
    ctx_js = _make_base_ctx()
    ctx_js.relevant_console_errors = [
        {
            "evidence_id": "con_1",
            "event_type": "pageerror",
            "message": "ReferenceError: saveOrder is not defined",
        }
    ]
    r_js = engine.evaluate(ctx_js)
    assert any("frontend_failure" in rr.failure_categories for rr in r_js)

    # 4. Automation error -> automation_failure only
    ctx_auto = _make_base_ctx(outcome="automation_error")
    ctx_auto.failed_steps = [{"evidence_id": "step_1", "action": "click", "error_code": "LOCATOR_NOT_FOUND"}]
    r_auto = engine.evaluate(ctx_auto)
    assert [c for rr in r_auto for c in rr.failure_categories] == ["automation_failure"]


def test_deterministic_rules_transport_persistence_performance_and_insufficient(rca_settings: Settings) -> None:
    engine = DeterministicRuleEngine(rca_settings)

    # Network transport failure
    ctx_net = _make_base_ctx()
    ctx_net.relevant_network_events = [
        {
            "evidence_id": "net_t",
            "method": "GET",
            "endpoint_path": "/api/data",
            "status_code": None,
            "status_category": "transport_failure",
            "failure_reason": "ERR_CONNECTION_REFUSED",
        }
    ]
    assert any("network_failure" in rr.failure_categories for rr in engine.evaluate(ctx_net))

    # Persistence failure after reload
    ctx_pers = _make_base_ctx()
    ctx_pers.failed_assertions = [
        {
            "evidence_id": "assert_p",
            "assertion_type": "record_persisted_after_reload",
            "expected_value": "Order #42",
            "actual_value": "Missing after page reload",
            "failure_reason": "Created record vanished after reload",
        }
    ]
    r_pers = engine.evaluate(ctx_pers)
    assert any("persistence_behaviour_failure" in rr.failure_categories for rr in r_pers)

    # Performance failure
    ctx_perf = _make_base_ctx()
    ctx_perf.failed_assertions = [
        {
            "evidence_id": "assert_ms",
            "assertion_type": "http_response_duration",
            "expected_value": "<= 500ms",
            "actual_value": "2400ms",
            "failure_reason": "Response threshold exceeded",
        }
    ]
    assert any("performance_failure" in rr.failure_categories for rr in engine.evaluate(ctx_perf))

    # Insufficient evidence negative control -> unknown_failure & insufficient strength
    ctx_empty = _make_base_ctx()
    r_empty = engine.evaluate(ctx_empty)
    cls_res = FailureClassifier().classify(ctx_empty, r_empty)
    assert cls_res["categories"] == ["unknown_failure"]
    strength = EvidenceStrengthEvaluator.evaluate(
        ctx=ctx_empty,
        categories=cls_res["categories"],
        observed_facts=cls_res["observed_facts"],
        hypotheses=[],
    )
    assert strength == "insufficient"


def test_evidence_validator_rejects_fabricated_cross_execution_and_semantic_mismatch(rca_settings: Settings) -> None:
    exec1, _, ids1 = _seed_execution_with_case(owner_id="owner_a", http_status=500, endpoint_path="/api/pay")
    exec2, _, ids2 = _seed_execution_with_case(owner_id="owner_a", http_status=200, endpoint_path="/api/other")

    ctx = _make_base_ctx(execution_id=exec1)
    ctx.valid_evidence_ids = [ids1["net"], ids1["assert"]]
    ctx.evidence_items = {
        ids1["net"]: RCAEvidenceItemSchema(
            evidence_id=ids1["net"],
            evidence_kind="network_event",
            summary="POST /api/pay -> 500",
            attributes={"status_code": 500, "endpoint_path": "/api/pay", "status_category": "unexpected_http_error"},
        ),
        ids1["assert"]: RCAEvidenceItemSchema(
            evidence_id=ids1["assert"],
            evidence_kind="assertion",
            summary="Assertion failed",
            attributes={"assertion_type": "http_status"},
        ),
    }

    llm_out = LLMRCAAnalysisOutput(
        abstain=False,
        failure_categories=["backend_api_failure"],
        suspected_layers=["backend_api"],
        observed_facts=[
            # 1. Valid fact
            LLMObsFactInput(
                statement="POST /api/pay returned HTTP 500",
                observed_layer="backend_api",
                evidence_ids=[ids1["net"]],
                cited_http_status=500,
                cited_endpoint_path="/api/pay",
            ),
            # 2. Fabricated evidence ID + cross-execution ID!
            LLMObsFactInput(
                statement="Payment service failed with fabricated log",
                observed_layer="backend_api",
                evidence_ids=["net_fake_999", ids2["net"]],
            ),
            # 3. Semantic mismatch: claims status 404 when net_1 actually has status 500!
            LLMObsFactInput(
                statement="API returned HTTP 404 on /api/wrong",
                observed_layer="backend_api",
                evidence_ids=[ids1["net"]],
                cited_http_status=404,
                cited_endpoint_path="/api/wrong",
            ),
            # 4. Internal DB/code claim stated as observed fact -> must be downgraded!
            LLMObsFactInput(
                statement="SQL syntax error at src/order_repo.py line 88",
                observed_layer="database_or_persistence",
                evidence_ids=[ids1["net"]],
            ),
        ],
        hypotheses=[
            LLMHypothesisItem(
                description="Backend payment processor threw an unhandled error.",
                suspected_failure_layer="backend_api",
                supporting_evidence_ids=[ids1["net"], "hypothetical_bad_id"],
                missing_evidence=["Backend server logs"],
                recommended_verification_steps=["Check server logs"],
            )
        ],
        investigation_recommendations=[],
    )

    validator = EvidenceValidator(rca_settings)
    with SessionLocal() as db:
        facts, hyps, _, report = validator.validate_llm_output(db, ctx=ctx, llm_out=llm_out)

    assert "net_fake_999" in report.fabricated_evidence_ids
    assert ids2["net"] in report.cross_execution_rejected_ids
    assert len(report.semantic_mismatches) >= 2
    assert len(report.downgraded_claims) >= 1
    assert report.passed is False
    assert report.requires_human_review is True
    # Only the genuinely valid factual claim remains in observed_facts!
    assert len(facts) == 1
    assert facts[0].evidence_ids == [ids1["net"]]
    # Fabricated ID was stripped from hypothesis supporting_evidence_ids
    assert any(h.supporting_evidence_ids == [ids1["net"]] for h in hyps)
    # Downgraded internal claim turned into hypothesis
    assert any("Downgraded" in h.description for h in hyps)


@pytest.mark.asyncio
async def test_llm_analyzer_handles_timeout_rate_limit_invalid_json_and_abstention(
    rca_settings: Settings,
) -> None:
    ctx = _make_base_ctx()
    ctx.valid_evidence_ids = ["assert_1"]

    # Invalid JSON -> graceful None return without raising
    provider_bad_json = MockLLMProvider(responses=["not-json{"])
    svc_bad = LLMAnalysisService(rca_settings, LLMService(rca_settings, provider=provider_bad_json))
    out, _, err = await svc_bad.analyze(ctx=ctx, rule_results=[], budget=LLMCallBudget(max_calls=1))
    assert out is None and err is not None

    # Timeout -> graceful fallback
    provider_timeout = MockLLMProvider(responses=[LLMTimeoutError("Groq timeout"), LLMTimeoutError("Groq timeout")])
    svc_to = LLMAnalysisService(rca_settings, LLMService(rca_settings, provider=provider_timeout))
    out, _, err = await svc_to.analyze(ctx=ctx, rule_results=[], budget=LLMCallBudget(max_calls=2))
    assert out is None and "timeout" in (err or "").lower()

    # Rate limit -> graceful fallback
    provider_rl = MockLLMProvider(responses=[LLMRateLimitError("Groq 429 rate limited"), LLMRateLimitError("Groq 429 rate limited")])
    svc_rl = LLMAnalysisService(rca_settings, LLMService(rca_settings, provider=provider_rl))
    out, _, err = await svc_rl.analyze(ctx=ctx, rule_results=[], budget=LLMCallBudget(max_calls=2))
    assert out is None and err is not None

    # Valid abstention output -> parsed cleanly
    abstain_json = json.dumps(
        {
            "abstain": True,
            "abstention_reason": "Evidence contains conflicting telemetry without network trace.",
            "failure_categories": ["unknown_failure"],
            "suspected_layers": ["unknown"],
            "observed_facts": [],
            "hypotheses": [],
            "missing_evidence": ["Server logs"],
            "investigation_recommendations": [],
            "uncertainty_notes": [],
        }
    )
    provider_abstain = MockLLMProvider(responses=[abstain_json])
    svc_abs = LLMAnalysisService(rca_settings, LLMService(rca_settings, provider=provider_abstain))
    out, usage, err = await svc_abs.analyze(ctx=ctx, rule_results=[], budget=LLMCallBudget(max_calls=1))
    assert err is None and out is not None
    assert out.abstain is True
    assert usage["calls_used"] == 1


@pytest.mark.asyncio
async def test_rca_service_end_to_end_cache_invalidation_review_and_duplicates(rca_settings: Settings) -> None:
    exec_1, tc_1, ids_1 = _seed_execution_with_case(
        owner_id="owner_x",
        http_status=500,
        endpoint_path="/api/orders/1001",
        contradictory_ui_banner=True,
    )
    exec_2, tc_2, _ = _seed_execution_with_case(
        owner_id="owner_x",
        http_status=500,
        endpoint_path="/api/orders/2002",
        contradictory_ui_banner=True,
    )
    # Unrelated different endpoint + failure category to guard against false duplicates
    exec_3, tc_3, _ = _seed_execution_with_case(
        owner_id="owner_x",
        http_status=None,
        status_category="transport_failure",
        endpoint_path="/api/billing/invoices",
        assertion_type="text_visible",
        assertion_msg="Network refused on billing",
    )

    llm_resp = {
        "abstain": False,
        "failure_categories": ["backend_api_failure", "frontend_failure"],
        "suspected_layers": ["backend_api", "frontend_application_logic"],
        "observed_facts": [
            {
                "statement": "POST /api/orders/1001 returned HTTP 500 while UI reported Settings Saved OK.",
                "observed_layer": "backend_api",
                "evidence_ids": [ids_1["net"]],
                "cited_http_status": 500,
                "cited_endpoint_path": "/api/orders/1001",
                "cited_event_type": None,
            }
        ],
        "hypotheses": [
            {
                "description": "Frontend confirmation handler ignored non-2xx HTTP 500 response status.",
                "suspected_failure_layer": "frontend_application_logic",
                "supporting_evidence_ids": [ids_1["net"], ids_1["assert_ui"]],
                "contradicting_evidence_ids": [],
                "missing_evidence": ["Client fetch handler logs"],
                "recommended_verification_steps": ["Check response.ok handling before showing toast."],
            }
        ],
        "missing_evidence": ["Server API logs"],
        "investigation_recommendations": [
            {
                "title": "Verify fetch().then error handling",
                "action_description": "Ensure HTTP >= 400 triggers error UI instead of success toast.",
                "target_layer": "frontend_application_logic",
                "supporting_evidence_ids": [ids_1["net"]],
            }
        ],
        "uncertainty_notes": ["UI banner passed despite HTTP 500"],
    }
    mock_provider = MockLLMProvider(responses=[llm_resp, llm_resp, llm_resp])
    service = RCAService(rca_settings, llm_service=LLMService(rca_settings, provider=mock_provider))

    with SessionLocal() as db:
        a1 = await service.analyze_test_case_failure(
            db,
            execution_id=exec_1,
            test_case_id=tc_1,
            owner_id="owner_x",
            application_version="1.0.0",
        )
        assert a1.llm_used is True
        assert a1.evidence_strength == "contradictory"
        assert a1.verified_causes_json == []  # Never auto-verified!
        assert a1.defect_draft is not None
        assert a1.defect_draft.reproduction_status == "pending_reproduction"

        # Cache hit check when analyzing exec_2? Wait: exec_2 has a different application_id in seed!
        # Let's re-run exec_1 with same version -> idempotency returns same analysis,
        # while changing application_version creates new immutable version with cache MISS (LLM invoked again)!
        a1_v2 = await service.analyze_test_case_failure(
            db,
            execution_id=exec_1,
            test_case_id=tc_1,
            owner_id="owner_x",
            trigger_source="reanalysis",
            application_version="2.0.0",
        )
        assert a1_v2.version_number == 2
        assert a1_v2.cache_hit is False
        assert len(mock_provider.calls) == 2

        # Fingerprint normalisation across numeric IDs (/orders/1001 vs /orders/2002)
        fp_gen = FailureFingerprintGenerator()
        assert fp_gen.normalise_endpoint("/api/orders/1001") == fp_gen.normalise_endpoint("/api/orders/2002")

        # Duplicate detector on same application_id matches orders/{id} drafts without auto-merging,
        # and does NOT falsely match unrelated billing failure
        a2 = await service.analyze_test_case_failure(
            db,
            execution_id=exec_2,
            test_case_id=tc_2,
            owner_id="owner_x",
            application_version="1.0.0",
            allow_llm=False,
        )
        assert a2.defect_draft is not None
        assert a2.defect_draft.failure_fingerprint == a1.defect_draft.failure_fingerprint
        dups_for_a2 = (
            db.query(PotentialDuplicateDefect)
            .filter(PotentialDuplicateDefect.source_defect_draft_id == a2.defect_draft.id)
            .all()
        )
        assert len(dups_for_a2) >= 1
        assert any(
            d.match_type == "exact_fingerprint" and d.candidate_defect_draft_id == a1.defect_draft.id
            for d in dups_for_a2
        )
        assert db.query(DefectDraft).filter(DefectDraft.owner_id == "owner_x").count() >= 2

        a3 = await service.analyze_test_case_failure(
            db,
            execution_id=exec_3,
            test_case_id=tc_3,
            owner_id="owner_x",
            application_version="1.0.0",
            allow_llm=False,
        )
        assert a3.defect_draft is not None
        assert a1.defect_draft.failure_fingerprint != a3.defect_draft.failure_fingerprint
        dups_for_a3 = (
            db.query(PotentialDuplicateDefect)
            .filter(PotentialDuplicateDefect.source_defect_draft_id == a3.defect_draft.id)
            .all()
        )
        assert dups_for_a3 == []

        # Severity override & human verification audit trail
        sev_over = service.review_severity(
            db,
            analysis_id=a1.id,
            payload=ReviewSeverityRequest(
                severity="critical",
                priority="p1_immediate",
                reviewer="qa_lead",
                reason="Confirmed checkout order loss impact in staging",
            ),
            owner_id="owner_x",
        )
        assert sev_over.override_severity == "critical"
        assert sev_over.is_provisional is False

        rev = service.review_analysis(
            db,
            analysis_id=a1.id,
            payload=ReviewAnalysisRequest(
                decision="verified",
                reviewer="qa_lead",
                comment="Verified against server log and fetch handler",
                verified_cause_description="Fetch handler ignored HTTP 500 response status",
            ),
            owner_id="owner_x",
        )
        assert rev.review_status == "verified"
        assert len(rev.verified_causes_json) == 1
        assert rev.defect_draft is not None
        assert rev.defect_draft.review_status == "approved"

        metrics = RCAMetricsCalculator.compute(db, owner_id="owner_x")
        assert metrics.total_eligible_failures >= 3
        assert metrics.verified_root_cause_count >= 1
        assert metrics.human_reviewed_analysis_count >= 1


def test_metrics_zero_denominator_safe_and_labelled_benchmark(rca_settings: Settings) -> None:
    with SessionLocal() as db:
        empty_metrics = RCAMetricsCalculator.compute(db, owner_id="nobody")
    assert empty_metrics.average_analysis_duration_ms == 0.0
    assert empty_metrics.total_eligible_failures == 0

    report = evaluate_labelled_rca_benchmark(
        [
            {
                "expected_category": "backend_api_failure",
                "predicted_categories": ["backend_api_failure"],
                "expected_layer": "backend_api",
                "predicted_layers": ["backend_api"],
                "total_refs": 2,
                "valid_refs": 2,
                "total_claims": 1,
                "unsupported_claims": 0,
                "dup_tp": 1,
                "dup_fp": 0,
                "dup_fn": 0,
            },
            {
                "expected_category": "unknown_failure",
                "predicted_categories": ["unknown_failure"],
                "expected_layer": "unknown",
                "predicted_layers": ["unknown"],
                "expect_abstention": True,
                "predicted_inconclusive": True,
                "total_refs": 0,
                "valid_refs": 0,
                "total_claims": 0,
                "unsupported_claims": 0,
            },
        ]
    )
    assert report.total_labelled_cases == 2
    assert report.category_accuracy == 1.0
    assert report.layer_accuracy == 1.0
    assert report.appropriate_abstention_rate == 1.0
    assert report.duplicate_precision == 1.0
