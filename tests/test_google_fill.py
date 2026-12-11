"""Browser-marked: Google-DOM-like fill strategies against a local fixture.

Validates the locator strategies ported from the working Selenium samples
(Google_Form_Automation*.py) on markup that mimics Google Forms:
- [role=listitem] question containers (index fast path + text fallback)
- normalized exact-then-substring option matching ('18-25' -> '18\u201325')
- custom dropdown: open [role=listbox], pick a VISIBLE page-level [role=option]
- grid rows addressed per-<tr> with column matching (pick_column port)
- the <span>Submit</span> control and the "response recorded" confirmation

Offline only: a local fixture, no network, nothing external is submitted.
"""
import pytest

from studio import arena
from studio.browser_engine import BrowserSessionManager, NavigationPolicy
from studio.models import RuntimeSettings

FIXTURE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Google-like fixture</title>
<style>
  /* Google's controls have real dimensions; zero-size divs are "not visible". */
  [role=radio], [role=checkbox] { display:inline-block; width:18px; height:18px; margin:2px; }
  [role=listitem] { padding:6px; margin:4px; border:1px solid #ccc; }
  [role=listbox] { display:inline-block; min-width:80px; min-height:18px;
                   border:1px solid #888; padding:2px; }
  #submitBtn { display:inline-block; padding:6px 14px; background:#1a73e8;
               color:#fff; cursor:pointer; }
</style>
</head>
<body>
<div role="listitem">
  <div role="heading">Full name *</div>
  <input type="text" aria-label="Full name">
</div>
<div role="listitem">
  <div role="heading">Age range *</div>
  <div role="radio" data-value="18\u201325" aria-label="18\u201325" tabindex="0"></div>
  <div role="radio" data-value="26\u201335" aria-label="26\u201335" tabindex="0"></div>
</div>
<div role="listitem">
  <div role="heading">How often do you shop online?</div>
  <div role="listbox" aria-label="Frequency"><span>Select</span></div>
</div>
<div role="listitem">
  <div role="heading">Service quality</div>
  <table><tbody>
    <tr><th>Delivery</th><td>
      <div role="radio" aria-label="Agree"></div>
      <div role="radio" aria-label="Disagree"></div>
    </td></tr>
    <tr><th>Support</th><td>
      <div role="radio" aria-label="Agree"></div>
      <div role="radio" aria-label="Disagree"></div>
    </td></tr>
  </tbody></table>
</div>
<div style="margin-top:24px"><span id="submitBtn">Submit</span></div>
<script>
document.querySelectorAll('[role=radio]').forEach(r => r.addEventListener(
  'click', () => r.setAttribute('aria-checked', 'true')));
const lb = document.querySelector('[role=listbox]');
lb.addEventListener('click', () => {
  window.__listOpened = true;
  ['Weekly', 'Monthly', 'Yearly'].forEach(v => {
    const o = document.createElement('div');
    o.setAttribute('role', 'option');
    o.setAttribute('data-value', v);
    o.textContent = v;
    o.addEventListener('click', () => { window.__picked = v; });
    document.body.appendChild(o);
  });
});
document.getElementById('submitBtn').addEventListener('click', () => {
  window.__submitted = true;
  document.body.insertAdjacentHTML('beforeend',
    '<div id="receipt">Your response has been recorded</div>');
});
</script>
</body></html>"""


@pytest.mark.browser
def test_google_like_fill_strategies():
    browsers = BrowserSessionManager(RuntimeSettings())
    session = browsers.create('fill-fixture', engine='playwright',
                              policy=NavigationPolicy())
    try:
        session.set_html(FIXTURE)
        page = session.page
        items = page.locator('[role=listitem]')
        assert items.count() == 4

        # 1) text input inside its listitem
        arena._fill_field(page, {'type': 'short_text'}, 'Atlas', items.nth(0))
        assert page.locator('input[type=text]').input_value() == 'Atlas'

        # 2) radio: answer '18-25' must match the en-dash data-value
        assert arena._norm('18\u201325') == '18-25'
        arena._fill_field(page, {'type': 'radio'}, '18-25', items.nth(1))
        assert page.locator('[data-value="18\u201325"]'
                            ).get_attribute('aria-checked') == 'true'
        assert page.locator('[data-value="26\u201335"]'
                            ).get_attribute('aria-checked') is None

        # 3) Google-style dropdown: open listbox, pick a visible page-level
        #    option (rendered outside the question container)
        arena._fill_field(page, {'type': 'dropdown'}, 'Monthly', items.nth(2))
        assert page.evaluate('window.__listOpened') is True
        assert page.evaluate('window.__picked') == 'Monthly'

        # 4) grid: per-<tr> row containers + column matching (pick_column)
        arena._fill_field(page, {
            'type': 'grid_choice',
            'row_options': ['Delivery', 'Support'],
            'options': ['Agree', 'Disagree'],
        }, {'Delivery': 'Agree', 'Support': 'Disagree'}, items.nth(3))
        assert page.locator('[aria-checked=true]').count() == 3

        # 5) question container: stale inspector index falls back to text
        stale = arena._question_item(page, items, {
            'id': 'q_stale', 'text': 'How often do you shop online?',
            'locator': {'index': 99}}, timeout_ms=600)
        assert 'How often' in stale.inner_text()
        with pytest.raises(Exception, match='Question container not found'):
            arena._question_item(page, items, {
                'id': 'q_missing', 'text': 'No such question',
                'locator': {'index': 99}}, timeout_ms=600)

        # 6) Google-style submit control + honest confirmation checks
        arena._click_submit(page)
        assert page.evaluate('window.__submitted') is True
        body = page.locator('body').inner_text()
        assert arena._confirmed(page.url, body) is True
        assert arena._confirmed(
            'https://docs.google.com/forms/d/e/x/formResponse', '') is True
        assert arena._confirmed(
            'https://forms.gle/x', 'Submit another response') is True
        assert arena._confirmed(
            'https://forms.gle/x', 'Something went wrong') is False
    finally:
        browsers.close('fill-fixture')


@pytest.mark.browser
def test_generic_submit_button_still_works():
    """The legacy <button type=submit> path (local fixtures) is preserved."""
    browsers = BrowserSessionManager(RuntimeSettings())
    session = browsers.create('fill-fixture-2', engine='playwright',
                              policy=NavigationPolicy())
    try:
        session.set_html(
            '<form><input id="q"><button type="submit">Send</button></form>'
            '<script>document.querySelector("button").addEventListener('
            '"click", e => { e.preventDefault();'
            ' window.__sent = true; });</script>')
        arena._click_submit(session.page)
        assert session.page.evaluate('window.__sent') is True
    finally:
        browsers.close('fill-fixture-2')
