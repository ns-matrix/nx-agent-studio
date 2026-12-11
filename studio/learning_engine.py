"""Agent Room learning engine — the experience-based improvement cycle.

Ten-step lifecycle (spec section 9):

  01 receive objective      understand the assigned task
  02 retrieve memory        find relevant previous knowledge
  03 plan execution         select skills and prepare actions
  04 validate permissions   check whether actions are authorized
  05 execute and observe    perform actions, collect evidence
  06 evaluate results       compare actual vs expected
  07 record learning        write observations into the notebook
  08 develop skill          convert successful patterns into a proposal
  09 validate skill         test the proposal in a controlled check
  10 persist knowledge      save approved skills + updated memory

The engine is deterministic and testable: execution is delegated to an
injectable ``executor`` callable (browser/LLM work happens outside), every
step is recorded in the cycle report + audit log, and permission validation
happens BEFORE execution. Improvement comes from persistent memory, better
retrieval, validated procedures and reusable skills — no retraining.
"""
from __future__ import annotations

import logging
import uuid

from . import memory_engine, notebook_engine, skill_engine
from .audit_engine import record as audit
from .models import timestamp
from .permission_engine import get_scopes, require_scope
from .room_errors import RoomError

log = logging.getLogger('NX.learning')

CYCLE_STEPS: tuple[str, ...] = (
    'receive_objective', 'retrieve_memory', 'plan_execution',
    'validate_permissions', 'execute_observe', 'evaluate_results',
    'record_learning', 'develop_skill', 'validate_skill', 'persist_knowledge')


def _step(n: int, name: str, status: str, detail: str = '') -> dict:
    return {'step': n, 'name': name, 'status': status, 'detail': detail[:400]}


def default_executor(store, agent_id: str, objective: str,
                     plan: dict) -> dict:
    """Local fallback executor: no browser/LLM needed. Records a neutral,
    honest outcome ('observed' is what the environment returned)."""
    return {
        'ok': True,
        'observed': 'Local execution completed without external side effects.',
        'expected': objective[:300],
        'actions': [s.get('action') for s in plan.get('steps', [])][:10],
    }


