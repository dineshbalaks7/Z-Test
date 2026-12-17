"""Rate-limited AI planning preserves real deterministic draft cases, without live tokens."""
import pytest
from httpx import ASGITransport, AsyncClient
from app.main import create_app
from app.core.config import get_settings
from app.core.exceptions import LLMRateLimitError
from app.database.session import SessionLocal
from app.models.planning import TestPlan as PlanModel
from app.llm.mock_provider import MockLLMProvider
from app.llm.service import LLMService, LLMCallBudget
from app.planning.llm_schemas import LLMRequirementAnalysisOutput
from app.services.planning_service import PlanningCoordinator
from tests.test_planning_integration import demo_site, planning_settings, _wait_for_discovery, _wait_for_plan


@pytest.mark.parametrize('failure_stage', ['requirements', 'scenarios', 'offline'])
async def test_planning_keeps_reviewable_cases_when_provider_is_throttled(planning_settings, demo_site, failure_stage):
    base_url, _ = demo_site
    error = LLMRateLimitError('Synthetic provider limit', retry_after_seconds=120)
    responses = [LLMRequirementAnalysisOutput(requirements=[]), error] if failure_stage=='scenarios' else [error]
    provider = MockLLMProvider(responses=responses)
    app = create_app(planning_settings)
    app.dependency_overrides[get_settings] = lambda: planning_settings
    app.state.planning_coordinator = PlanningCoordinator(planning_settings, llm_provider=provider)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://testserver') as client:
            discovered = await client.post('/api/v1/discovery/runs',json={
                'target_url':base_url,'application_name':'Rate-limit regression','max_pages':4,'max_depth':1})
            assert discovered.status_code==202,discovered.text
            discovery_id=discovered.json()['id']
            await _wait_for_discovery(client,discovery_id)
            response=await client.post('/api/v1/planning/plans',json={
                'discovery_run_id':discovery_id,'requirements_text':'Verify login form validation.',
                'use_llm':failure_stage!='offline','bypass_cache':True})
            assert response.status_code==202,response.text
            plan_id=response.json()['id']
            await _wait_for_plan(client,plan_id)
            detail=(await client.get(f'/api/v1/planning/plans/{plan_id}')).json()
            assert detail['status']=='pending_review', detail
            assert detail['test_cases']
            assert all(c['generation_source']=='deterministic' for c in detail['test_cases'])
            assert detail['approved_version_number'] is None
            assert len(provider.calls)=={'requirements':1,'scenarios':2,'offline':0}[failure_stage]
            if failure_stage!='offline':
                assert any('LLM_RATE_LIMIT' in w for w in detail['warnings'])
                with SessionLocal() as db:
                    assert db.get(PlanModel,plan_id).cache_key is None
            else:
                assert any('Offline deterministic' in w for w in detail['warnings'])


async def test_long_retry_after_does_not_trigger_early_retry(planning_settings):
    provider=MockLLMProvider(responses=[LLMRateLimitError(retry_after_seconds=120), {'requirements':[]}])
    service=LLMService(planning_settings,provider=provider)
    with pytest.raises(LLMRateLimitError):
        await service.generate_structured(system_prompt='Classify',user_prompt='Synthetic',
            schema=LLMRequirementAnalysisOutput,purpose='test',budget=LLMCallBudget(max_calls=1))
    assert len(provider.calls)==1
