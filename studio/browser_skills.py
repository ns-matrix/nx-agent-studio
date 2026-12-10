"""Offline browser skill verification; never sends survey responses."""
from playwright.sync_api import sync_playwright
import time

FIXTURE = """<html><body><h1>Browser QA fixture</h1>
<label>Name <input id="name"></label><label>Category <select id="category">
<option value="">Choose</option><option value="test">Test</option></select></label>
<button id="check" onclick="document.querySelector('#result').textContent=document.querySelector('#name').value && document.querySelector('#category').value ? 'Verified' : 'Missing'">Validate locally</button>
<p id="result"></p><div style="height:1500px"></div></body></html>"""

def exercise_skills(agent_id, emit=lambda event: None):
    events=[]
    def step(skill, action):
        start=time.monotonic()
        try:
            action()
            event=dict(agent_id=agent_id,skill=skill,status='completed',duration_ms=round((time.monotonic()-start)*1000))
        except Exception as exc:
            event=dict(agent_id=agent_id,skill=skill,status='failed',error=str(exc)[:500])
            events.append(event)
            emit(event)
            raise
        events.append(event)
        emit(event)
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        try:
            context=browser.new_context(offline=True)
            page=context.new_page()
            step('open_url',lambda: page.goto('about:blank'))
            page.set_content(FIXTURE)
            def read():
                assert page.get_by_role('heading').inner_text()=='Browser QA fixture'
            step('read_page',read)
            step('type_text',lambda: page.locator('#name').fill('Synthetic QA fixture'))
            step('select_option',lambda: page.locator('#category').select_option('test'))
            def fill_check():
                assert page.locator('#name').input_value()=='Synthetic QA fixture'
                assert page.locator('#category').input_value()=='test'
            step('fill_form',fill_check)
            step('click',lambda: page.locator('#check').click())
            step('scroll',lambda: page.evaluate('window.scrollTo(0,document.body.scrollHeight)'))
            def verify():
                assert page.locator('#result').inner_text()=='Verified'
            step('verify_action',verify)
            step('screenshot',lambda: page.screenshot())
        finally:
            browser.close()
    return events