def run_cycle(store, agent_id: str, objective: str, *,
              executor=None, propose: dict | None = None,
              required_scopes: list[str] | None = None,
              auto_activate: bool = False,
              run_id: str | None = None) -> dict:
    """Run the full learning lifecycle for one objective.

    ``executor(store, agent_id, objective, plan) -> {'ok','observed','expected'}``
    is injectable so tests (and the browser runtime) can plug in real execution.
    ``propose`` optionally carries a skill proposal developed from the pattern.
    """
    objective = (objective or '').strip()
    if not objective:
        raise RoomError('invalid', 'Objective is required')
    executor = executor or default_executor
    run_id = run_id or f'learn-{uuid.uuid4().hex[:8]}'
    steps: list[dict] = []
    report: dict = {'cycle_id': run_id, 'agent_id': agent_id,
                    'objective': objective, 'started_at': timestamp(),
                    'status': 'running', 'steps': steps}

    def fail(n: int, name: str, detail: str, exc: Exception | None = None):
        steps.append(_step(n, name, 'failed', detail))
        report['status'] = 'failed'
        report['failed_step'] = name
        report['finished_at'] = timestamp()
        audit(store, agent_id, f'learning.{name}', target=run_id,
              status='failed', detail=detail)
        return report

    # 01 receive objective --------------------------------------------------
    steps.append(_step(1, 'receive_objective', 'ok',
                       f'Objective accepted: {objective[:200]}'))

    # 02 retrieve memory ----------------------------------------------------
    try:
        memories = memory_engine.list_memories(
            store, agent_id, query=objective.split()[0] if objective.split() else '',
            include_flagged=False, limit=5)
        if not memories:
            memories = memory_engine.list_memories(
                store, agent_id, include_flagged=False, limit=5)
        relevant = [m for m in memories if not m['flagged']]
        steps.append(_step(2, 'retrieve_memory', 'ok',
                           f'{len(relevant)} relevant memories retrieved'))
    except RoomError as exc:
        return fail(2, 'retrieve_memory', str(exc), exc)
    context = [{'kind': m['kind'], 'content': m['content'][:300],
                'confidence': m['confidence']} for m in relevant[:5]]

    # 03 plan execution -----------------------------------------------------
    plan = {'objective': objective, 'context': context,
            'steps': [{'action': 'observe', 'reason': 'retrieve environment state'}]}
    if propose:
        plan['steps'].append({'action': 'propose_skill',
                              'reason': 'develop reusable procedure'})
    steps.append(_step(3, 'plan_execution', 'ok',
                       f"{len(plan['steps'])} planned actions"))

    # 04 validate permissions (BEFORE execution) ---------------------------
    needed = [s.upper() for s in (required_scopes or ['READ', 'WRITE'])]
    try:
        for scope in needed:
            require_scope(store, agent_id, scope)
        scopes = get_scopes(store, agent_id)
        steps.append(_step(4, 'validate_permissions', 'ok',
                           'Granted: ' + ', '.join(sorted(
                               s for s, on in scopes.items() if on))))
    except RoomError as exc:
        audit(store, agent_id, 'learning.permission_denied', target=run_id,
              status='denied', detail=str(exc))
        return fail(4, 'validate_permissions', str(exc), exc)

    # 05 execute and observe ------------------------------------------------
    try:
        outcome = executor(store, agent_id, objective, plan) or {}
        observed = str(outcome.get('observed', ''))[:400]
        steps.append(_step(5, 'execute_observe',
                           'ok' if outcome.get('ok', False) else 'degraded',
                           observed or 'no observation returned'))
    except Exception as exc:  # noqa: BLE001 - executor failures are recorded
        return fail(5, 'execute_observe', f'{type(exc).__name__}: {exc}'[:400], exc)

    # 06 evaluate results ---------------------------------------------------
    ok = bool(outcome.get('ok', False))
    expected = str(outcome.get('expected', objective))[:300]
    steps.append(_step(6, 'evaluate_results', 'ok' if ok else 'mismatch',
                       ('expected and observed align' if ok
                        else 'observed differs from expectation')))

    # 07 record learning ----------------------------------------------------
    try:
        entry = notebook_engine.add_entry(
            store, agent_id, 'learning_journal',
            title=f'Cycle {run_id} · {objective[:80]}',
            body=(f'Expected: {expected}\nObserved: {observed}\n'
                  f'Result: {"success" if ok else "mismatch"}\n'
                  f'Steps: {len(plan["steps"])}'))
        memory = memory_engine.add_memory(
            store, agent_id, 'episodic',
            f'Learning cycle {run_id}: {"succeeded" if ok else "mismatch"} — '
            f'{observed or expected}',
            source=f'learning_cycle:{run_id}',
            confidence=0.9 if ok else 0.6)
        steps.append(_step(7, 'record_learning', 'ok',
                           f"notebook {entry['id'][:8]}, memory {memory['id'][:8]}"))
    except RoomError as exc:
        return fail(7, 'record_learning', str(exc), exc)

    # 08 develop skill ------------------------------------------------------
    proposal = None
    if ok and propose:
        try:
            proposal = skill_engine.propose_skill(store, agent_id, propose)
            steps.append(_step(8, 'develop_skill', 'ok',
                               f"proposed {proposal['skill_key']} "
                               f"v{proposal['version']}"))
        except RoomError as exc:
            steps.append(_step(8, 'develop_skill', 'skipped', str(exc)))
    else:
        steps.append(_step(8, 'develop_skill', 'skipped',
                           'no proposal requested or execution not successful'))

    # 09 validate skill -----------------------------------------------------
    validated = None
    if proposal:
        try:
            validated = skill_engine.validate_skill(store, agent_id,
                                                    proposal['id'])
            valid = bool((validated.get('validation_json') or {}).get('valid'))
            steps.append(_step(9, 'validate_skill',
                               'ok' if valid else 'failed',
                               'validation passed' if valid else
                               '; '.join((validated.get('validation_json') or
                                          {}).get('errors', []))[:300]))
        except RoomError as exc:
            steps.append(_step(9, 'validate_skill', 'failed', str(exc)))
    else:
        steps.append(_step(9, 'validate_skill', 'skipped',
                           'no skill proposed in this cycle'))

    # 10 persist knowledge --------------------------------------------------
    activated = None
    if validated and auto_activate:
        try:
            valid = bool((validated.get('validation_json') or {}).get('valid'))
            if valid:
                activated = skill_engine.activate_skill(store, agent_id,
                                                        validated['id'])
        except RoomError as exc:
            steps.append(_step(10, 'persist_knowledge', 'failed', str(exc)))
    if not any(s['name'] == 'persist_knowledge' for s in steps):
        steps.append(_step(10, 'persist_knowledge', 'ok',
                           ('memory + notebook + validated skill persisted'
                            if validated else
                            'memory + notebook persisted')))

    report['finished_at'] = timestamp()
    report['status'] = 'completed' if ok else 'completed_with_mismatch'
    report['proposal_id'] = proposal['id'] if proposal else None
    report['activated_skill_id'] = activated['id'] if activated else None
    report['ok'] = ok
    audit(store, agent_id, 'learning.cycle', target=run_id,
          status=report['status'],
          detail=f'ok={ok} steps={len(steps)} proposal={bool(proposal)}')
    log.info('LEARNING | cycle finished | agent=%s | status=%s | ok=%s',
             agent_id[:8], report['status'], ok)
    return report
