"""Local product APIs. All execution reads are scoped to the local owner and application."""
import asyncio
import io
import json
import time
import re
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from sqlalchemy import update
from langgraph.graph import StateGraph, START, END
from typing_extensions import TypedDict

from app.database.session import get_db, SessionLocal
from app.api.v1.endpoints.execution import _resolve_owner_id, _get_execution_service
from app.core.security import validate_target_url_policy, sanitise_url
from app.models import Application, TestExecution, TestCaseExecution, TestPlanVersion, DefectDraft, RootCauseAnalysis, EvidenceArtifact
from app.models.workspace import Conversation, ActionApproval
from app.repositories.application_repository import ApplicationRepository
from app.services.insights_service import execution_insights, owned_execution, public_record
from app.schemas.execution import StartExecutionRequest
from app.evidence.redaction import RedactionService

router = APIRouter(prefix="/workspace", tags=["Product workspace"])


def settings(request: Request):
    return request.app.state.settings


def enabled(value):
    if not value:
        raise HTTPException(503, "This feature is disabled by configuration")


class ConversationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    application_id: str = Field(min_length=1, max_length=64)
    execution_id: str = Field(min_length=1, max_length=64)


class MessageRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    message: str = Field(min_length=1, max_length=4000)


@router.get('/conversations')
def conversations(application_id: str, owner: str = Depends(_resolve_owner_id), db: Session = Depends(get_db)):
    return [public_record(c) for c in db.query(Conversation).filter_by(application_id=application_id, owner_id=owner).limit(30)]


@router.post('/conversations', status_code=201)
def new_conversation(payload: ConversationRequest, request: Request, owner: str = Depends(_resolve_owner_id), db: Session = Depends(get_db)):
    enabled(settings(request).ASSISTANT_ENABLED)
    ex = owned_execution(db, payload.execution_id, owner)
    if ex.application_id != payload.application_id:
        raise HTTPException(422, 'Execution is outside the selected application')
    row = Conversation(owner_id=owner, application_id=ex.application_id, execution_id=ex.id, messages=[])
    db.add(row)
    db.commit()
    return public_record(row)


