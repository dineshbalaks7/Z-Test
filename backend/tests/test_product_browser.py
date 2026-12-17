"""Actual React UI -> FastAPI -> discovery/planning/LangGraph/Chromium -> reports.

Requires `npm.cmd run build` in frontend. No live provider calls.
"""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import importlib.util
import socket
import threading
import time
import json

import pytest
import uvicorn
from playwright.sync_api import sync_playwright, expect
from app.core.config import get_settings
from app.database.base import Base
from app.database.session import get_engine, dispose_engine
from app.main import create_app


ROOT = Path(__file__).resolve().parents[2]


class SPAHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if not (Path(self.directory) / self.path.lstrip('/').split('?')[0]).is_file():
            self.path = '/index.html'
        super().do_GET()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        return s.getsockname()[1]


@pytest.mark.skipif(not (ROOT / 'frontend/dist/index.html').exists(), reason='Build the frontend first')
def test_complete_product_through_react(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('ztest_demo',ROOT/'demo/server.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    demo = ThreadingHTTPServer(('127.0.0.1',0),module.DemoHandler)
    frontend = ThreadingHTTPServer(('127.0.0.1',0),partial(SPAHandler,directory=str(ROOT/'frontend/dist')))
    for server in [demo,frontend]:
        threading.Thread(target=server.serve_forever,daemon=True).start()
    target = f'http://127.0.0.1:{demo.server_port}'
    ui = f'http://127.0.0.1:{frontend.server_port}'
    backend_port = free_port()
    backend = f'http://127.0.0.1:{backend_port}'
    env = dict(DATABASE_URL=f'sqlite:///{(tmp_path/"product.db").as_posix()}',STORAGE_DIR=str(tmp_path/'storage'),
        APP_ENV='testing',BROWSER_ALLOW_LOCALHOST='true',BROWSER_ALLOWED_ORIGINS=json.dumps([target]),
        CORS_ORIGINS=json.dumps([ui]),DEMO_SCRIPTED_LLM='true',PLANNING_MAX_TEST_CASES='8',
        RCA_LLM_ENABLED='false',HEALING_LLM_ENABLED='false',EXECUTION_STOP_ON_CRITICAL_FAILURE='false',
        BROWSER_ACTION_TIMEOUT_MS='1000',ASSERTION_DEFAULT_TIMEOUT_MS='1000',AGENT_MAX_EXECUTION_SECONDS='180')
    for k,v in env.items():
        monkeypatch.setenv(k,v)
    # No inherited local key may be used by a test.
    monkeypatch.setenv('GROQ_API_KEY','')
    get_settings.cache_clear()
    dispose_engine()
    Base.metadata.create_all(get_engine())
    app = create_app(get_settings())
    server = uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=backend_port,log_level='warning'))
    thread = threading.Thread(target=server.run,daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(.05)
    artifacts = ROOT/'docs/test-artifacts'
    artifacts.mkdir(parents=True,exist_ok=True)
    started = time.monotonic()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={'width':1440,'height':1000})
            errors=[]
            page.on('pageerror',lambda e: errors.append(str(e)))
            # The compiled client uses localhost:8000. Route its real HTTP traffic to our isolated backend.
            page.route('http://127.0.0.1:8000/**',lambda route:route.continue_(url=route.request.url.replace('http://127.0.0.1:8000',backend)))
            page.goto(ui+'/tests/new')
            page.get_by_label('Application name',exact=True).fill('Synthetic Customer Workspace')
            page.get_by_label('Target website URL',exact=True).fill(target)
            page.get_by_text('I am authorised to discover and test this website.').click()
            page.get_by_role('button',name='Save application').click()
            page.get_by_label('Testing requirements').fill('Verify navigation, customer creation must show Customer created successfully, service health must show All systems operational, Locator lab save preferences must show Saved successfully.')
            page.get_by_role('button',name='Start discovery').click()
            expect(page.get_by_role('button',name='Generate test plan')).to_be_enabled(timeout=60000)
            page.get_by_role('button',name='Generate test plan').click()
            expect(page.get_by_role('button',name='Review approval')).to_be_enabled(timeout=60000)
            page.get_by_role('button',name='Review approval').click()
            page.get_by_role('button',name='Approve plan',exact=True).click()
            expect(page.get_by_role('button',name='Start approved execution')).to_be_visible(timeout=10000)
            # Changed locator after discovery/planning; approved steps remain immutable.
            page.request.post(target+'/control/change-locator')
            page.get_by_role('button',name='Start approved execution').click()
            expect(page.get_by_role('heading',name='Watch the evidence build.')).to_be_visible(timeout=15000)
            execution_id = page.url.split('execution=')[1]
            # Pause/resume approvals remain visible and explicit in the actual UI.
            for _ in range(180):
                state=page.request.get(backend+f'/api/v1/executions/{execution_id}').json()
                if state['status'] in {'completed','failed','cancelled','interrupted'}:
                    break
                if state['status']=='awaiting_approval':
                    approve=page.get_by_role('button',name='Approve this action')
                    if approve.count():
                        approve.first.click()
                        page.get_by_role('button',name='Resume after review').click()
                page.wait_for_timeout(500)
            assert state['status']=='completed',state
            summary=page.request.get(backend+f'/api/v1/workspace/executions/{execution_id}/insights').json()
            (artifacts/'diagnostic.json').write_text(json.dumps(dict(insights=summary,
                cases=page.request.get(backend+f'/api/v1/executions/{execution_id}/cases').json(),
                steps=page.request.get(backend+f'/api/v1/executions/{execution_id}/steps').json()),indent=2),encoding='utf-8')
            assert summary['passed_tests']>0,summary
            assert summary['failed_tests']>=2,summary
            assert summary['healing']['verified']>=1,summary
            assert summary['areas_to_fix'],summary
            page.screenshot(path=str(artifacts/'live-execution.png'),full_page=True)
            page.get_by_role('link',name='Health & Insights',exact=True).click()
            expect(page.get_by_text('Observed functional quality',exact=False)).to_be_visible()
            page.screenshot(path=str(artifacts/'health-insights.png'),full_page=True)
            page.get_by_role('link',name='Ask Z-Test',exact=True).first.click()
            page.get_by_role('button',name='Summarise my latest execution').click()
            expect(page.locator('.message.assistant')).to_contain_text(execution_id,timeout=15000)
            page.get_by_label('Message Ask Z-Test').fill('Show failure screenshots')
            page.get_by_role('button',name='Send message',exact=True).click()
            page.locator('.message.assistant summary').filter(has_text='evidence').click()
            expect(page.get_by_role('link',name='Open evidence').first).to_be_visible(timeout=15000)
            evidence_link = page.get_by_role('link',name='Open evidence').first.get_attribute('href')
            evidence_file = page.request.get(evidence_link.replace('http://127.0.0.1:8000', backend))
            assert evidence_file.ok
            assert evidence_file.body().startswith(b'\x89PNG')
            page.screenshot(path=str(artifacts/'assistant.png'),full_page=True)
            page.get_by_role('link',name='Reports',exact=True).click()
            with page.expect_download() as dl:
                page.get_by_role('link',name='PDF',exact=True).first.click()
            dl.value.save_as(str(artifacts/'application-report.pdf'))
            assert (artifacts/'application-report.pdf').read_bytes().startswith(b'%PDF')
            assert b'/Subtype /Image' in (artifacts/'application-report.pdf').read_bytes()
            page.get_by_role('link',name='Test History',exact=True).click()
            page.get_by_text('An isolated testing environment and approved preconditions').click()
            page.get_by_role('button',name='Prepare retest',exact=True).click()
            expect(page.get_by_role('button',name='Confirm and start retest')).to_be_visible(timeout=10000)
            page.get_by_role('button',name='Confirm and start retest').click()
            expect(page.get_by_role('heading',name='Watch the evidence build.')).to_be_visible(timeout=15000)
            retest_id=page.url.split('execution=')[1]
            assert retest_id != execution_id
            for _ in range(120):
                replay=page.request.get(backend+f'/api/v1/executions/{retest_id}').json()
                if replay['status'] in {'completed','failed','cancelled','interrupted'}:
                    break
                page.wait_for_timeout(500)
            assert replay['status']=='completed',replay
            original_after = page.request.get(backend+f'/api/v1/executions/{execution_id}').json()
            assert original_after['passed_count'] == state['passed_count']
            assert original_after['failed_count'] == state['failed_count']
            assert not errors,errors
            # Responsive navigation and layout on a phone-sized viewport.
            page.set_viewport_size({'width':390,'height':844})
            page.goto(ui+'/')
            page.get_by_role('button',name='Open navigation menu').click()
            expect(page.get_by_role('dialog',name='Mobile navigation')).to_be_visible()
            page.screenshot(path=str(artifacts/'mobile-navigation.png'),full_page=True)
            (artifacts/'browser-results.json').write_text(json.dumps(dict(execution_id=execution_id,retest_id=retest_id,
                elapsed_seconds=round(time.monotonic()-started,2),insights=summary,page_errors=errors,live_groq_tokens=0),indent=2),encoding='utf-8')
            browser.close()
    finally:
        server.should_exit=True
        thread.join(timeout=10)
        demo.shutdown()
        frontend.shutdown()
        dispose_engine()
        get_settings.cache_clear()
