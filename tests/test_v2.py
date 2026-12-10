from fastapi.testclient import TestClient
from studio.web import app
from studio.form_inspector import allowed

def test_form_url_validation():
    assert allowed('https://forms.gle/example')
    assert allowed('https://docs.google.com/forms/d/e/example/viewform')
    assert not allowed('http://localhost:8769')
    assert not allowed('https://docs.google.com.evil.test/forms/x')

def test_dashboard_and_inspection(monkeypatch):
    monkeypatch.setattr('studio.web.inspect_form', lambda url: {'title':'QA fixture','questions':['Example']})
    with TestClient(app) as client:
        assert 'graph' in client.get('/').text
        assert client.post('/api/forms/inspect',json={'url':'https://forms.gle/example'}).json()['title']=='QA fixture'

def test_browser_dashboard():
    from playwright.sync_api import sync_playwright
    from pathlib import Path
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        try:
            page=browser.new_page()
            page.route('http://studio.test/**', lambda route: route.fulfill(
                status=200,content_type='text/html',body=Path('static/index.html').read_text(encoding='utf-8')) if route.request.url=='http://studio.test/' else route.fulfill(status=200,json=[] if route.request.url.endswith(('agents','runs')) else {'workers':5,'model':'mock','endpoint':'mock'}))
            page.goto('http://studio.test/')
            page.get_by_role('button',name='Task assignments').click()
            assert page.locator('#formUrl').is_visible()
            assert page.locator('#reviewForm').is_disabled()
        finally:
            browser.close()
