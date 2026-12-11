"""One-off UI verification: Agent Room page loads, no JS errors, room opens."""
import sys
from playwright.sync_api import sync_playwright

BASE = 'http://127.0.0.1:8771'
errors = []

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
    page.on('console', lambda m: errors.append(f'console.{m.type}: {m.text}')
            if m.type == 'error' else None)
    page.goto(BASE, wait_until='networkidle')

    # register personas so rooms exist
    page.evaluate("fetch('api/personas/register',{method:'POST'})")

    # navigate to Agent Room
    page.click('nav button[data-page="room"]')
    page.wait_for_timeout(1500)
    title = page.text_content('#heading')
    print('heading:', title)
    assert title == 'Agent Room', title

    # rooms list rendered?
    page.wait_for_selector('#roomList [data-room]', timeout=8000)
    rooms = page.locator('#roomList [data-room]').count()
    print('rooms rendered:', rooms)
    assert rooms >= 1

    # metrics filled
    print('rmAgents:', page.text_content('#rmAgents'))

    # open first room
    page.locator('#roomList [data-room]').first.click()
    page.wait_for_selector('#roomTabBody', timeout=8000)
    page.wait_for_timeout(800)
    print('room title:', page.text_content('#roomTitle'))
    assert 'room v' in page.text_content('#roomTitle')

    # walk every tab
    for tab in ('memory', 'notebook', 'skills', 'perms', 'learn', 'activity',
                'overview'):
        page.click(f'#roomTabs [data-rtab="{tab}"]')
        page.wait_for_timeout(700)
        body = page.text_content('#roomTabBody') or ''
        print(f'tab {tab}: {len(body)} chars',
              'ERROR' if 'undefined' in body or '[object Object]' in body else 'ok')
        assert 'undefined' not in body, f'{tab}: undefined rendered'

    # forms page: arena panel present
    page.click('nav button[data-page="forms"]')
    page.wait_for_timeout(800)
    assert page.locator('#arenaForms').count() == 1, 'arena panel missing'
    assert page.locator('#arenaGenerate').count() == 1
    print('arena panel: present')

    # authorize a form via UI
    page.fill('#arenaUrl', 'https://forms.gle/ui-check-1')
    page.click('#arenaAuthorize')
    page.wait_for_timeout(1200)
    arena_text = page.text_content('#arenaForms') or ''
    print('arena forms after authorize:', arena_text[:120])
    assert 'ui-check-1' in arena_text

    browser.close()

if errors:
    print('JS ERRORS:')
    for e in errors:
        print(' -', e)
    sys.exit(1)
print('UI CHECK OK — no JS errors')
