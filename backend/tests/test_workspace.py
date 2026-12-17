"""Health mathematics, local scoping, bounded assistant routing and exact-scope approvals."""
import uuid
import pytest
from pydantic import ValidationError
from app.core.config import Settings
from app.services.insights_service import score, execution_insights
from app.services.assistant_service import classify, IntentResult
from app.database.base import Base
from app.database.session import get_engine, SessionLocal
from app.models import TestExecution as Execution, TestCaseExecution as CaseResult
from tests.test_execution_unit import _seed_approved_plan
from app.llm.mock_provider import MockLLMProvider
from app.llm.service import LLMService
from app.core.exceptions import LLMTimeoutError, LLMRateLimitError


@pytest.mark.parametrize('outcomes,planned,health,coverage', [
    (['passed']*4,4,100,100), (['failed']*3,3,0,100),
    (['passed','failed'],2,50,100), (['passed_with_healing','failed'],2,50,100),
    (['blocked','automation_error','inconclusive','cancelled','skipped'],5,None,0),
    ([],0,None,None), (['passed'],10,100,10),
    (['passed']*9+['failed'],10,90,100)])
def test_transparent_score(outcomes, planned, health, coverage):
    result = score(outcomes, planned, Settings(_env_file=None))
    assert result['health_score'] == health
    assert result['evaluation_coverage'] == coverage


def test_threshold_validation():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, HEALTH_SCORE_POOR_THRESHOLD=95)


def test_critical_defect_is_visible_with_high_score(execution, test_settings):
    from app.models import RootCauseAnalysis, DefectDraft, TestPlanVersion
    execution_id, app_id = execution
    with SessionLocal() as db:
        ex = db.get(Execution, execution_id)
        ex.total_test_cases = 10
        version = db.get(TestPlanVersion, ex.approved_version_id)
        cases = list(version.snapshot_json['test_cases'])
        for index in range(8):
            case_id = f'extra-{index}'
            cases.append(dict(id=case_id, suite_name='Navigation', steps=[]))
            db.add(CaseResult(execution_id=ex.id, test_case_id=case_id, title=case_id, outcome='passed'))
        # Remove the unevaluated fixture case from this explicitly changed scope.
        cases = [c for c in cases if c['id'] != 'untested']
        version.snapshot_json = {**version.snapshot_json, 'test_cases':cases}
        analysis = RootCauseAnalysis(execution_id=ex.id, test_case_id='fail', application_id=app_id,
            original_test_outcome='failed', failure_fingerprint='critical-example')
        db.add(analysis)
        db.flush()
        db.add(DefectDraft(analysis_id=analysis.id, application_id=app_id, execution_id=ex.id,
            test_case_id='fail', title='Critical observed failure', description='Synthetic critical observation',
            affected_functionality='Forms', expected_behaviour='Approved expected state',actual_behaviour='Observed failure',
            suggested_severity='critical', suggested_priority='p1_immediate', failure_fingerprint='critical-example'))
        db.commit()
        result = execution_insights(db, ex.id, 'default', test_settings)
        assert result['health_score'] == 90
        assert result['critical_defect_count'] == 1
        assert result['areas_to_fix'][0]['severity'] == 'critical'


@pytest.fixture
def execution(test_settings):
    Base.metadata.create_all(get_engine())
    with SessionLocal() as db:
        app_id, plan_id, version_id = _seed_approved_plan(db, owner_id='default', test_cases=[
            dict(id='pass', title='Home page', suite_name='Navigation', steps=[dict(action='navigate', url='http://127.0.0.1:8000')]),
            dict(id='fail', title='Form', suite_name='Forms', steps=[dict(action='click', locator={'strategy':'text','value':'Save'})]),
            dict(id='untested', title='Untested', suite_name='Search', steps=[dict(action='navigate', url='http://127.0.0.1:8000')])])
        ex = Execution(id=uuid.uuid4().hex, application_id=app_id,test_plan_id=plan_id,approved_version_id=version_id,
            approved_version_number=1,owner_id='default',thread_id=uuid.uuid4().hex,status='completed',total_test_cases=3,completed_test_cases=2)
        db.add(ex)
        db.flush()
        db.add_all([CaseResult(execution_id=ex.id,test_case_id='pass',title='Home page',outcome='passed',healing_status='verified'),
                    CaseResult(execution_id=ex.id,test_case_id='fail',title='Form',outcome='failed')])
        db.commit()
        return ex.id, app_id


