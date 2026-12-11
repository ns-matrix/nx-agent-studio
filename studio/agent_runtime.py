"""V7 iterative agent runtime — plan, act, observe, verify, learn.

Replaces the single-request text-generation model with a bounded tool loop:

    queued → planning → running ⇄ (tool_execution → observing)
           → verifying → learning → completed | partially_completed
                                 | blocked | failed | cancelled
                                 | awaiting_approval

Hard rules (V7 §8/§9/§12):

- ``completed`` is written ONLY when every verification check passes.
  Missing permission or capability → ``blocked``; some checks pass →
  ``partially_completed``; execution errors → ``failed``; user stop →
  ``cancelled``.
- Budgets are enforced every iteration: max iterations, token budget,
  duration budget, plus a cancellation flag read from the database.
- Every step (tool, redacted arguments, observation, duration, error) is
  persisted in ``execution_steps`` for the Execution Inspector.
- LLM protocol: native OpenAI-compatible tool calling when the gateway
  supports it (detected at run time, HTTP 400 → fallback), otherwise a
  validated structured-action JSON protocol. The detected protocol is
  recorded on the execution row.
- Permission enforcement happens in the backend tool registry
  (``permission_engine.require_scope``); there is no self-elevation path.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import audit_engine, notebook_engine, permission_engine, tool_registry
from .llm_provider import LLMError, extract_json
from .models import timestamp
from .room_errors import RoomError
from .tool_registry import ToolContext, ToolDenied, ToolError

log = logging.getLogger('NX.runtime.exec')

EXECUTION_STATUSES: tuple[str, ...] = (
    'queued', 'planning', 'running', 'observing', 'tool_execution',
    'learning', 'verifying', 'awaiting_approval', 'blocked',
    'partially_completed', 'failed', 'completed', 'cancelled')

TERMINAL_STATUSES: frozenset[str] = frozenset(
    {'blocked', 'partially_completed', 'failed', 'completed', 'cancelled',
     'awaiting_approval'})

#: tool-error kinds that mean "missing capability / access" → blocked
BLOCKED_KINDS: frozenset[str] = frozenset(
    {'permission_denied', 'blocked_navigation', 'external_submission_blocked',
     'browser_missing', 'launch_failed', 'no_context', 'selenium_unsupported'})

#: tool-error kinds that mean "human authorization required"
APPROVAL_KINDS: frozenset[str] = frozenset(
    {'approval_required', 'approval_expired'})

#: tools whose successful observation counts as "environment observed"
OBSERVE_TOOLS: frozenset[str] = frozenset(
    {'browser.read', 'browser.extract', 'browser.screenshot', 'browser.verify',
     'form.extract', 'context.read', 'context.extract', 'context.reuse'})

STRUCTURED_PROTOCOL = (
    'Structured-action protocol: respond with ONLY a single JSON object and '
    'no prose. To act: {"tool": "<tool_name>", "args": {...}}. To finish: '
    '{"final": {"summary": "<result text>", "status": '
    '"completed|partial|blocked|failed"}}. Only claim completed when the '
    'objective is genuinely verified by your observations; use blocked when '
    'a required tool, permission or access is missing.')

_URL_RE = re.compile(r'https?://[^\s<>"\'\)]+')

DEFAULT_MAX_ITERATIONS = 8
DEFAULT_MAX_TOKENS = 100_000
DEFAULT_TIMEOUT_S = 300


# --------------------------------------------------------------------------- #
# LLM turn abstraction (native tool calling + structured fallback)
# --------------------------------------------------------------------------- #
@dataclass
class Turn:
    content: str = ''
    actions: list[dict] = field(default_factory=list)   # {'type': tool|final, ...}
    raw: dict = field(default_factory=dict)             # original assistant msg
    usage: dict = field(default_factory=dict)
    protocol: str = 'structured'                        # native | structured


def _parse_native_tool_calls(calls: Any) -> list[dict]:
    out: list[dict] = []
    for call in calls or []:
        if not isinstance(call, dict):
            continue
        fn = call.get('function') if isinstance(call.get('function'), dict) else {}
        name = fn.get('name') or call.get('name')
        raw_args = fn.get('arguments', call.get('arguments', '{}'))
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        except ValueError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        if name:
            out.append({'id': call.get('id') or '', 'name': str(name), 'args': args})
    return out


def _structured_action(content: str) -> dict | None:
    """Parse the structured-action fallback protocol out of model text."""
    try:
        data = extract_json(content)
    except LLMError:
        return None
    if not isinstance(data, dict):
        return None
    tool = data.get('tool')
    if isinstance(tool, str) and tool:
        args = data.get('args') or data.get('arguments') or {}
        return {'type': 'tool', 'name': tool,
                'args': args if isinstance(args, dict) else {}}
    final = data.get('final')
    if isinstance(final, dict):
        return {'type': 'final', 'summary': str(final.get('summary') or ''),
                'declared': final.get('status')}
    if isinstance(final, str):
        return {'type': 'final', 'summary': final, 'declared': None}
    for key in ('summary', 'answer', 'result', 'status'):
        if key in data:
            value = data.get(key)
            return {'type': 'final',
                    'summary': value if isinstance(value, str) else json.dumps(value),
                    'declared': data.get('status') if key == 'status' else None}
    return None


class ProviderToolClient:
    """OpenAI-compatible tool calling with a validated structured fallback.

    Capability detection: the first turn is sent with ``tools``; if the
    gateway rejects the parameter (HTTP 400) the client permanently switches
    to the structured-action protocol for this execution and records it.
    """

    def __init__(self, provider, model: str | None = None):
        self.provider = provider
        #: Optional per-agent model binding (passport ``llm_model``). When set,
        #: every request overrides the provider's default model for this
        #: execution only — the shared API key never changes.
        self.model = (model or '').strip() or None
        self.native: bool | None = None     # None = not yet discovered

    @property
    def protocol(self) -> str:
        if self.native is True:
            return 'native'
        if self.native is False:
            return 'structured'
        return 'unknown'

    def turn(self, messages: list[dict], tools: list[dict]) -> Turn:
        # Per-agent model override is passed only when set, so third-party /
        # scripted providers without a ``model`` parameter keep working.
        model_kw = {'model': self.model} if self.model else {}
        data = None
        if tools and self.native is not False:
            try:
                data = self.provider.chat_messages(messages, tools=tools, **model_kw)
                if self.native is None:
                    self.native = True
            except LLMError as exc:
                if exc.kind == 'http' and exc.status == 400:
                    self.native = False
                    log.info('LLM | TOOL_PROTOCOL | tools rejected (HTTP 400) '
                             '-> structured-action fallback')
                else:
                    raise
        if data is None:
            msgs = messages
            if not any(m.get('role') == 'system'
                       and m.get('content') == STRUCTURED_PROTOCOL
                       for m in messages):
                msgs = messages + [{'role': 'system',
                                    'content': STRUCTURED_PROTOCOL}]
            data = self.provider.chat_messages(msgs, **model_kw)
            if self.native is None:
                self.native = False
        message = data.get('message') or {}
        content = message.get('content') or ''
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        usage = data.get('usage') or {}
        actions: list[dict] = []
        calls = _parse_native_tool_calls(message.get('tool_calls'))
        if calls:
            actions = [dict(c, type='tool') for c in calls]
            protocol = 'native'
        else:
            parsed = _structured_action(content)
            if parsed:
                actions = [parsed]
                protocol = 'structured'
            else:
                actions = [{'type': 'final', 'summary': content, 'declared': None}]
                protocol = 'structured' if self.native is False else 'native'
        return Turn(content=content, actions=actions, raw=message, usage=usage,
                    protocol=protocol)


# --------------------------------------------------------------------------- #
# Verification (the completion gate)
# --------------------------------------------------------------------------- #
def _evidence_result(entry: dict) -> dict:
    result = entry.get('result')
    return result if isinstance(result, dict) else {}


def check_passed(check: dict, evidence: list[dict], final: dict | None) -> bool:
    """Evaluate one verification check against observed evidence only."""
    kind = str(check.get('type') or '')
    if kind == 'url_opened':
        want = str(check.get('url') or '')
        for entry in evidence:
            if not entry.get('ok') or entry.get('tool') not in (
                    'browser.open', 'form.extract', 'context.extract',
                    'context.reuse'):
                continue
            got = str(_evidence_result(entry).get('url') or '')
            got = got.split('… [')[0]     # undo audit truncation
            if not want:
                return True
            if got and (got == want or got.startswith(want)
                        or want.startswith(got)):
                return True
        return False
    if kind == 'observed':
        return any(entry.get('ok') and entry.get('tool') in OBSERVE_TOOLS
                   for entry in evidence)
    if kind == 'content_contains':
        needle = str(check.get('text') or '').lower()
        if not needle:
            return False
        for entry in evidence:
            if not entry.get('ok'):
                continue
            if needle in json.dumps(_evidence_result(entry)).lower():
                return True
        return False
    if kind == 'tool_used':
        return any(entry.get('ok') and entry.get('tool') == check.get('tool')
                   for entry in evidence)
    if kind == 'form_extracted':
        minimum = int(check.get('min_questions') or 1)
        for entry in evidence:
            if entry.get('ok') and entry.get('tool') == 'form.extract':
                questions = _evidence_result(entry).get('questions') or []
                if len(questions) >= minimum:
                    return True
        return False
    if kind == 'answer_produced':
        return bool(str((final or {}).get('summary') or '').strip())
    return False    # unknown check types never pass (never fake success)


def default_checks(row: dict) -> list[dict]:
    if row.get('source_url'):
        return [{'type': 'url_opened'}, {'type': 'observed'}]
    return [{'type': 'answer_produced'}]


# --------------------------------------------------------------------------- #
# Runtime
# --------------------------------------------------------------------------- #
_CONTEXT_LOCKS: dict[str, threading.Lock] = {}
_CONTEXT_GUARD = threading.Lock()


def _url_lock(url: str) -> threading.Lock:
    with _CONTEXT_GUARD:
        return _CONTEXT_LOCKS.setdefault(url, threading.Lock())


class AgentRuntime:
    """Creates, runs, observes and cancels tool-enabled executions."""

    def __init__(self, store, provider, browsers, settings=None,
                 client_factory=None):
        self.store = store
        self.provider = provider
        self.browsers = browsers
        self.settings = settings
        self.client_factory = client_factory or (
            lambda: ProviderToolClient(provider))
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    # -- persistence helpers ---------------------------------------------- #
    def _set(self, execution_id: str, status: str | None = None, **fields) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if status is not None:
            sets.append('status=?')
            params.append(status)
        for key, value in fields.items():
            sets.append(f'{key}=?')
            params.append(value)
        sets.append('updated_at=?')
        params.append(timestamp())
        params.append(execution_id)
        with self.store.connection() as db:
            db.execute(f'UPDATE agent_executions SET {", ".join(sets)} '
                       f'WHERE id=?', params)

    def _add_step(self, execution_id: str, seq: int, *, phase: str,
                  tool: str = '', args: dict | None = None,
                  observation: dict | None = None, status: str = 'ok',
                  duration_ms: int = 0, error: str = '') -> int:
        with self.store.connection() as db:
            db.execute(
                """INSERT INTO execution_steps
                   (execution_id,seq,phase,tool,tool_args_json,
                    observation_json,status,duration_ms,error,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (execution_id, seq, phase, tool,
                 json.dumps(tool_registry.redact_args(tool, args or {}),
                            ensure_ascii=False),
                 json.dumps(observation or {}, ensure_ascii=False)[:8000],
                 status, int(duration_ms), (error or '')[:1000], timestamp()))
        return seq + 1

    def _cancel_requested(self, execution_id: str) -> bool:
        with self.store.connection() as db:
            row = db.execute(
                'SELECT cancel_requested FROM agent_executions WHERE id=?',
                (execution_id,)).fetchone()
        return bool(row and row[0])

    def get(self, execution_id: str, with_steps: bool = True) -> dict:
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM agent_executions WHERE id=?',
                             (execution_id,)).fetchone()
            if not row:
                raise RoomError('not_found', 'Execution not found')
            item = dict(row)
            steps = []
            if with_steps:
                steps = [dict(r) for r in db.execute(
                    'SELECT * FROM execution_steps WHERE execution_id=? '
                    'ORDER BY seq,id', (execution_id,))]
        for key in ('evidence_json', 'verification_json'):
            try:
                item[key.replace('_json', '')] = json.loads(item.pop(key) or '{}')
            except ValueError:
                item[key.replace('_json', '')] = {}
        for key in ('cancel_requested', 'verified', 'share_context'):
            item[key] = bool(item.get(key))
        for step in steps:
            for key in ('tool_args_json', 'observation_json'):
                try:
                    step[key.replace('_json', '')] = json.loads(step.pop(key) or '{}')
                except ValueError:
                    step[key.replace('_json', '')] = {}
        item['steps'] = steps
        return item

    def list(self, agent_id: str | None = None, status: str | None = None,
             limit: int = 50) -> list[dict]:
        sql = 'SELECT * FROM agent_executions'
        clauses: list[str] = []
        params: list[Any] = []
        if agent_id:
            clauses.append('agent_id=?')
            params.append(agent_id)
        if status:
            clauses.append('status=?')
            params.append(status)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY created_at DESC,id DESC LIMIT ?'
        params.append(max(1, min(int(limit), 200)))
        with self.store.connection() as db:
            rows = [dict(r) for r in db.execute(sql, params)]
        for item in rows:
            item.pop('evidence_json', None)
            item.pop('verification_json', None)
            item['verified'] = bool(item.get('verified'))
            item['share_context'] = bool(item.get('share_context'))
        return rows

    def active_for(self, agent_id: str) -> dict | None:
        with self.store.connection() as db:
            row = db.execute(
                'SELECT id,status FROM agent_executions WHERE agent_id=? '
                'AND status NOT IN (%s) ORDER BY created_at DESC LIMIT 1' %
                ','.join('?' * len(TERMINAL_STATUSES)),
                [agent_id, *sorted(TERMINAL_STATUSES)]).fetchone()
        return dict(row) if row else None

    # -- lifecycle --------------------------------------------------------- #
    def create(self, agent_id: str, objective: str, *, title: str = '',
               url: str = '', share_context: bool = True,
               max_iterations: int = DEFAULT_MAX_ITERATIONS,
               max_tokens: int = DEFAULT_MAX_TOKENS,
               timeout_s: int | None = None,
               verification: dict | list | None = None,
               source: str = 'api') -> dict:
        agent = self.store.get_agent(agent_id)
        if not agent:
            raise RoomError('not_found', 'Agent not found')
        objective = (objective or '').strip()
        if not objective:
            raise RoomError('invalid', 'An objective is required')
        active = self.active_for(agent_id)
        if active:
            raise RoomError(
                'conflict',
                f"Agent already has an active execution ({active['id'][:8]}, "
                f"{active['status']}); wait for it or cancel it first.")
        source_url = (url or '').strip()
        if not source_url:
            found = _URL_RE.search(objective)
            if found:
                source_url = found.group(0).rstrip('.,);')
        if isinstance(verification, list):
            verification = {'checks': verification}
        now = timestamp()
        import uuid
        execution_id = 'exec_' + uuid.uuid4().hex[:12]
        timeout_s = int(timeout_s or min(
            getattr(self.settings, 'execution_timeout_s', DEFAULT_TIMEOUT_S),
            3600))
        with self.store.connection() as db:
            db.execute(
                """INSERT INTO agent_executions
                   (id,agent_id,title,objective,status,source_url,
                    share_context,max_iterations,max_tokens,timeout_s,
                    verification_json,created_at,updated_at)
                   VALUES (?,?,?,?,'queued',?,?,?,?,?,?,?,?)""",
                (execution_id, agent_id, (title or objective)[:200], objective,
                 source_url, int(bool(share_context)),
                 max(1, min(int(max_iterations), 50)),
                 max(1000, int(max_tokens)), max(10, timeout_s),
                 json.dumps(verification or {}, ensure_ascii=False), now, now))
        audit_engine.record(self.store, agent_id, 'execution.queued',
                            target=execution_id, actor='runtime',
                            detail=(title or objective)[:200])
        log.info('EXECUTION | queued | agent=%s | id=%s', agent_id[:8],
                 execution_id)
        return self.get(execution_id, with_steps=False)

    def create_many(self, agent_ids: list[str], objective: str, **kwargs) -> list[dict]:
        """Create one execution per agent (shared context extracted once)."""
        if not agent_ids:
            raise RoomError('invalid', 'At least one agent is required')
        return [self.create(agent_id, objective, **kwargs)
                for agent_id in dict.fromkeys(agent_ids)]

    def start(self, execution_id: str) -> dict:
        item = self.get(execution_id, with_steps=False)
        if item['status'] in TERMINAL_STATUSES:
            raise RoomError('conflict', f"Execution is already {item['status']}")
        with self._lock:
            thread = self._threads.get(execution_id)
            if thread and thread.is_alive():
                return item
            thread = threading.Thread(target=self.run, name=f'exec-{execution_id[-6:]}',
                                      args=(execution_id,), daemon=True)
            self._threads[execution_id] = thread
            thread.start()
        return item

    def cancel(self, execution_id: str) -> dict:
        item = self.get(execution_id, with_steps=False)
        if item['status'] in TERMINAL_STATUSES:
            raise RoomError('conflict', f"Execution is already {item['status']}")
        self._set(execution_id, None, cancel_requested=1)
        if item['status'] == 'queued':
            # never started: finalize immediately
            self._finalize(execution_id, 'cancelled',
                           result='Cancelled before start.')
        log.info('EXECUTION | cancel requested | id=%s', execution_id)
        return self.get(execution_id, with_steps=False)

    # -- the loop ---------------------------------------------------------- #
    def run(self, execution_id: str) -> dict:
        try:
            row = self.get(execution_id, with_steps=False)
        except RoomError:
            return {}
        if row['status'] in TERMINAL_STATUSES:
            return row
        started = time.monotonic()
        started_at = timestamp()
        self._set(execution_id, 'planning', started_at=started_at)
        audit_engine.record(self.store, row['agent_id'], 'execution.start',
                            target=execution_id, actor='runtime',
                            detail=row['objective'][:200])
        try:
            return self._loop(row, started)
        except Exception as exc:  # noqa: BLE001 - classify honestly, never hang
            log.exception('EXECUTION | crashed | id=%s', execution_id)
            self._finalize(execution_id, 'failed',
                           result=f'Execution failed: {type(exc).__name__}: {exc}'[:1000],
                           error=str(exc)[:1000], error_kind=type(exc).__name__)
            return self.get(execution_id)
        finally:
            try:
                self.browsers.close(row['agent_id'])
            except Exception:  # noqa: BLE001 - cleanup must never raise
                pass
            with self._lock:
                self._threads.pop(execution_id, None)

    def _loop(self, row: dict, started: float) -> dict:
        execution_id = row['id']
        agent_id = row['agent_id']
        agent = self.store.get_agent(agent_id) or {'name': 'agent', 'role': ''}
        scopes = permission_engine.get_scopes(self.store, agent_id)
        tools = tool_registry.tools_for_scopes(scopes)
        client = self.client_factory()
        # Per-agent model binding: the passport's llm_model overrides the
        # provider default for this execution only (the shared API key never
        # changes and is never exposed).
        agent_model = str(agent.get('llm_model') or '').strip()
        if agent_model and isinstance(client, ProviderToolClient) and not client.model:
            client.model = agent_model
            log.info('LLM | agent model binding | agent=%s | model=%s',
                     agent_id, agent_model)
        ctx = ToolContext(store=self.store, agent_id=agent_id,
                          browsers=self.browsers, execution_id=execution_id,
                          allowed_url=row.get('source_url') or '')
        evidence: list[dict] = []
        denials: dict[str, int] = {}
        seq = 0
        tokens = 0
        iteration = 0
        final_action: dict | None = None
        forced: str | None = None
        blocked_steps = 0

        def step(phase: str, *, tool: str = '', args: dict | None = None,
                 observation: dict | None = None, status: str = 'ok',
                 duration_ms: int = 0, error: str = '') -> None:
            nonlocal seq
            seq = self._add_step(execution_id, seq, phase=phase, tool=tool,
                                 args=args, observation=observation,
                                 status=status, duration_ms=duration_ms,
                                 error=error)

        # -- shared context: extract once, distribute to this agent -------- #
        context_payload = None
        if row.get('source_url') and row.get('share_context'):
            self._set(execution_id, 'observing')
            t0 = time.monotonic()
            try:
                with _url_lock(row['source_url']):
                    from . import form_intelligence
                    shared = form_intelligence.extract_once(
                        self.store, row['source_url'], kind='form',
                        ctx=ctx, agent_id=agent_id)
                context_payload = shared.get('payload') or {}
                self._set(execution_id, None, shared_context_id=shared['id'])
                evidence.append({
                    'tool': 'context.reuse' if shared.get('reused')
                    else 'context.extract',
                    'ok': True, 'result': _bounded(context_payload)})
                step('context',
                     tool='context.reuse' if shared.get('reused')
                     else 'context.extract',
                     observation={'context_id': shared['id'],
                                  'reused': bool(shared.get('reused')),
                                  'title': shared.get('title', ''),
                                  'distributions': shared.get('extraction_count', 1)},
                     duration_ms=int((time.monotonic() - t0) * 1000))
            except Exception as exc:  # noqa: BLE001 - context is best-effort
                step('context', tool='context.extract', status='error',
                     error=str(exc)[:500],
                     observation={'error': str(exc)[:500],
                                  'kind': type(exc).__name__},
                     duration_ms=int((time.monotonic() - t0) * 1000))
                log.warning('EXECUTION | context extraction failed | %s',
                            type(exc).__name__)

        # -- build messages ------------------------------------------------- #
        messages = [
            {'role': 'system', 'content': self._system_prompt(
                agent, row, tools, context_payload)},
            {'role': 'user', 'content': self._user_prompt(row)},
        ]
        if client.native is False:
            messages.append({'role': 'system', 'content': STRUCTURED_PROTOCOL})

        # -- bounded loop ---------------------------------------------------- #
        while True:
            if self._cancel_requested(execution_id):
                forced = 'cancelled'
                break
            if iteration >= int(row.get('max_iterations') or DEFAULT_MAX_ITERATIONS):
                step('budget', status='limit',
                     observation={'reason': 'max_iterations',
                                  'limit': row.get('max_iterations')})
                break
            if tokens >= int(row.get('max_tokens') or DEFAULT_MAX_TOKENS):
                step('budget', status='limit',
                     observation={'reason': 'token_budget',
                                  'limit': row.get('max_tokens')})
                break
            if time.monotonic() - started > float(row.get('timeout_s') or DEFAULT_TIMEOUT_S):
                step('budget', status='limit',
                     observation={'reason': 'duration_budget',
                                  'limit_s': row.get('timeout_s')})
                break
            iteration += 1
            self._set(execution_id, 'running', iterations=iteration)
            turn = client.turn(messages, tool_registry.openai_tools(scopes))
            tokens += int((turn.usage or {}).get('total_tokens') or 0)
            executed: list[dict] = []
            stop_turn = False
            for action in turn.actions:
                if action.get('type') == 'final':
                    final_action = action
                    stop_turn = True
                    break
                name = str(action.get('name') or '')
                args = action.get('args') if isinstance(action.get('args'), dict) else {}
                self._set(execution_id, 'tool_execution')
                t0 = time.monotonic()
                status = 'ok'
                error = ''
                try:
                    outcome = tool_registry.invoke(ctx, name, args)
                    observation = outcome
                except ToolDenied as exc:
                    status = 'blocked'
                    error = str(exc)
                    observation = {'ok': False, 'tool': name,
                                   'error': str(exc), 'kind': exc.kind,
                                   'scope': exc.scope}
                    denials[name] = denials.get(name, 0) + 1
                    blocked_steps += 1
                except ToolError as exc:
                    error = str(exc)
                    if exc.kind in BLOCKED_KINDS:
                        status = 'blocked'
                        blocked_steps += 1
                        denials[name] = denials.get(name, 0) + 1
                    elif exc.kind in APPROVAL_KINDS:
                        status = 'approval'
                        forced = 'awaiting_approval'
                    else:
                        status = 'error'
                    observation = {'ok': False, 'tool': name,
                                   'error': str(exc)[:500], 'kind': exc.kind}
                duration_ms = int((time.monotonic() - t0) * 1000)
                step('tool', tool=name, args=args, observation=observation,
                     status=status, duration_ms=duration_ms, error=error)
                entry = {'tool': name, 'ok': status == 'ok',
                         'result': _bounded(observation.get('result')
                                            if isinstance(observation, dict) else {})}
                evidence.append(entry)
                executed.append({'action': action, 'observation': observation,
                                 'status': status})
                if forced:
                    break
                if denials.get(name, 0) >= 2:
                    # the backend refuses this tool; stop instead of looping
                    forced = 'blocked'
                    step('policy', tool=name, status='blocked',
                         observation={'reason': 'tool repeatedly denied',
                                      'tool': name})
                    break
            self._set(execution_id, 'observing')
            if stop_turn and final_action is not None:
                break
            if forced:
                break
            if not executed:
                # nothing actionable came back: treat content as the final answer
                final_action = {'type': 'final', 'summary': turn.content,
                                'declared': None}
                break
            _append_observations(messages, turn, executed)
            if client.native is False and not any(
                    m.get('role') == 'system'
                    and m.get('content') == STRUCTURED_PROTOCOL
                    for m in messages):
                messages.append({'role': 'system', 'content': STRUCTURED_PROTOCOL})

        # -- verification ---------------------------------------------------- #
        if forced == 'cancelled':
            return self._finalize(execution_id, 'cancelled',
                                  result='Cancelled by operator.',
                                  tokens=tokens, iteration=iteration,
                                  protocol=client.protocol, started=started,
                                  evidence=evidence)

        spec = row.get('verification') or {}
        checks = list(spec.get('checks') or []) if isinstance(spec, dict) else []
        if not checks:
            checks = default_checks(row)
        self._set(execution_id, 'verifying')
        seq = self._add_step(execution_id, seq, phase='verify',
                             observation={'checks': [
                                 {'type': c.get('type'),
                                  'passed': check_passed(c, evidence, final_action)}
                                 for c in checks]})
        passed = [c for c in checks if check_passed(c, evidence, final_action)]
        verified = bool(checks) and len(passed) == len(checks)

        if forced == 'awaiting_approval':
            status = 'awaiting_approval'
        elif verified:
            status = 'completed'
        elif passed:
            status = 'partially_completed'
        elif forced == 'blocked' or blocked_steps:
            status = 'blocked'
        else:
            status = 'failed'
        if forced == 'blocked' and passed:
            status = 'partially_completed'

        result_text = _result_text(status, final_action, checks, passed,
                                   denials, row)
        verification = {'checks': [{'type': c.get('type'),
                                    'passed': check_passed(c, evidence,
                                                           final_action)}
                                   for c in checks],
                        'passed': len(passed), 'total': len(checks)}

        # -- learning -------------------------------------------------------- #
        if status in ('completed', 'partially_completed', 'blocked', 'failed') \
                and scopes.get('WRITE'):
            self._set(execution_id, 'learning')
            try:
                notebook_engine.add_entry(
                    self.store, agent_id, 'reflections',
                    f'Execution {execution_id[-6:]}: {status}'[:200],
                    _learning_body(row, status, evidence, denials, result_text))
                seq = self._add_step(execution_id, seq, phase='learning',
                                     tool='learning.record',
                                     observation={'section': 'reflections',
                                                  'status': status})
            except Exception as exc:  # noqa: BLE001 - learning must not fail the run
                seq = self._add_step(execution_id, seq, phase='learning',
                                     status='error', error=str(exc)[:300])

        return self._finalize(execution_id, status, result=result_text,
                              tokens=tokens, iteration=iteration,
                              protocol=client.protocol, started=started,
                              evidence=evidence, verified=verified,
                              verification=verification)

    # -- helpers ----------------------------------------------------------- #
    def _system_prompt(self, agent: dict, row: dict, tools: list,
                       context: dict | None) -> str:
        tool_names = ', '.join(t.name for t in tools) or \
            'none (all required scopes are denied — report blocked)'
        context_block = 'none'
        if context:
            context_block = json.dumps(_bounded(context, 6000),
                                       ensure_ascii=False)[:6000]
        return (
            f"You are {agent.get('name', 'NX agent')} — a SYNTHETIC "
            f"{agent.get('role', 'QA')} persona inside NX Agent Studio. You are "
            "a simulated agent, never a real person or real survey respondent.\n"
            f"Passport knowledge: {(agent.get('knowledge') or '')[:2000] or 'none'}\n"
            f"Objective: {row['objective']}\n"
            f"Shared task context (extracted once for the whole team): {context_block}\n"
            f"Tools you may use (backend-enforced): {tool_names}\n"
            "Loop: choose the next action, call one tool, read the observation, "
            "then decide the next action or finish. When the objective mentions "
            "a URL, open it first and observe the page before answering.\n"
            "Honesty rules: NEVER claim a website was opened, content was read "
            "or a form was extracted unless a tool observation proves it. If a "
            "tool is denied or missing, finish with status blocked. Only claim "
            "completed when your observations verify the objective."
        )

    def _user_prompt(self, row: dict) -> str:
        url = f"\nAuthorized source URL: {row['source_url']}" \
            if row.get('source_url') else ''
        return (f"Objective: {row['objective']}{url}\n\n"
                "Start now. Work only through the tools you are given.")

    def _finalize(self, execution_id: str, status: str, *, result: str = '',
                  tokens: int = 0, iteration: int = 0, protocol: str = '',
                  started: float = 0.0, evidence: list[dict] | None = None,
                  verified: bool = False, verification: dict | None = None,
                  error: str = '', error_kind: str = '') -> dict:
        duration = int((time.monotonic() - started) * 1000) if started else 0
        row = None
        try:
            row = self.get(execution_id, with_steps=False)
        except RoomError:
            return {}
        agent_id = row['agent_id']
        with self.store.connection() as db:
            db.execute(
                """UPDATE agent_executions SET status=?, result=?, tokens=?,
                   iterations=?, protocol=?, duration_ms=?, verified=?,
                   evidence_json=?, verification_json=?, error=?, error_kind=?,
                   completed_at=?, updated_at=? WHERE id=?""",
                (status, (result or '')[:8000], int(tokens), int(iteration),
                 protocol or row.get('protocol', ''), duration,
                 int(bool(verified)), json.dumps(_bounded(evidence or [], 1500),
                                                 ensure_ascii=False),
                 json.dumps(verification or row.get('verification') or {},
                            ensure_ascii=False), (error or '')[:1000],
                 (error_kind or '')[:100], timestamp(), timestamp(),
                 execution_id))
        audit_engine.record(self.store, agent_id, 'execution.finish',
                            target=execution_id, actor='runtime',
                            status=status, detail=(result or '')[:300])
        log.info('EXECUTION | %s | id=%s | iterations=%d | tokens=%d | %dms',
                 status.upper(), execution_id, iteration, tokens, duration)
        return self.get(execution_id)


