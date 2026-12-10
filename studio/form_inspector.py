"""Read-only Google Forms inspection using isolated Playwright contexts."""
from urllib.parse import urlsplit
def allowed(url):
    p=urlsplit(url)
    return p.scheme=='https' and not p.username and not p.password and p.port in (None,443) and ((p.hostname=='forms.gle') or (p.hostname=='docs.google.com' and p.path.startswith('/forms/')))
def inspect_form(url):
    if not allowed(url): raise ValueError('Use a Google Forms HTTPS URL')
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        try:
            page=browser.new_page(accept_downloads=False)
            def guard(route):
                if route.request.is_navigation_request() and not allowed(route.request.url):
                    route.abort()
                elif route.request.method not in ('GET','HEAD'):
                    route.abort()
                else: route.continue_()
            page.route('**/*',guard)
            page.goto(url,wait_until='domcontentloaded',timeout=30000)
            page.locator('[role=listitem]').first.wait_for(timeout=15000)
            fields=page.locator('[role=listitem]').evaluate_all("""nodes => nodes.map((n,i)=>({
                id:'q_'+(i+1), question:(n.querySelector('[role=heading]')?.innerText || n.innerText.split('\\n')[0] || '').trim(),
                required:!!n.querySelector('[aria-required=true]') || !!n.querySelector('[role=heading]')?.innerText.includes('*'),
                options:[...new Set([...n.querySelectorAll('[role=radio],[role=checkbox],[role=option]')].map(e=>e.getAttribute('aria-label')||e.getAttribute('data-value')||e.innerText).filter(Boolean))],
                type:n.querySelector('[role=radio]')?'radio':n.querySelector('[role=checkbox]')?'checkbox':n.querySelector('[role=listbox]')?'dropdown':n.querySelector('textarea')?'paragraph':n.querySelector('input')?'text':'unsupported'
            }))""")
            return {'title':page.title(),'url':page.url,'questions':page.locator('[role=listitem]').all_inner_texts(),'fields':fields,'scope':'Visible section only; no answers or submissions'}
        finally: browser.close()
