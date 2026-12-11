"""Agent Room skill runtime — executes registered skills as callable tools.

Every invocation passes three gates before anything runs:
  1. the skill must be active in the agent's registry,
  2. the permission engine must grant every required scope (live re-check —
     a learned skill can never bypass the agent's current profile),
  3. execution runs under the skill's declared timeout.

Local handlers (memory/notebook/search/plan/...) execute in-process. Browser
handlers require an open, isolated session for the agent; without one they
return a structured ``session_required`` error instead of silently doing
nothing. Results are structured dicts; failures are classified, never raised
as raw stack traces to the API layer.
"""
from __future__ import annotations

import concurrent.futures
import logging
import time

from . import collaboration, memory_engine, notebook_engine, skill_engine
from .room_errors import RoomError

log = logging.getLogger('NX.skill_runtime')


# --------------------------------------------------------------------------- #
# Local handlers — signature: (ctx, payload) -> dict
# --------------------------------------------------------------------------- #
def _h_observe(ctx, payload):
    store, agent_id = ctx['store'], ctx['agent_id']
    from .room_engine import room_overview
    room = room_overview(store, agent_id)
    return {'summary': f"Room {room['identity']['name']} "
                       f"({room['identity']['status']}, {room['level']})",
            'state': room}


def _h_read(ctx, payload):
    section = payload.get('section')
    entries = notebook_engine.list_entries(ctx['store'], ctx['agent_id'],
                                           section=section, limit=20)
    return {'content': '\n\n'.join(
        f"[{e['section']}] {e['title']}\n{e['body']}" for e in entries)}


def _h_write(ctx, payload):
    entry = notebook_engine.add_entry(
        ctx['store'], ctx['agent_id'],
        payload.get('section') or 'notes',
        title=str(payload.get('title') or 'Skill write')[:200],
        body=str(payload.get('content') or ''))
    return {'status': 'written', 'path': f"notebook/{entry['section']}/{entry['id'][:8]}"}


def _h_search(ctx, payload):
    query = str(payload.get('query') or '')
    hits = memory_engine.list_memories(ctx['store'], ctx['agent_id'],
                                       query=query, include_flagged=False,
                                       limit=20)
    return {'results': [{'kind': h['kind'], 'content': h['content'][:300],
                         'confidence': h['confidence']} for h in hits]}


def _h_remember(ctx, payload):
    mem = memory_engine.add_memory(
        ctx['store'], ctx['agent_id'],
        payload.get('kind') or 'long_term',
        str(payload.get('content') or ''),
        source=str(payload.get('source') or 'skill:remember'),
        confidence=float(payload.get('confidence') or 1.0))
    return {'memory_id': mem['id']}


def _h_learn(ctx, payload):
    entry = notebook_engine.add_entry(
        ctx['store'], ctx['agent_id'],
        payload.get('section') or 'learning_journal',
        title=str(payload.get('title') or 'Learning')[:200],
        body=str(payload.get('body') or ''))
    return {'entry_id': entry['id']}


def _h_plan(ctx, payload):
    objective = str(payload.get('objective') or ctx.get('objective') or '')
    steps = [
        {'step': 1, 'action': 'observe', 'reason': 'establish current state'},
        {'step': 2, 'action': 'retrieve_memory', 'reason': 'reuse prior knowledge'},
        {'step': 3, 'action': 'execute', 'reason': objective[:200] or 'perform task'},
        {'step': 4, 'action': 'verify', 'reason': 'compare outcome to expectation'},
        {'step': 5, 'action': 'record_learning', 'reason': 'persist the lesson'},
    ]
    return {'steps': steps}


def _h_verify(ctx, payload):
    expected = str(payload.get('expectation') or '')
    observed = str(payload.get('observed') or '')
    passed = bool(expected) and expected.strip() == observed.strip()
    return {'passed': passed,
            'detail': 'match' if passed else
                      ('no expectation supplied' if not expected else 'mismatch')}


def _h_troubleshoot(ctx, payload):
    error = str(payload.get('error') or '')[:500]
    return {'diagnosis': error or 'no error supplied',
            'suggestion': 'Check permissions, session state and target '
                          'availability; inspect the audit log for the last '
                          'failed action.'}


def _h_communicate(ctx, payload):
    msg = collaboration.send_message(
        ctx['store'], ctx['agent_id'],
        str(payload.get('to_agent_id') or ''),
        str(payload.get('subject') or 'Message')[:200],
        str(payload.get('body') or ''),
        kind=str(payload.get('kind') or 'message'))
    return {'message_id': msg['id'], 'status': msg['status']}