def _bounded(value, limit: int = 2000):
    """Recursively truncate long strings so evidence stays small."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f'… [{len(value)} chars]'
    if isinstance(value, dict):
        return {k: _bounded(v, limit) for k, v in list(value.items())[:40]}
    if isinstance(value, list):
        return [_bounded(v, limit) for v in value[:40]]
    return value


def _append_observations(messages: list[dict], turn: Turn,
                         executed: list[dict]) -> None:
    """Feed tool observations back to the model (native or structured)."""
    native = turn.protocol == 'native' and turn.raw.get('tool_calls')
    if native:
        messages.append({'role': 'assistant', 'content': turn.content or '',
                         'tool_calls': turn.raw['tool_calls']})
        for item in executed:
            call_id = item['action'].get('id') or ''
            messages.append({'role': 'tool', 'tool_call_id': call_id,
                             'content': json.dumps(_bounded(item['observation']),
                                                   ensure_ascii=False)[:4000]})
        return
    messages.append({'role': 'assistant', 'content': turn.content})
    observations = [{'tool': item['action'].get('name'),
                     'status': item['status'],
                     'observation': _bounded(item['observation'], 3000)}
                    for item in executed]
    messages.append({'role': 'user',
                     'content': 'Tool observations:\n'
                     + json.dumps(observations, ensure_ascii=False)[:8000]})


def _result_text(status: str, final_action: dict | None, checks: list[dict],
                 passed: list[dict], denials: dict[str, int],
                 row: dict) -> str:
    summary = str((final_action or {}).get('summary') or '').strip()
    parts = [f'Status: {status}.']
    if summary:
        parts.append(f'Agent result: {summary[:2000]}')
    parts.append(f'Verification: {len(passed)}/{len(checks)} checks passed '
                 f'({", ".join(str(c.get("type")) for c in checks) or "none"}).')
    if denials:
        parts.append('Denied tools: '
                     + ', '.join(f'{k}×{v}' for k, v in denials.items()) + '.')
    if status != 'completed':
        parts.append('Objective NOT marked completed.')
    return ' '.join(parts)


def _learning_body(row: dict, status: str, evidence: list[dict],
                   denials: dict[str, int], result_text: str) -> str:
    tools_used = [e['tool'] for e in evidence if e.get('ok')]
    lines = [
        f'Objective: {row["objective"][:600]}',
        f'Outcome: {status}',
        f'Tools used: {", ".join(tools_used) or "none"} '
        f'({len(evidence)} observations).',
        f'Summary: {result_text[:800]}',
    ]
    if denials:
        lines.append('Permission/capability denials: '
                     + ', '.join(denials) + ' — needs an administrator grant '
                     'or a different approach.')
    if status in ('blocked', 'failed'):
        lines.append('Improvement: inspect the denied/failed step and adjust '
                     'the next attempt instead of repeating it.')
    return '\n'.join(lines)[:4000]