@pytest.mark.asyncio
async def test_insights_chat_reports_and_retest_security(client, execution):
    ex_id, app_id = execution
    result = await client.get(f'/api/v1/workspace/executions/{ex_id}/insights')
    assert result.status_code == 200, result.text
    body = result.json()
    assert body['health_score'] == 50
    assert body['evaluation_coverage'] == 66.67
    assert next(c for c in body['functionality'] if c['name']=='Search')['health_score'] is None
    assert (await client.get(f'/api/v1/workspace/executions/{ex_id}/insights', headers={'X-Execution-Owner':'intruder'})).status_code == 403
    bad = await client.post('/api/v1/workspace/conversations',json={'application_id':'wrong','execution_id':ex_id})
    assert bad.status_code == 422
    c = await client.post('/api/v1/workspace/conversations',json={'application_id':app_id,'execution_id':ex_id})
    assert c.status_code == 201, c.text
    c_id = c.json()['id']
    answer = await client.post(f'/api/v1/workspace/conversations/{c_id}/messages',json={'message':'What is my health score?'})
    assert answer.status_code == 200, answer.text
    assert answer.json()['data']['health_score'] == 50
    assert ex_id in answer.json()['text']
    evidence = await client.post(f'/api/v1/workspace/conversations/{c_id}/messages',json={'message':'Show screenshot'})
    assert evidence.json()['data'] == []
    assert (await client.post(f'/api/v1/workspace/conversations/{c_id}/messages',headers={'X-Execution-Owner':'other'},json={'message':'health'})).status_code == 404
    unsafe = await client.post(f'/api/v1/workspace/executions/{ex_id}/retest',json={})
    assert unsafe.status_code == 422
    retest = await client.post(f'/api/v1/workspace/executions/{ex_id}/retest',json={'safe_environment_confirmed':True})
    assert retest.status_code == 200, retest.text
    assert retest.json()['scope']['test_case_ids'] == ['fail']
    approval_id = retest.json()['approval_id']
    assert (await client.post(f'/api/v1/workspace/approvals/{approval_id}/confirm',json={'confirm':False})).status_code == 422
    # Preparation alone must never create a browser execution.
    with SessionLocal() as db:
        assert db.query(Execution).count() == 1
    pdf = await client.get(f'/api/v1/workspace/executions/{ex_id}/report')
    assert pdf.status_code == 200, pdf.text[:300]
    assert pdf.content.startswith(b'%PDF')
    export = await client.get(f'/api/v1/workspace/executions/{ex_id}/report?format=json')
    assert export.json()['insights']['health_score'] == 50
    assert (await client.get(f'/api/v1/workspace/executions/{ex_id}/report',headers={'X-Execution-Owner':'other'})).status_code == 403


@pytest.mark.asyncio
async def test_assistant_budget_fallback_and_invalid_outputs():
    settings = Settings(_env_file=None, GROQ_API_KEY='synthetic-test-key')
    for response in [LLMTimeoutError('timeout'), LLMRateLimitError('rate limit'), {'intent':'run_shell'}, {'intent':'health','evidence_id':'invented'}]:
        provider = MockLLMProvider(responses=[response])
        result = await classify('Investigate this unusual situation',settings,LLMService(settings,provider))
        assert result['intent'] == 'unsupported'
        assert len(provider.calls) == 1
    provider = MockLLMProvider(responses=[{'intent':'health'}])
    result = await classify('How healthy is this build?',settings,LLMService(settings,provider))
    assert result['intent'] == 'health'
    assert len(provider.calls) <= 1


@pytest.mark.asyncio
async def test_approval_is_single_use_and_preserves_history(client, app, execution, monkeypatch):
    execution_id, _ = execution
    async def no_browser(**kwargs):
        pass
    monkeypatch.setattr(app.state.execution_coordinator, 'launch_execution', no_browser)
    prepared = await client.post(f'/api/v1/workspace/executions/{execution_id}/retest',json={'safe_environment_confirmed':True})
    approval_id=prepared.json()['approval_id']
    started=await client.post(f'/api/v1/workspace/approvals/{approval_id}/confirm',json={'confirm':True})
    assert started.status_code==200,started.text
    replay=await client.post(f'/api/v1/workspace/approvals/{approval_id}/confirm',json={'confirm':True})
    assert replay.status_code==409
    with SessionLocal() as db:
        original=db.get(Execution,execution_id)
        retest=db.get(Execution,started.json()['id'])
        assert original.status=='completed'
        assert retest.approved_version_id==original.approved_version_id
        assert retest.total_test_cases==1
        assert retest.stats_json['parent_execution_id']==execution_id
        assert retest.stats_json['selected_test_case_ids']==['fail']


def test_new_migration_roundtrip(tmp_path, monkeypatch):
    from alembic.config import Config
    from alembic import command
    from sqlalchemy import create_engine, inspect
    url = f'sqlite:///{(tmp_path / "migration.db").as_posix()}'
    monkeypatch.setenv('DATABASE_URL',url)
    from app.core.config import get_settings
    get_settings.cache_clear()
    config = Config('alembic.ini')
    command.upgrade(config,'head')
    engine = create_engine(url)
    assert 'assistant_conversations' in inspect(engine).get_table_names()
    command.downgrade(config,'3ede8502752f')
    assert 'assistant_conversations' not in inspect(engine).get_table_names()
    command.upgrade(config,'head')
    engine.dispose()
    get_settings.cache_clear()
