"""One-off UI verification: Board page + V7 Tasks execution panel render."""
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

    # ---- Board page ------------------------------------------------------
    page.click('nav button[data-page="board"]')
    page.wait_for_timeout(1500)
    title = page.text_content('#heading')
    print('heading:', title)
    assert title == 'Digital Board', title

    page.wait_for_selector('#boardColumns .boardCol', timeout=8000)
    cols = page.locator('#boardColumns .boardCol').count()
    cards = page.locator('#boardColumns .boardCard').count()
    print(f'board columns: {cols}, agent cards: {cards}')
    assert cols >= 4 and cards >= 1

    sched = page.text_content('#schedInfo') or ''
    print('scheduler info:', sched[:100])
    assert 'scheduler' in sched
    assert page.locator('#teamTaskForm').count() == 1, 'team task form missing'
    print('team task form: present')

    # ---- Tasks page: V7 execution panel ---------------------------------
    page.click('nav button[data-page="tasks"]')
    page.wait_for_timeout(1500)
    assert page.locator('#execForm').count() == 1, 'exec form missing'
    assert page.locator('#execAgents input').count() >= 1, 'no agents listed'
    print('exec form + agent list: present')

    page.wait_for_selector('#execList [data-exec]', timeout=8000)
    runs = page.locator('#execList [data-exec]').count()
    print('executions listed:', runs)
    assert runs >= 1

    # open the first execution in the inspector
    page.locator('#execList [data-exec]').first.click()
    page.wait_for_selector('#execInspector table', timeout=8000)
    body = page.text_content('#execInspector') or ''
    print('inspector chars:', len(body))
    assert 'undefined' not in body, 'undefined rendered in inspector'
    assert '[object Object]' not in body, 'object dump rendered in inspector'
    steps = page.locator('#execInspector table tbody tr').count()
    print('step rows:', steps)
    assert steps >= 3, 'expected tool + verify steps'
    assert 'Verification' in body and 'Result' in body
    # status + verification pills present
    assert 'verified' in body or 'unverified' in body
    print('inspector: steps, verification and result rendered')

    # ---- Board activity + finished tasks render -------------------------
    page.click('nav button[data-page="board"]')
    page.wait_for_timeout(1200)
    act = page.text_content('#boardActivity') or ''
    print('activity chars:', len(act))
    assert 'undefined' not in act and '[object Object]' not in act

    browser.close()

if errors:
    print('JS ERRORS:')
    for e in errors:
        print(' -', e)
    sys.exit(1)
print('UI CHECK OK — Board + V7 execution inspector render, no JS errors')
