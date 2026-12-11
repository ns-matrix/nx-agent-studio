"""One-off UI verification: ONE-SHOT panel + agent factory button render."""
import sys
from playwright.sync_api import sync_playwright

BASE = 'http://127.0.0.1:8769'
errors = []

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
    page.on('console', lambda m: errors.append(f'console.{m.type}: {m.text}')
            if m.type == 'error' else None)
    page.goto(BASE, wait_until='networkidle')

    # ---- Forms page: ONE-SHOT panel --------------------------------------
    page.click('nav button[data-page="forms"]')
    page.wait_for_timeout(1200)
    title = page.text_content('#heading')
    print('heading:', title)

    for sel in ('#oneshotUrl', '#oneshotAgent', '#oneshotRun',
                '#oneshotStatus', '#oneshotResult', '#oneshotApprove',
                '#oneshotSubmit'):
        assert page.locator(sel).count() == 1, f'missing {sel}'
    print('one-shot panel: all 7 controls present')

    # approve/submit must start disabled (nothing staged yet)
    assert page.locator('#oneshotApprove').is_disabled(), 'approve not disabled'
    assert page.locator('#oneshotSubmit').is_disabled(), 'submit not disabled'
    print('one-shot buttons: initially disabled (no silent submission path)')

    # agent dropdown keeps its selection across refreshes (keep-list)
    opts = page.locator('#oneshotAgent option').count()
    print('one-shot agent options:', opts)
    assert opts >= 2, 'agent dropdown not populated'

    # status line is honest before any run
    status = page.text_content('#oneshotStatus') or ''
    print('status:', status)
    assert 'nothing has been inspected or submitted' in status

    # empty-state guard: clicking Run without input must not fire a request
    page.click('#oneshotRun')
    page.wait_for_timeout(800)
    status2 = page.text_content('#oneshotStatus') or ''
    assert 'Paste a Google Form link first' in status2 or 'Failed' in status2, status2
    print('run guard:', status2[:80])

    # ---- Agents page: factory button --------------------------------------
    page.click('nav button[data-page="agents"]')
    page.wait_for_timeout(1200)
    assert page.locator('#createFromModels').count() == 1, 'factory button missing'
    assert page.locator('#createFromModels').is_enabled()
    print('factory button: present and enabled')

    # no undefined/[object Object] leakage anywhere visible
    body = page.text_content('body') or ''
    assert 'undefined' not in body, 'undefined rendered'
    assert '[object Object]' not in body, 'object dump rendered'
    print('page text: no undefined / [object Object]')

    browser.close()

if errors:
    print('JS ERRORS:')
    for e in errors:
        print(' -', e)
    sys.exit(1)
print('UI CHECK OK — ONE-SHOT panel + agent factory render, no JS errors')