def _h_report(ctx, payload):
    data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
    report = {'title': str(payload.get('title') or 'Execution report')[:200],
              'agent_id': ctx['agent_id'], 'data': data,
              'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                            time.gmtime())}
    return {'report': report}


# Browser handlers need an open isolated session for this agent.
def _require_session(ctx):
    browsers = ctx.get('browsers')
    session = browsers.get(ctx['agent_id']) if browsers else None
    if session is None:
        raise RoomError('session_required',
                        'This skill needs an open browser session for the '
                        'agent. Start one via the browser QA/arena flow first.')
    return session


def _h_click(ctx, payload):
    session = _require_session(ctx)
    session.click(str(payload.get('target') or ''))
    return {'status': 'completed', 'detail': f"clicked {payload.get('target')}"}


def _h_type(ctx, payload):
    session = _require_session(ctx)
    session.type_text(str(payload.get('target') or ''),
                      str(payload.get('value') or ''))
    return {'status': 'completed', 'detail': 'text entered'}


def _h_navigate(ctx, payload):
    session = _require_session(ctx)
    url = str(payload.get('url') or '')
    final = session.open_url(url)  # policy.check runs inside (guarded)
    scroll = payload.get('scroll')
    if scroll:
        session.scroll(int(scroll))
    return {'url': final[:300], 'status': 'completed'}


def _h_screenshot(ctx, payload):
    session = _require_session(ctx)
    path = session.screenshot(str(payload.get('label') or 'skill'))
    return {'path': path, 'status': 'completed' if path else 'failed'}


def _h_fill_forms(ctx, payload):
    session = _require_session(ctx)
    answers = payload.get('answers') if isinstance(payload.get('answers'), dict) else {}
    # Fixture-mode fill: forms built by build_fixture_html expose data-qa ids.
    from .browser_engine import qa
    filled = 0
    for fid, value in answers.items():
        try:
            selector = qa(str(fid))
            if session.exists(selector):
                session.type_text(selector, str(value))
                filled += 1
        except Exception:  # noqa: BLE001 - count and continue, no retry
            continue
    return {'filled': filled, 'verified': filled == len(answers),
            'detail': 'fixture fill (no external submission)'}


HANDLERS = {
    'observe': _h_observe, 'read': _h_read, 'write': _h_write,
    'search': _h_search, 'remember': _h_remember, 'learn': _h_learn,
    'plan': _h_plan, 'verify': _h_verify, 'troubleshoot': _h_troubleshoot,
    'communicate': _h_communicate, 'report': _h_report,
    'click': _h_click, 'type': _h_type, 'navigate': _h_navigate,
    'screenshot': _h_screenshot, 'fill_forms': _h_fill_forms,
}


def invoke(store, agent_id: str, skill_key: str, payload: dict | None = None,
           *, browsers=None, objective: str = '') -> dict:
    """Invoke a registered skill: gates -> timeout-bounded execution -> audit."""
    from .audit_engine import record as audit
    payload = payload or {}
    if not isinstance(payload, dict):
        raise RoomError('invalid', 'payload must be an object')
    skills = skill_engine.list_skills(store, agent_id, status='active')
    match = next((s for s in skills if s['skill_key'] == skill_key), None)
    if match is None:
        # Distinguish "never registered" from "not active".
        all_skills = skill_engine.list_skills(store, agent_id)
        known = next((s for s in all_skills if s['skill_key'] == skill_key), None)
        if known is None:
            raise RoomError('not_found',
                            f'Skill not registered for this agent: {skill_key}')
        raise RoomError('forbidden',
                        f"Skill '{skill_key}' is {known['status']}; only active "
                        'skills can be invoked')
    skill_engine.check_invocation(store, agent_id, match)  # live scope re-check
    handler = HANDLERS.get(skill_key)
    if handler is None:
        audit(store, agent_id, 'skill.invoke', target=skill_key,
              status='unavailable', detail='no handler')
        raise RoomError('skill_execution_unavailable',
                        f'Skill {skill_key} has no local handler')

    ctx = {'store': store, 'agent_id': agent_id, 'browsers': browsers,
           'objective': objective}
    started = time.monotonic()
    timeout = max(1, min(int(match.get('timeout_s') or 60), 600))
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(handler, ctx, payload)
            result = future.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        audit(store, agent_id, 'skill.invoke', target=skill_key,
              status='timeout', detail=f'timeout={timeout}s')
        raise RoomError('skill_timeout',
                        f'Skill {skill_key} exceeded its {timeout}s timeout')
    except RoomError:
        raise
    except Exception as exc:  # noqa: BLE001 - classified structured failure
        audit(store, agent_id, 'skill.invoke', target=skill_key,
              status='failed', detail=f'{type(exc).__name__}: {exc}'[:300])
        raise RoomError('invalid',
                        f'Skill {skill_key} failed: {type(exc).__name__}: '
                        f'{str(exc)[:200]}') from exc
    duration_ms = int((time.monotonic() - started) * 1000)
    audit(store, agent_id, 'skill.invoke', target=skill_key, status='ok',
          detail=f'{duration_ms}ms')
    log.info('SKILL INVOKE | agent=%s | skill=%s | %dms',
             agent_id[:8], skill_key, duration_ms)
    return {'skill': skill_key, 'status': 'completed',
            'duration_ms': duration_ms, 'result': result}