@router.post('/conversations/{conversation_id}/messages')
async def message(conversation_id: str, payload: MessageRequest, request: Request, owner: str = Depends(_resolve_owner_id), db: Session = Depends(get_db)):
    from app.services.assistant_service import classify
    from app.models import TestAssertionExecution, CollectedNetworkEvent, CollectedConsoleEvent, HealingAttempt
    config = settings(request)
    enabled(config.ASSISTANT_ENABLED)
    c = db.get(Conversation, conversation_id)
    if c is None or c.owner_id != owner:
        raise HTTPException(404, 'Conversation not found')
    ex = owned_execution(db, c.execution_id, owner)
    routed = await classify(payload.message, config)
    intent = routed['intent']
    data = None
    text = ''
    approval = None
    link = None
    if intent in {'summary', 'health', 'areas', 'healing'}:
        data = execution_insights(db, ex.id, owner, config)
        text = f"Execution {ex.id}: {data['passed_tests']} passed, {data['failed_tests']} failed. Observed health: {data['health_score'] if data['health_score'] is not None else 'Not Assessed'}. Evaluation coverage: {data['evaluation_coverage']}%."
        if intent == 'areas':
            text = 'Investigation order uses recorded severity, affected tests and evidence. Suspected causes require verification.'
        if intent == 'healing':
            text = f"Recorded healing: {ex.healing_attempts_count} attempts; {ex.verified_healings_count} verified recoveries."
        if data['insufficient_coverage']:
            text += ' Evaluation coverage is insufficient.'
    elif intent == 'results':
        q = db.query(TestCaseExecution).filter_by(execution_id=ex.id)
        if 'blocked' in payload.message.lower():
            q = q.filter_by(outcome='blocked')
        elif 'fail' in payload.message.lower():
            q = q.filter_by(outcome='failed')
        data = [public_record(r) for r in q.limit(30)]
        text = f'Retrieved {len(data)} matching test results for execution {ex.id} (up to 30).'
    elif intent in {'defects', 'assertions', 'network', 'console', 'evidence', 'rca'}:
        model = dict(defects=DefectDraft, assertions=TestAssertionExecution, network=CollectedNetworkEvent,
                     console=CollectedConsoleEvent, evidence=EvidenceArtifact, rca=RootCauseAnalysis)[intent]
        q = db.query(model).filter_by(execution_id=ex.id)
        if hasattr(model, 'owner_id'):
            q = q.filter_by(owner_id=owner)
        if model is EvidenceArtifact:
            q = q.filter(EvidenceArtifact.sensitivity_level != 'restricted', EvidenceArtifact.retention_status == 'active')
        if model is CollectedNetworkEvent:
            from sqlalchemy import or_
            q = q.filter(or_(CollectedNetworkEvent.status_code >= 400, CollectedNetworkEvent.status_code.is_(None)))
        if model is CollectedConsoleEvent:
            q = q.filter(CollectedConsoleEvent.event_type.in_(['error', 'pageerror', 'warning']))
        if model is TestAssertionExecution:
            q = q.filter(TestAssertionExecution.status != 'passed')
        if model is DefectDraft and 'critical' in payload.message.lower():
            q = q.filter(DefectDraft.suggested_severity == 'critical')
        # An explicit defect identifier is never resolved outside this execution.
        requested_ids = re.findall(r'\b[a-f0-9]{32}\b', payload.message.lower())
        if requested_ids and model in {DefectDraft, RootCauseAnalysis}:
            selected_defect = db.query(DefectDraft).filter(DefectDraft.id.in_(requested_ids),
                DefectDraft.execution_id == ex.id, DefectDraft.owner_id == owner).first()
            if selected_defect:
                q = q.filter(model.id == (selected_defect.analysis_id if model is RootCauseAnalysis else selected_defect.id))
            else:
                q = q.filter(model.id == '__unavailable__')
        data = [public_record(r) for r in q.limit(30)]
        if intent == 'evidence':
            data = [dict(id=d['id'], artifact_type=d['artifact_type'], test_case_id=d['test_case_id'],
                download_url=f"/api/v1/evidence/artifacts/{d['id']}/download") for d in data]
        text = f"Retrieved {len(data)} {intent} records for execution {ex.id} (up to 30)." if data else f'No recorded {intent} are available for this execution.'
    elif intent == 'compare':
        previous = db.query(TestExecution).filter(TestExecution.application_id == ex.application_id,
            TestExecution.owner_id == owner, TestExecution.created_at < ex.created_at).order_by(TestExecution.created_at.desc()).first()
        if previous:
            data = compare(ex.id, previous.id, request, db, owner)
            text = 'Comparison of selected execution and its predecessor. Scope differences are listed; incompatible scopes should not be treated as score regressions.'
        else:
            text = 'No earlier execution is available for this application.'
    elif intent == 'retest':
        try:
            approval = prepare_retest(db, ex.id, owner, config, RetestRequest())
            text = approval['message']
        except HTTPException as error:
            text = str(error.detail) + '. Use Test History to select the exact tests and confirm safe preconditions.'
    elif intent == 'report':
        link = f'/api/v1/workspace/executions/{ex.id}/report'
        text = 'Download the testing summary for the selected execution.'
    else:
        text = 'I can retrieve this execution’s summary, health, defects, assertions, evidence, network records, RCA and healing history, compare executions, prepare a retest or provide a report. Ask a testing question within the selected application.'
    response = dict(text=text, intent=intent, execution_id=ex.id, data=data, approval=approval, report_url=link,
        llm_tokens=routed.get('llm_tokens', 0), suggestions=['What should I fix first?', 'Show failure screenshots', 'Summarise this execution'])
    response = RedactionService().redact_payload(response)[0]
    response['llm_tokens'] = routed.get('llm_tokens', 0)
    c.messages = (list(c.messages) + [dict(role='user', text=RedactionService().redact_text(payload.message)[0]), dict(role='assistant', **response)])[-config.ASSISTANT_MAX_HISTORY_MESSAGES:]
    db.commit()
    return response


class Registration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=200)
    target_url: str = Field(min_length=1, max_length=2048)
    authorised: Literal[True]
    environment: Literal['development', 'testing', 'staging'] = 'testing'
    requirements: str = Field(default='', max_length=15000)


@router.get('/applications')
def applications(db: Session = Depends(get_db)):
    return [public_record(a) for a in db.query(Application).order_by(Application.created_at.desc()).limit(100)]


