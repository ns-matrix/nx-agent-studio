"""Browser automation engine.

- Playwright is the primary engine; Selenium is an optional fallback.
- Every agent gets an isolated browser context (no shared cookies/storage).
- Navigation is guarded: external URLs require an explicit host allow-list
  (HTTPS only). Local fixtures (``data:`` / ``set_content``) are offline.
- CAPTCHA, authentication and access controls are never bypassed.
- Failures are classified (browser_missing, navigation_timeout,
  element_not_found, blocked_navigation, launch_failed, ...) for reporting.
"""
from __future__ import annotations

import html as html_lib
import logging
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .models import FormField, RuntimeSettings

log = logging.getLogger('NX.browser')


class BrowserError(RuntimeError):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind  # browser_missing | launch_failed | navigation_timeout |
                          # element_not_found | blocked_navigation | invalid_state | unknown


PLAYWRIGHT_INSTALL_HINT = 'Run: python -m playwright install chromium'


class NavigationPolicy:
    """Decides which URLs a session may open. Default: offline fixtures only."""

    def __init__(self, allowed_hosts: tuple[str, ...] = (), https_only: bool = True,
                 allow_local: bool = True):
        self.allowed_hosts = tuple(allowed_hosts)
        self.https_only = https_only
        self.allow_local = allow_local  # data:, about:blank, localhost fixtures

    def check(self, url: str) -> None:
        if url.startswith('data:') or url.startswith('about:'):
            if self.allow_local:
                return
            raise BrowserError('blocked_navigation', f'Local URL blocked: {url[:60]}')
        parts = urlsplit(url)
        host = (parts.hostname or '').lower()
        if parts.scheme == 'http' and host in ('localhost', '127.0.0.1', '::1'):
            if self.allow_local:
                return
        if parts.scheme != 'https':
            raise BrowserError('blocked_navigation',
                               f'Only HTTPS navigation allowed: {url[:80]}')
        if parts.username or parts.password:
            raise BrowserError('blocked_navigation', 'Credentials in URL are not allowed')
        if self.https_only and parts.scheme != 'https':
            raise BrowserError('blocked_navigation', 'HTTPS required')
        if host not in self.allowed_hosts:
            raise BrowserError('blocked_navigation',
                               f'Host not allow-listed for this session: {host}')


def _attr(value: str) -> str:
    """Escape a value for use inside a double-quoted CSS attribute selector."""
    return str(value).replace('\\', '\\\\').replace('"', '\\"')


def qa(selector_id: str) -> str:
    return f'[data-qa="{_attr(selector_id)}"]'


def classify_playwright_error(exc: Exception, phase: str) -> BrowserError:
    text = str(exc)
    name = type(exc).__name__
    if "Executable doesn't exist" in text or 'playwright install' in text:
        return BrowserError('browser_missing', f'Chromium is not installed. {PLAYWRIGHT_INSTALL_HINT}')
    if 'Timeout' in name or 'Timeout' in text:
        kind = 'element_not_found' if phase in ('locate', 'fill', 'click', 'wait') else 'navigation_timeout'
        return BrowserError(kind, f'{phase} timed out: {text[:160]}')
    if 'net::ERR' in text or 'Navigation' in name:
        return BrowserError('navigation_timeout', f'Navigation failed: {text[:160]}')
    if 'closed' in text.lower() or 'Target closed' in text:
        return BrowserError('invalid_state', 'Browser session was closed')
    return BrowserError('unknown', f'{phase} failed: {name}: {text[:160]}')


