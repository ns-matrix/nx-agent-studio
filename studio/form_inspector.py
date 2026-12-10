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
            return {'title':page.title(),'url':page.url,'questions':page.locator('[role=listitem]').all_inner_texts(),'scope':'Visible section only; no answers or submissions'}
        finally: browser.close()