@router.post('/applications', status_code=201)
def register(payload: Registration, request: Request, db: Session = Depends(get_db)):
    from app.discovery.url_utils import normalise_url
    url = normalise_url(validate_target_url_policy(payload.target_url, settings(request)))
    parts = urlsplit(url)
    row = ApplicationRepository(db).get_or_create(name=payload.name, base_url=url, origin=f'{parts.scheme}://{parts.netloc}',
        description=json.dumps(dict(environment=payload.environment, requirements=payload.requirements, authorised=True)))
    db.commit()
    return public_record(row)


@router.get('/dashboard')
def dashboard(request: Request, db: Session = Depends(get_db), owner: str = Depends(_resolve_owner_id)):
    runs = db.query(TestExecution).filter_by(owner_id=owner).order_by(TestExecution.created_at.desc()).limit(20).all()
    return dict(applications=applications(db), executions=[public_record(r) for r in runs],
        latest_insights=execution_insights(db, runs[0].id, owner, settings(request)) if runs else None)


@router.get('/executions/{execution_id}/insights')
def insights(execution_id: str, request: Request, db: Session = Depends(get_db), owner: str = Depends(_resolve_owner_id)):
    enabled(settings(request).HEALTH_SCORE_ENABLED)
    return execution_insights(db, execution_id, owner, settings(request))


@router.get('/executions/{execution_id}/defects')
def defects(execution_id: str, db: Session = Depends(get_db), owner: str = Depends(_resolve_owner_id)):
    owned_execution(db, execution_id, owner)
    return [public_record(d) for d in db.query(DefectDraft).filter_by(execution_id=execution_id, owner_id=owner).limit(200)]


@router.get('/executions/{execution_id}/compare/{other_id}')
def compare(execution_id: str, other_id: str, request: Request, db: Session = Depends(get_db), owner: str = Depends(_resolve_owner_id)):
    left, right = [owned_execution(db, i, owner) for i in [execution_id, other_id]]
    if left.application_id != right.application_id:
        raise HTTPException(422, 'Comparison must stay within the selected application')
    keys = ['approved_version_id', 'dataset_version_id']
    differences = [k for k in keys if getattr(left, k) != getattr(right, k)]
    for key in ['selected_test_case_ids', 'dataset_row_indices']:
        if (left.stats_json or {}).get(key) != (right.stats_json or {}).get(key):
            differences.append(key)
    result_maps = []
    signature_maps = []
    for run in [left, right]:
        result_maps.append({r.test_case_id:r for r in db.query(TestCaseExecution).filter_by(execution_id=run.id)})
        signature_maps.append({d.test_case_id:d.failure_fingerprint for d in db.query(DefectDraft).filter_by(execution_id=run.id,owner_id=owner)})
    per_test = []
    for case_id in sorted(set(result_maps[0]) | set(result_maps[1])):
        a,b = result_maps[0].get(case_id),result_maps[1].get(case_id)
        per_test.append(dict(test_case_id=case_id, selected_outcome=a.outcome if a else 'not_in_scope',
            comparison_outcome=b.outcome if b else 'not_in_scope',
            selected_failure_signature=signature_maps[0].get(case_id), comparison_failure_signature=signature_maps[1].get(case_id),
            selected_evidence=a.evidence_refs_json if a else {}, comparison_evidence=b.evidence_refs_json if b else {}))
    return dict(compatible=not differences, scope_differences=differences,
        test_comparisons=RedactionService().redact_payload(per_test)[0],
        original=execution_insights(db, left.id, owner, settings(request)),
        comparison=execution_insights(db, right.id, owner, settings(request)))