class BrowserSession:
    """One isolated session bound to a single agent."""

    def __init__(self, agent_id: str, engine: str, headless: bool,
                 policy: NavigationPolicy, screenshot_dir: Path, settings: RuntimeSettings,
                 online: bool = False):
        self.agent_id = agent_id
        self.engine = engine            # 'playwright' | 'selenium'
        self.headless = headless
        self.policy = policy
        self.online = online            # True only for authorized external actions
        self.settings = settings
        self.screenshot_dir = screenshot_dir
        self._pw = None
        self._browser = None
        self._context = None
        self._driver = None
        self._page = None
        self._shot_index = 0
        self._lock = threading.Lock()
        self.opened_at = time.monotonic()

    # -- lifecycle ---------------------------------------------------------
    def open(self) -> 'BrowserSession':
        if self.engine == 'selenium':
            self._open_selenium()
        else:
            self._open_playwright()
        log.info('BROWSER | SESSION_OPENED | agent=%s | engine=%s | headless=%s',
                 self.agent_id, self.engine, self.headless)
        return self

    def _open_playwright(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise BrowserError('launch_failed', 'Playwright is not installed') from exc
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=self.headless)
            # Offline by default: local fixtures never touch the network.
            # Only explicitly authorized external actions run online.
            self._context = self._browser.new_context(offline=not self.online,
                                                      accept_downloads=False)
            self._page = self._context.new_page()
            self._page.set_default_timeout(int(self.settings.execution_timeout_s * 1000 / 6))
        except Exception as exc:  # noqa: BLE001 - classified below
            self.close()
            raise classify_playwright_error(exc, 'launch') from exc

    def _open_selenium(self) -> None:  # pragma: no cover - exercised when Selenium is installed
        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
        except ImportError as exc:
            raise BrowserError('launch_failed', 'Selenium is not installed') from exc
        options = Options()
        if self.headless:
            options.add_argument('--headless=new')
        options.add_argument('--disable-gpu')
        try:
            self._driver = webdriver.Chrome(options=options)
            self._driver.set_page_load_timeout(30)
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise BrowserError('launch_failed',
                               f'Selenium Chrome launch failed: {type(exc).__name__}. '
                               'Ensure Chrome and a matching chromedriver are installed.') from exc

    @property
    def page(self):
        if self._page is None:
            raise BrowserError('invalid_state', 'Session is not open')
        return self._page

    def close(self) -> None:
        for closer in (self._context, self._browser, self._pw, self._driver):
            if closer is None:
                continue
            try:
                closer.close() if closer is not self._pw else closer.stop()
            except Exception:  # noqa: BLE001 - cleanup must never raise
                pass
        self._context = self._browser = self._pw = self._page = self._driver = None
        log.info('BROWSER | SESSION_CLOSED | agent=%s', self.agent_id)

    # -- navigation --------------------------------------------------------
    def open_url(self, url: str, wait: str = 'domcontentloaded') -> str:
        self.policy.check(url)
        started = time.monotonic()
        try:
            if self._page is not None:
                self._page.goto(url, wait_until=wait, timeout=30000)
                return self._page.url
            self._driver.get(url)  # pragma: no cover - selenium path
            return self._driver.current_url  # pragma: no cover
        except BrowserError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'navigate') from exc

    def set_html(self, markup: str) -> None:
        """Load local fixture markup without any network access."""
        try:
            if self._page is not None:
                self._page.set_content(markup, wait_until='domcontentloaded')
            else:  # pragma: no cover - selenium path
                from urllib.parse import quote
                self._driver.get('data:text/html;charset=utf-8,' + quote(markup))
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'load fixture') from exc

    # -- reading -----------------------------------------------------------
    def read_text(self, selector: str | None = None) -> str:
        try:
            if self._page is not None:
                loc = self._page.locator(selector) if selector else self._page.locator('body')
                return loc.first.inner_text(timeout=5000)
            return self._driver.find_element(  # pragma: no cover
                'css selector', selector or 'body').text  # pragma: no cover
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'read') from exc

    def extract_elements(self, selector: str, limit: int = 100) -> list[dict]:
        try:
            if self._page is None:  # pragma: no cover - selenium path
                return []
            nodes = self._page.locator(selector)
            count = min(nodes.count(), limit)
            out = []
            for i in range(count):
                el = nodes.nth(i)
                out.append({
                    'tag': el.evaluate('e => e.tagName.toLowerCase()'),
                    'text': (el.inner_text() or '')[:300],
                    'value': el.input_value() if el.evaluate(
                        'e => ["INPUT","TEXTAREA","SELECT"].includes(e.tagName)') else None,
                })
            return out
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'extract') from exc

    def exists(self, selector: str) -> bool:
        try:
            if self._page is not None:
                return self._page.locator(selector).count() > 0
            return bool(self._driver.find_elements('css selector', selector))  # pragma: no cover
        except Exception:  # noqa: BLE001
            return False

    def wait_visible(self, selector: str, timeout_ms: int = 10000) -> None:
        try:
            if self._page is not None:
                self._page.locator(selector).first.wait_for(state='visible', timeout=timeout_ms)
                return
            from selenium.webdriver.support.ui import WebDriverWait  # pragma: no cover
            from selenium.webdriver.support import expected_conditions as EC  # pragma: no cover
            WebDriverWait(self._driver, timeout_ms / 1000).until(  # pragma: no cover
                EC.visibility_of_element_located(('css selector', selector)))
        except Exception as exc:  # noqa: BLE001
            raise BrowserError('element_not_found', f'Not visible: {selector[:80]}') from exc

    # -- actions -----------------------------------------------------------
    def click(self, selector: str) -> None:
        try:
            if self._page is not None:
                self._page.locator(selector).first.click(timeout=10000)
                return
            self._driver.find_element('css selector', selector).click()  # pragma: no cover
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'click') from exc

    def type_text(self, selector: str, value: str, clear: bool = True) -> None:
        try:
            if self._page is not None:
                loc = self._page.locator(selector).first
                loc.wait_for(state='visible', timeout=10000)
                if clear:
                    loc.fill('')
                loc.fill(str(value))
                return
            el = self._driver.find_element('css selector', selector)  # pragma: no cover
            if clear:  # pragma: no cover
                el.clear()
            el.send_keys(str(value))  # pragma: no cover
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'fill') from exc

    def select_option(self, selector: str, value: str) -> None:
        try:
            if self._page is not None:
                self._page.locator(selector).first.select_option(value, timeout=10000)
                return
            from selenium.webdriver.support.ui import Select  # pragma: no cover
            Select(self._driver.find_element('css selector', selector)).select_by_value(
                str(value))  # pragma: no cover
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'select') from exc

    def scroll(self, y: int = 0) -> None:
        try:
            if self._page is not None:
                self._page.evaluate(f'window.scrollTo(0,{int(y)})')
                return
            self._driver.execute_script(f'window.scrollTo(0,{int(y)})')  # pragma: no cover
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'scroll') from exc

    def screenshot(self, label: str = 'shot') -> str:
        """Capture a screenshot into data/screenshots; returns the file path."""
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self._shot_index += 1
        safe = re.sub(r'[^a-zA-Z0-9_-]', '_', label)[:40]
        path = self.screenshot_dir / f'{self.agent_id[:8]}-{safe}-{self._shot_index}.png'
        try:
            if self._page is not None:
                self._page.screenshot(path=str(path))
            else:  # pragma: no cover - selenium path
                self._driver.save_screenshot(str(path))
            return str(path)
        except Exception as exc:  # noqa: BLE001
            log.warning('BROWSER | screenshot failed | %s', type(exc).__name__)
            return ''

    def input_value(self, selector: str) -> str:
        try:
            if self._page is not None:
                return self._page.locator(selector).first.input_value(timeout=5000)
            return self._driver.find_element('css selector', selector).get_attribute(
                'value') or ''  # pragma: no cover
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'read value') from exc

    def inner_text(self, selector: str) -> str:
        return self.read_text(selector)

    def evaluate(self, expression: str, arg=None):
        """Run a JS expression in the page (used by form intelligence)."""
        try:
            if self._page is not None:
                return (self._page.evaluate(expression, arg) if arg is not None
                        else self._page.evaluate(expression))
            return self._driver.execute_script(  # pragma: no cover - selenium
                expression.replace('=>', '=>'))  # pragma: no cover
        except Exception as exc:  # noqa: BLE001
            raise classify_playwright_error(exc, 'evaluate') from exc

    # -- fixture-specific helpers -----------------------------------------
    def section_visible(self, section_id: str) -> bool:
        return self.exists(qa(f'section-{section_id}') + ':not([hidden])')

    def receipt_text(self) -> str:
        try:
            return self.read_text(qa('receipt')).strip()
        except BrowserError:
            return ''

    def form_hidden(self) -> bool:
        try:
            if self._page is not None:
                return bool(self._page.locator('#nxF').count() == 0 or
                            self._page.locator('#nxF').get_attribute('hidden') is not None)
        except Exception:  # noqa: BLE001
            return False
        return False


