"""V7 tool registry — the hands and eyes of every NX agent.

Declares the executable tool surface (browser, form intelligence, shared
context, memory, notebook, learning, external submission) with:

- a JSON schema per tool, used both for OpenAI-compatible tool calling and
  for the structured-action fallback protocol;
- a required permission SCOPE per tool, enforced by the backend through
  :func:`studio.permission_engine.require_scope` on every invocation —
  agents can never self-elevate (there is no agent-callable grant path);
- audit-safe argument redaction before any tool call is persisted.

Handlers receive a :class:`ToolContext` built by the agent runtime; browser
tools lazily create one isolated session (per agent, per execution) whose
:class:`~studio.browser_engine.NavigationPolicy` allow-list is derived from
the URL the user supplied for the task.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from . import memory_engine, notebook_engine, permission_engine
from .browser_engine import BrowserError, NavigationPolicy
from .room_errors import RoomError

log = logging.getLogger('NX.tools')

#: argument keys whose values are never persisted in audit rows
SENSITIVE_KEYS = frozenset(
    {'password', 'passwd', 'secret', 'token', 'api_key', 'apikey',
     'authorization', 'credential', 'cookie'})

MAX_ARG_VALUE = 120        # audit truncation for typed values
MAX_OBSERVATION = 6000     # tool result text fed back to the model


class ToolError(RuntimeError):
    """Recoverable tool failure: the runtime feeds it back as an observation."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class ToolDenied(RuntimeError):
    """Permission gate rejected the tool → execution status 'blocked'."""

    def __init__(self, scope: str, message: str):
        super().__init__(message)
        self.scope = scope
        self.kind = 'permission_denied'


@dataclass
class ToolDef:
    name: str
    description: str
    scope: str                       # READ | WRITE | BROWSER | EXTERNAL ...
    parameters: dict[str, Any]       # JSON schema (object)
    handler: Callable[['ToolContext', dict], dict]
    kind: str = 'local'              # local | browser | external

    def openai(self) -> dict:
        return {'type': 'function', 'function': {
            'name': self.name, 'description': self.description,
            'parameters': self.parameters}}


@dataclass
class ToolContext:
    """Per-execution tool environment: store, agent, lazy browser session.

    ``allowed_url`` is the source URL the *user* supplied for the task —
    it is the only navigation authorization; the URL a model asks to open
    never widens the allow-list.
    """
    store: Any
    agent_id: str
    browsers: Any
    execution_id: str = ''
    allowed_url: str = ''
    shared_context: dict | None = None     # shared_context payload (if any)
    session: Any = None                    # current BrowserSession (lazy)
    current_url: str = ''
    _policy_host: str = ''

    def policy_for(self, url: str) -> NavigationPolicy:
        """Allow-list derived from the task's authorized URL (HTTPS + host)."""
        parts = urlsplit(url or '')
        host = (parts.hostname or '').lower()
        if host in ('localhost', '127.0.0.1', '::1') or parts.scheme == 'data' \
                or not host:
            return NavigationPolicy(allowed_hosts=(), https_only=True)
        return NavigationPolicy(allowed_hosts=(host,), https_only=True)

    def ensure_session(self, url: str = ''):
        """Create/reuse this agent's isolated session.

        The session policy is derived from the task's authorized URL only —
        navigating anywhere else fails inside ``open_url`` with
        ``blocked_navigation`` (backend enforcement, not prompt wording).
        """
        if self.session is None:
            self._policy_host = (urlsplit(self.allowed_url).hostname or '').lower()
            # BrowserSessionManager.create() closes any previous session first.
            self.session = self.browsers.create(
                self.agent_id, policy=self.policy_for(self.allowed_url))
        return self.session

    def close(self) -> None:
        if self.session is not None:
            try:
                self.browsers.close(self.agent_id)
            except Exception:  # noqa: BLE001 - cleanup must never raise
                pass
            self.session = None


def _trim(value: Any, limit: int = MAX_OBSERVATION) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f'… [truncated {len(value) - limit} chars]'
    return value


# --------------------------------------------------------------------------- #
# Handlers
# --------------------------------------------------------------------------- #
def _browser_open(ctx: ToolContext, args: dict) -> dict:
    url = str(args.get('url') or '').strip()
    if not url:
        raise ToolError('invalid_args', 'browser.open requires a url')
    session = ctx.ensure_session(url)
    final_url = session.open_url(url)
    ctx.current_url = final_url
    try:
        title = session.page.title()
    except Exception:  # noqa: BLE001
        title = ''
    return {'url': final_url, 'title': title,
            'engine': session.engine, 'online': session.online}


