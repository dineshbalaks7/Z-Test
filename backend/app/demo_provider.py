"""Scripted planning provider for explicitly selected offline demonstrations and browser tests."""
import json
from app.llm.mock_provider import MockLLMProvider
from app.planning.llm_schemas import LLMRequirementAnalysisOutput, LLMTestPlanBatchOutput


def demo_provider():
    def handler(schema, system, prompt):
        context = json.loads(prompt.split('<untrusted_website_context>\n', 1)[1].split('\n</untrusted_website_context>', 1)[0])
        pages = context['pages']
        if schema is LLMRequirementAnalysisOutput:
            return {'requirements': []}
        if schema is LLMTestPlanBatchOutput:
            cases = []
            def scenario(path, title, expected, category, click=None, fills=None):
                page = next((p for p in pages if p['url'].rstrip('/').endswith(path)), None)
                if not page:
                    return
                pid = page['page_id']
                steps = [dict(action='navigate', description='Open approved demo page', target_page_id=pid)]
                elements = [e for e in context.get('elements', []) if e['page_id'] == pid]
                for label, value in (fills or {}).items():
                    el = next((e for e in elements if e.get('label') == label), None)
                    if el:
                        steps.append(dict(action='fill', description=f'Enter synthetic {label}', target_page_id=pid, target_element_key=el['element_key'], input_value=value))
                if click:
                    el = next((e for e in elements if e.get('accessible_name') == click or e.get('label') == click), None)
                    if el:
                        steps.append(dict(action='click', description=click, target_page_id=pid, target_element_key=el['element_key']))
                cases.append(dict(title=title, description='Controlled synthetic demo expectation; scripted provider, zero live tokens.', category='functional', priority='high', suite_name=category,
                    requirement_ids=['REQ-1'], page_ids=[pid], steps=steps, expected_results=[expected],
                    assertions=[dict(assertion_type='visible_text', expected_value=expected, evidence_source='REQ-1')]))
            scenario('/search', 'Search page is available', 'Customer search', 'Navigation')
            scenario('/customers', 'Customer creation confirmation', 'Customer created successfully', 'Customer management', click='Create customer', fills={'Customer name':'Synthetic QA', 'Email':'qa@example.test'})
            scenario('/api-error', 'Customer service availability', 'All systems operational', 'API functionality')
            scenario('/healing', 'Save preferences with eligible locator recovery', 'Saved successfully', 'Settings', click='Save preferences')
            return {'test_cases': cases}
        raise ValueError('Unsupported demo response schema')
    return MockLLMProvider(handler=handler)