@router.get('/executions/{execution_id}/stream')
def stream(execution_id: str, request: Request, owner: str = Depends(_resolve_owner_id), db: Session = Depends(get_db)):
    owned_execution(db, execution_id, owner)
    async def events():
        from app.models import ExecutionEvent
        seen = set()
        for _ in range(300):
            if await request.is_disconnected():
                break
            with SessionLocal() as session:
                run = owned_execution(session, execution_id, owner)
                records = session.query(ExecutionEvent).filter_by(execution_id=execution_id).order_by(ExecutionEvent.created_at).limit(2000).all()
                for event in records:
                    if event.id not in seen:
                        seen.add(event.id)
                        yield f'data: {json.dumps(public_record(event))}\n\n'
                if run.status in {'completed', 'failed', 'cancelled', 'interrupted'}:
                    yield 'event: complete\ndata: {}\n\n'
                    break
            yield ': keepalive\n\n'
            await asyncio.sleep(1)
    return StreamingResponse(events(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache'})


class RetestRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    test_case_ids: list[str] | None = Field(default=None, min_length=1, max_length=10)
    safe_environment_confirmed: bool = False


def prepare_retest(db, execution_id, owner, config, payload):
    enabled(config.RETEST_ENABLED)
    ex = owned_execution(db, execution_id, owner)
    if ex.status not in {'completed', 'failed', 'cancelled', 'interrupted'}:
        raise HTTPException(409, 'Wait for the original execution to finish')
    failed = db.query(TestCaseExecution).filter_by(execution_id=ex.id, outcome='failed').all()
    eligible = {r.test_case_id for r in failed}
    chosen = set(payload.test_case_ids or eligible)
    if not chosen or not chosen.issubset(eligible) or len(chosen) > config.RETEST_MAX_TEST_CASES:
        raise HTTPException(422, 'Select eligible failed test cases within the configured retest limit')
    # Parameterized scope needs exact instance selection, not a cross product of failed rows.
    if ex.dataset_id:
        raise HTTPException(422, 'Dataset retests require an explicitly approved replacement scope; prepare a new approved execution')
    version = db.get(TestPlanVersion, ex.approved_version_id)
    cases = [c for c in version.snapshot_json.get('test_cases', []) if c['id'] in chosen]
    mutating = any(s.get('action') in {'click', 'fill', 'press_key', 'check', 'uncheck', 'select_option'} for c in cases for s in c.get('steps', []))
    if mutating and not payload.safe_environment_confirmed:
        raise HTTPException(422, 'Confirm that an isolated test environment and the approved test preconditions are available')
    scope = dict(application_id=ex.application_id, plan_id=ex.test_plan_id, approved_version_id=ex.approved_version_id,
        dataset_version_id=ex.dataset_version_id, test_case_ids=sorted(chosen), expires_at=time.time() + 600,
        state_changes_possible=mutating, safe_environment_confirmed=payload.safe_environment_confirmed)
    approval = ActionApproval(owner_id=owner, execution_id=ex.id, scope=scope)
    db.add(approval)
    db.commit()
    return dict(approval_id=approval.id, scope=scope, message='Review this exact scope. Browser execution starts only after explicit approval.')


@router.post('/executions/{execution_id}/retest')
def retest(execution_id: str, payload: RetestRequest, request: Request, db: Session = Depends(get_db), owner: str = Depends(_resolve_owner_id)):
    return prepare_retest(db, execution_id, owner, settings(request), payload)


class ConfirmAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirm: Literal[True]


@router.post('/approvals/{approval_id}/confirm')
async def confirm(approval_id: str, payload: ConfirmAction, request: Request, db: Session = Depends(get_db),
                  owner: str = Depends(_resolve_owner_id), service=Depends(_get_execution_service)):
    enabled(settings(request).RETEST_ENABLED)
    a = db.get(ActionApproval, approval_id)
    if a is None or a.owner_id != owner:
        raise HTTPException(404, 'Approval not found')
    if a.status != 'pending' or a.scope['expires_at'] < time.time():
        raise HTTPException(409, 'Approval has expired or was already used')
    ex = owned_execution(db, a.execution_id, owner)
    from app.models import TestPlan
    plan = db.get(TestPlan, ex.test_plan_id)
    if plan.approved_version_number != ex.approved_version_number:
        raise HTTPException(409, 'Plan version changed; prepare a new retest scope')
    claimed = db.execute(update(ActionApproval).where(ActionApproval.id == a.id, ActionApproval.status == 'pending').values(status='consumed'))
    db.commit()
    if claimed.rowcount != 1:
        raise HTTPException(409, 'Approval was already consumed')
    return await service.start_execution(StartExecutionRequest(test_plan_id=ex.test_plan_id, owner_id=owner,
        selected_test_case_ids=a.scope['test_case_ids'], parent_execution_id=ex.id))


@router.get('/executions/{execution_id}/report')
def report(execution_id: str, request: Request, format: Literal['pdf', 'json'] = 'pdf', defect_id: str | None = None,
           db: Session = Depends(get_db), owner: str = Depends(_resolve_owner_id)):
    enabled(settings(request).REPORTS_ENABLED)
    ex = owned_execution(db, execution_id, owner)
    app = db.get(Application, ex.application_id)
    data = dict(application=app.name, url=sanitise_url(app.base_url), execution=public_record(ex),
        insights=execution_insights(db, execution_id, owner, settings(request)), defects=defects(execution_id, db, owner))
    if defect_id:
        data['defects'] = [d for d in data['defects'] if d['id'] == defect_id]
        if not data['defects']:
            raise HTTPException(404, 'Defect not found in execution')
    data = RedactionService().redact_payload(data)[0]
    if format == 'json':
        return Response(json.dumps(data, indent=2), media_type='application/json', headers={'Content-Disposition': f'attachment; filename="ztest-{ex.id}.json"'})
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors
    buf = io.BytesIO()
    styles = getSampleStyleSheet()
    story = []
    def paragraph(text, style='BodyText'):
        story.extend([Paragraph(escape(str(text)).replace('\n', '<br/>'), styles[style]), Spacer(1, 9)])
    paragraph('Z-Test | Detailed Defect Report' if defect_id else 'Z-Test | Application Testing Summary', 'Title')
    paragraph(f"{app.name} — {data['url']}", 'Heading2')
    paragraph(f'Execution {ex.id} | {ex.created_at} | Status: {ex.status}')
    if ex.started_at and ex.completed_at:
        paragraph(f'Duration: {(ex.completed_at - ex.started_at).total_seconds():.1f} seconds')
    metric = data['insights']
    paragraph(f"Observed functional health: {metric['health_score'] if metric['health_score'] is not None else 'Not Assessed'} | Evaluation coverage: {metric['evaluation_coverage']}%")
    paragraph(f"Planned: {metric['planned_tests']} | Passed: {metric['passed_tests']} | Failed: {metric['failed_tests']} | Excluded: {json.dumps(metric['excluded_outcomes'])}")
    for group in metric['functionality']:
        paragraph(f"{group['name']}: {group['interpretation']} | Score {group['health_score']} | Coverage {group['evaluation_coverage']}%")
    paragraph('Investigation order', 'Heading2')
    for area in metric['areas_to_fix']:
        paragraph(f"{area['severity']} / {area['priority']}: {area['title']} ({area['affected_test_count']} tests)")
    for d in data['defects']:
        paragraph(f"{d['suggested_severity']} — {d['title']}", 'Heading2')
        for key in ['id', 'affected_functionality', 'expected_behaviour', 'actual_behaviour', 'reproduction_steps', 'observed_facts', 'root_cause_hypotheses', 'investigation_recommendations', 'reproduction_status', 'evidence_references']:
            paragraph(f"{key.replace('_', ' ').title()}: {json.dumps(d.get(key), ensure_ascii=False)}")
    from app.evidence.storage_manager import ArtifactStorageManager
    from reportlab.lib.utils import ImageReader
    storage = ArtifactStorageManager(settings(request))
    images = db.query(EvidenceArtifact).filter_by(execution_id=ex.id, owner_id=owner, retention_status='active').filter(
        EvidenceArtifact.sensitivity_level != 'restricted', EvidenceArtifact.mime_type.in_(['image/png', 'image/jpeg']),
        EvidenceArtifact.redacted.is_(True)).limit(settings(request).REPORT_MAX_SCREENSHOTS).all() if settings(request).REPORT_MAX_SCREENSHOTS else []
    images = [image for image in images if image.masked or (image.metadata_json or {}).get('sensitive_mask_policy_enabled')]
    if defect_id:
        images = [image for image in images if image.test_case_id == data['defects'][0]['test_case_id']]
    for image in images:
        try:
            path = storage.resolve_safe_path(image.relative_path)
            width, height = ImageReader(str(path)).getSize()
            factor = min(480 / width, 560 / height, 1)
            paragraph(f'Evidence {image.id} | Test {image.test_case_id}', 'Heading3')
            story.extend([Image(str(path), width=width*factor, height=height*factor), Spacer(1, 12)])
        except Exception:
            paragraph(f'Evidence {image.id}: image unavailable; consult the execution evidence record.')
    paragraph('Limitations', 'Heading2')
    for line in metric['limitations']:
        paragraph(line)
    def footer(canvas, doc):
        canvas.setFillColor(colors.HexColor('#64748b'))
        canvas.drawString(40, 24, f'Z-Test | {ex.id} | Page {doc.page}')
    SimpleDocTemplate(buf, title='Z-Test testing report', leftMargin=40, rightMargin=40).build(story, onFirstPage=footer, onLaterPages=footer)
    return Response(buf.getvalue(), media_type='application/pdf', headers={'Content-Disposition': f'attachment; filename="ztest-{ex.id}.pdf"'})