def _browser_read(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    selector = args.get('selector') or None
    return {'url': ctx.current_url, 'text': _trim(session.read_text(selector))}


def _browser_extract(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    selector = str(args.get('selector') or 'body')
    limit = max(1, min(int(args.get('limit') or 100), 200))
    return {'selector': selector,
            'elements': session.extract_elements(selector, limit=limit)}


def _browser_screenshot(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    path = session.screenshot(str(args.get('label') or 'agent'))
    if not path:
        raise ToolError('screenshot_failed', 'Screenshot could not be captured')
    return {'path': path, 'note': 'captured for the audit trail; '
            'vision interpretation is not implemented in V7'}


def _browser_click(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    selector = str(args.get('selector') or '')
    if not selector:
        raise ToolError('invalid_args', 'browser.click requires a selector')
    session.click(selector)
    return {'clicked': selector}


def _browser_type(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    selector = str(args.get('selector') or '')
    if not selector:
        raise ToolError('invalid_args', 'browser.type requires a selector')
    value = str(args.get('value') if args.get('value') is not None else '')
    session.type_text(selector, value)
    return {'typed': selector, 'characters': len(value)}


def _browser_select(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    selector = str(args.get('selector') or '')
    value = str(args.get('value') or '')
    if not selector or not value:
        raise ToolError('invalid_args', 'browser.select requires selector and value')
    session.select_option(selector, value)
    return {'selected': value, 'selector': selector}


def _browser_scroll(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    y = int(args.get('y') or 0)
    session.scroll(y)
    return {'scrolled_to': y}


def _browser_wait(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    selector = str(args.get('selector') or '')
    if not selector:
        raise ToolError('invalid_args', 'browser.wait requires a selector')
    timeout = max(500, min(int(args.get('timeout_ms') or 10000), 15000))
    session.wait_visible(selector, timeout_ms=timeout)
    return {'visible': True, 'selector': selector}


def _browser_verify(ctx: ToolContext, args: dict) -> dict:
    session = ctx.ensure_session()
    selector = str(args.get('selector') or '')
    should_exist = bool(args.get('should_exist', True))
    found = session.exists(selector)
    return {'ok': found == should_exist, 'selector': selector,
            'found': found, 'expected': should_exist}


def _form_extract(ctx: ToolContext, args: dict) -> dict:
    from . import form_intelligence
    url = str(args.get('url') or ctx.current_url or '').strip()
    if not url:
        raise ToolError('invalid_args', 'form.extract requires a url')
    schema = form_intelligence.extract(url, ctx=ctx)
    ctx.current_url = schema.get('url', url)
    return schema


def _context_read(ctx: ToolContext, args: dict) -> dict:
    if not ctx.shared_context:
        raise ToolError('no_context',
                        'No shared context for this execution yet. Use '
                        'form.extract or browser.open first.')
    payload = dict(ctx.shared_context)
    payload['payload'] = _trim(payload.get('payload') or {},
                               int(args.get('max_chars') or MAX_OBSERVATION))
    return payload


def _memory_read(ctx: ToolContext, args: dict) -> dict:
    kind = args.get('kind') or None
    query = str(args.get('query') or '')
    limit = max(1, min(int(args.get('limit') or 50), 100))
    items = memory_engine.list_memories(ctx.store, ctx.agent_id, kind=kind,
                                        query=query, limit=limit)
    return {'memories': [{'id': m['id'], 'kind': m['kind'],
                          'content': _trim(m['content'], 1200),
                          'updated_at': m['updated_at']} for m in items]}


def _memory_write(ctx: ToolContext, args: dict) -> dict:
    kind = str(args.get('kind') or 'short_term')
    content = str(args.get('content') or '').strip()
    if not content:
        raise ToolError('invalid_args', 'memory.write requires content')
    item = memory_engine.add_memory(
        ctx.store, ctx.agent_id, kind, content,
        source=str(args.get('source') or f'execution:{ctx.execution_id}'))
    return {'id': item['id'], 'kind': item['kind'], 'version': item['version']}


def _notebook_read(ctx: ToolContext, args: dict) -> dict:
    section = args.get('section') or None
    limit = max(1, min(int(args.get('limit') or 50), 100))
    items = notebook_engine.list_entries(ctx.store, ctx.agent_id,
                                         section=section, limit=limit)
    return {'entries': [{'id': e['id'], 'section': e['section'],
                         'title': e['title'], 'body': _trim(e['body'], 1500),
                         'updated_at': e['updated_at']} for e in items]}


def _notebook_write(ctx: ToolContext, args: dict) -> dict:
    section = str(args.get('section') or 'notes')
    title = str(args.get('title') or '')[:200]
    body = str(args.get('body') or '').strip()
    if not body:
        raise ToolError('invalid_args', 'notebook.write requires a body')
    item = notebook_engine.add_entry(ctx.store, ctx.agent_id, section,
                                     title, body)
    return {'id': item['id'], 'section': item['section']}


def _learning_record(ctx: ToolContext, args: dict) -> dict:
    lesson = str(args.get('lesson') or '').strip()
    outcome = str(args.get('outcome') or '').strip()
    if not lesson:
        raise ToolError('invalid_args', 'learning.record requires a lesson')
    body = f'Outcome: {outcome or "not stated"}\nLesson: {lesson}'
    item = notebook_engine.add_entry(
        ctx.store, ctx.agent_id, 'learning_journal',
        f'Execution {ctx.execution_id[:8]}'[:200], body)
    return {'id': item['id'], 'section': 'learning_journal'}


def _form_submit(ctx: ToolContext, args: dict) -> dict:
    """External submission — disabled by default (501 gate in ``genuine``)."""
    from .genuine import GenuineError, submit_external
    url = str(args.get('url') or '').strip()
    if not url:
        raise ToolError('invalid_args', 'form.submit requires a url')
    try:
        return submit_external(url, str(args.get('approval_id') or ''),
                               store=ctx.store)
    except GenuineError as exc:
        raise ToolError(exc.kind, str(exc)) from exc


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #
_STR = {'type': 'string'}
_OBJ = {'type': 'object'}

TOOLS: dict[str, ToolDef] = {}


def _register(tool: ToolDef) -> ToolDef:
    TOOLS[tool.name] = tool
    return tool


_register(ToolDef(
    'browser.open', 'Open an authorized URL in an isolated browser context.',
    'BROWSER', _OBJ | {'properties': {'url': _STR}, 'required': ['url']},
    _browser_open, kind='browser'))
_register(ToolDef(
    'browser.read', 'Read the visible text of the current page (or a CSS selector).',
    'BROWSER', _OBJ | {'properties': {'selector': _STR}}, _browser_read,
    kind='browser'))
_register(ToolDef(
    'browser.extract', 'Extract structured elements (tag/text/value) via CSS selector.',
    'BROWSER', _OBJ | {'properties': {'selector': _STR,
                                      'limit': {'type': 'integer'}},
                       'required': ['selector']}, _browser_extract, kind='browser'))
_register(ToolDef(
    'browser.screenshot', 'Capture a screenshot of the current page for the audit trail.',
    'BROWSER', _OBJ | {'properties': {'label': _STR}}, _browser_screenshot,
    kind='browser'))
_register(ToolDef(
    'browser.click', 'Click an element matched by CSS selector.',
    'BROWSER', _OBJ | {'properties': {'selector': _STR}, 'required': ['selector']},
    _browser_click, kind='browser'))
_register(ToolDef(
    'browser.type', 'Type text into an input/textarea matched by CSS selector.',
    'BROWSER', _OBJ | {'properties': {'selector': _STR, 'value': _STR},
                       'required': ['selector', 'value']}, _browser_type,
    kind='browser'))
_register(ToolDef(
    'browser.select', 'Select a dropdown option by value.',
    'BROWSER', _OBJ | {'properties': {'selector': _STR, 'value': _STR},
                       'required': ['selector', 'value']}, _browser_select,
    kind='browser'))
_register(ToolDef(
    'browser.scroll', 'Scroll the page vertically to y pixels.',
    'BROWSER', _OBJ | {'properties': {'y': {'type': 'integer'}}}, _browser_scroll,
    kind='browser'))
_register(ToolDef(
    'browser.wait', 'Wait until a CSS selector becomes visible.',
    'BROWSER', _OBJ | {'properties': {'selector': _STR,
                                      'timeout_ms': {'type': 'integer'}},
                       'required': ['selector']}, _browser_wait, kind='browser'))
_register(ToolDef(
    'browser.verify', 'Check whether an element exists (condition check).',
    'BROWSER', _OBJ | {'properties': {'selector': _STR,
                                      'should_exist': {'type': 'boolean'}},
                       'required': ['selector']}, _browser_verify, kind='browser'))
_register(ToolDef(
    'form.extract', 'Extract a form (or page) into a structured JSON schema: '
    'title, sections, questions, options, required flags. Read-only; never '
    'submits.',
    'BROWSER', _OBJ | {'properties': {'url': _STR}}, _form_extract, kind='browser'))
_register(ToolDef(
    'context.read', 'Read the shared task context extracted once for this task.',
    'READ', _OBJ | {'properties': {'max_chars': {'type': 'integer'}}},
    _context_read))
_register(ToolDef(
    'memory.read', 'Search the agent\'s own persistent memory.',
    'READ', _OBJ | {'properties': {'kind': _STR, 'query': _STR,
                                   'limit': {'type': 'integer'}}}, _memory_read))
_register(ToolDef(
    'memory.write', 'Save information into the agent\'s own persistent memory.',
    'WRITE', _OBJ | {'properties': {'kind': _STR, 'content': _STR, 'source': _STR},
                     'required': ['content']}, _memory_write))
_register(ToolDef(
    'notebook.read', 'Read the agent\'s personal notebook entries.',
    'READ', _OBJ | {'properties': {'section': _STR,
                                   'limit': {'type': 'integer'}}}, _notebook_read))
_register(ToolDef(
    'notebook.write', 'Write a note into the agent\'s personal notebook.',
    'WRITE', _OBJ | {'properties': {'section': _STR, 'title': _STR, 'body': _STR},
                     'required': ['body']}, _notebook_write))
_register(ToolDef(
    'learning.record', 'Record a lesson learned (writes the learning journal).',
    'WRITE', _OBJ | {'properties': {'lesson': _STR, 'outcome': _STR},
                     'required': ['lesson']}, _learning_record))
_register(ToolDef(
    'form.submit', 'Submit answers to an EXTERNAL form. Disabled by default: '
    'requires the EXTERNAL scope, a human approval and an administrator-'
    'authorized test form (otherwise blocked with external_submission_blocked).',
    'EXTERNAL', _OBJ | {'properties': {'url': _STR, 'approval_id': _STR,
                                       'answers': _OBJ},
                        'required': ['url']}, _form_submit, kind='external'))


def list_tools() -> list[ToolDef]:
    return list(TOOLS.values())


def tools_for_scopes(scopes: dict[str, bool]) -> list[ToolDef]:
    """Tools whose scope is granted (the model only sees usable tools)."""
    return [t for t in TOOLS.values() if scopes.get(t.scope, False)]


def openai_tools(scopes: dict[str, bool]) -> list[dict]:
    return [t.openai() for t in tools_for_scopes(scopes)]


def redact_args(name: str, args: dict) -> dict:
    """Audit-safe copy of tool arguments (secrets out, long values trimmed)."""
    safe: dict[str, Any] = {}
    for key, value in (args or {}).items():
        if str(key).lower() in SENSITIVE_KEYS:
            safe[key] = '<redacted>'
        elif isinstance(value, str) and len(value) > MAX_ARG_VALUE:
            safe[key] = value[:MAX_ARG_VALUE] + f'… [{len(value)} chars]'
        else:
            safe[key] = value
    return safe


def invoke(ctx: ToolContext, name: str, args: dict | None) -> dict:
    """Backend permission gate + execution of one tool call.

    Raises :class:`RoomError` with kind ``forbidden`` when the agent's scope
    profile does not grant the tool (agents cannot self-elevate), and
    :class:`ToolError` for recoverable failures.
    """
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError('unknown_tool', f'Unknown tool: {name}')
    try:
        permission_engine.require_scope(ctx.store, ctx.agent_id, tool.scope)
    except RoomError as exc:
        if exc.kind == 'forbidden':
            raise ToolDenied(tool.scope, str(exc)) from exc
        raise ToolError(exc.kind, str(exc)) from exc
    try:
        result = tool.handler(ctx, dict(args or {}))
    except (ToolError, ToolDenied):
        raise
    except RoomError as exc:
        raise ToolError(exc.kind, str(exc)) from exc
    except BrowserError as exc:
        raise ToolError(exc.kind, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise ToolError('invalid_args', f'{name}: {exc}') from exc
    if not isinstance(result, dict):
        result = {'result': result}
    return {'tool': name, 'ok': True, 'result': result}