class BrowserSessionManager:
    """Creates and tracks one isolated session per agent."""

    def __init__(self, settings: RuntimeSettings, screenshot_dir: str | Path = 'data/screenshots'):
        self.settings = settings
        self.screenshot_dir = Path(screenshot_dir)
        self._sessions: dict[str, BrowserSession] = {}
        self._lock = threading.RLock()  # create() nests into close()

    def update_settings(self, settings: RuntimeSettings) -> None:
        self.settings = settings

    def resolve_engine(self, engine: str | None = None) -> str:
        return engine or self.settings.browser_engine

    def create(self, agent_id: str, *, engine: str | None = None,
               policy: NavigationPolicy | None = None,
               online: bool = False) -> BrowserSession:
        with self._lock:
            self.close(agent_id)
            chosen = self.resolve_engine(engine)
            if chosen == 'auto':
                chosen = 'playwright'
            session = BrowserSession(
                agent_id=agent_id, engine=chosen, headless=self.settings.headless,
                policy=policy or NavigationPolicy(), screenshot_dir=self.screenshot_dir,
                settings=self.settings, online=online)
            session.open()
            self._sessions[agent_id] = session
            return session

    def get(self, agent_id: str) -> BrowserSession | None:
        with self._lock:
            return self._sessions.get(agent_id)

    def close(self, agent_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(agent_id, None)
        if session:
            session.close()

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for s in sessions:
            s.close()

    def fill_field(self, session: BrowserSession, field: FormField, value) -> None:
        """Fill one schema field with a validated value (typed dispatch)."""
        fid = field.id
        t = field.type
        if t in ('short_text', 'paragraph', 'email', 'number', 'date', 'time', 'other'):
            session.type_text(qa(fid), str(value))
        elif t == 'dropdown':
            session.select_option(qa(fid), str(value))
        elif t == 'radio':
            session.click(qa(f'{fid}:{value}'))
        elif t == 'checkbox':
            if not isinstance(value, list):
                raise BrowserError('invalid_state', f'{fid}: checkbox needs a list')
            for item in value:
                session.click(qa(f'{fid}:{item}'))
        elif t in ('linear_scale', 'rating'):
            session.click(qa(f'{fid}:{int(value)}'))
        elif t == 'grid_choice':
            if not isinstance(value, dict):
                raise BrowserError('invalid_state', f'{fid}: grid needs an object')
            for row, col in value.items():
                session.click(qa(f'{fid}:{row}:{col}'))
        elif t == 'grid_checkbox':
            if not isinstance(value, dict):
                raise BrowserError('invalid_state', f'{fid}: grid needs an object')
            for row, cols in value.items():
                for col in cols:
                    session.click(qa(f'{fid}:{row}:{col}'))
        else:
            raise BrowserError('invalid_state', f'Unsupported field type: {t}')
