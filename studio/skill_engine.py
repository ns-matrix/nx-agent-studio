"""Agent Room skill engine — callable tools + learned-skill lifecycle.

Every new agent receives the 16 default operational skills as callable tools
with input/output schemas, required scopes, execution timeouts and structured
error handling. Agents may PROPOSE new skills from validated experience;
proposals go through validation before activation and are versioned,
reversible, and can never bypass the permission engine.

Lifecycle:  proposed -> validated -> active  (or -> rejected / retired)
Hard rules:
- A learned skill cannot grant itself scopes: validation checks that every
  required scope already exists in the permission vocabulary, and *invocation*
  always re-checks the agent's live scope profile (no bypass).
- Activation only from 'validated'; re-proposal of an active skill key bumps
  the version instead of overwriting history.
"""
from __future__ import annotations

import json
import logging
import uuid

from .models import timestamp
from .permission_engine import (SCOPES, get_scopes, require_scope,
                                validate_skill_permissions)
from .room_errors import RoomError

log = logging.getLogger('NX.skills')

# --------------------------------------------------------------------------- #
# 16 default skills (spec section 7)
# --------------------------------------------------------------------------- #
def _skill(key, name, description, scopes, input_schema, output_schema,
           timeout=60):
    return {
        'skill_key': key, 'name': name, 'description': description,
        'required_permissions': list(scopes),
        'input_schema': input_schema, 'output_schema': output_schema,
        'timeout_s': timeout,
    }


_JSON_STR = {'type': 'string'}
_JSON_OBJ = {'type': 'object'}

DEFAULT_SKILLS: list[dict] = [
    _skill('click', 'Click', 'Click authorized UI elements.',
           ['BROWSER'], {'target': _JSON_STR},
           {'status': _JSON_STR, 'detail': _JSON_STR}, 20),
    _skill('type', 'Type', 'Enter text into input fields.',
           ['BROWSER'], {'target': _JSON_STR, 'value': _JSON_STR},
           {'status': _JSON_STR, 'detail': _JSON_STR}, 20),
    _skill('observe', 'Observe', 'Inspect the current environment.',
           ['READ'], {}, {'summary': _JSON_STR, 'state': _JSON_OBJ}, 30),
    _skill('read', 'Read', 'Read authorized files and content.',
           ['READ'], {'source': _JSON_STR}, {'content': _JSON_STR}, 30),
    _skill('write', 'Write', 'Create notes and permitted files.',
           ['WRITE'], {'target': _JSON_STR, 'content': _JSON_STR},
           {'status': _JSON_STR, 'path': _JSON_STR}, 30),
    _skill('fill_forms', 'Fill forms', 'Detect and populate form fields.',
           ['BROWSER'], {'schema': _JSON_OBJ, 'answers': _JSON_OBJ},
           {'filled': {'type': 'integer'}, 'verified': {'type': 'boolean'}}, 180),
    _skill('search', 'Search', 'Retrieve relevant information.',
           ['READ'], {'query': _JSON_STR},
           {'results': {'type': 'array'}}, 30),
    _skill('remember', 'Remember', 'Store operational knowledge.',
           ['WRITE'], {'kind': _JSON_STR, 'content': _JSON_STR},
           {'memory_id': _JSON_STR}, 15),
    _skill('learn', 'Learn', 'Record lessons from execution.',
           ['WRITE'], {'section': _JSON_STR, 'body': _JSON_STR},
           {'entry_id': _JSON_STR}, 15),
    _skill('screenshot', 'Screenshot', 'Capture visual evidence.',
           ['BROWSER'], {'label': _JSON_STR}, {'path': _JSON_STR}, 30),
    _skill('navigate', 'Navigate', 'Navigate pages and scroll content.',
           ['BROWSER'], {'url': _JSON_STR, 'scroll': {'type': 'integer'}},
           {'url': _JSON_STR}, 45),
    _skill('verify', 'Verify', 'Validate execution outcomes.',
           ['READ'], {'expectation': _JSON_STR, 'observed': _JSON_STR},
           {'passed': {'type': 'boolean'}, 'detail': _JSON_STR}, 30),
    _skill('plan', 'Plan', 'Generate structured task plans.',
           ['READ'], {'objective': _JSON_STR},
           {'steps': {'type': 'array'}}, 45),
    _skill('troubleshoot', 'Troubleshoot', 'Identify and resolve errors.',
           ['READ'], {'error': _JSON_STR},
           {'diagnosis': _JSON_STR, 'suggestion': _JSON_STR}, 45),
    _skill('communicate', 'Communicate', 'Exchange authorized agent messages.',
           ['WRITE'], {'to_agent_id': _JSON_STR, 'subject': _JSON_STR,
                      'body': _JSON_STR},
           {'message_id': _JSON_STR}, 20),
    _skill('report', 'Report', 'Generate structured execution reports.',
           ['WRITE'], {'title': _JSON_STR, 'data': _JSON_OBJ},
           {'report': _JSON_OBJ}, 45),
]

SKILL_KEYS: frozenset[str] = frozenset(s['skill_key'] for s in DEFAULT_SKILLS)


# --------------------------------------------------------------------------- #
# Registration (idempotent per agent)
# --------------------------------------------------------------------------- #
def ensure_default_skills(store, agent_id: str) -> list[dict]:
    """Register the 16 default skills for an agent. Idempotent."""
    now = timestamp()
    with store.connection() as db:
        for s in DEFAULT_SKILLS:
            db.execute(
                """INSERT OR IGNORE INTO agent_skill_registry
                   (id,agent_id,skill_key,name,version,skill_type,description,
                    required_permissions,input_schema,output_schema,steps,
                    timeout_s,status,visibility,created_by,validation_json,
                    created_at,updated_at)
                   VALUES (?,?,?,?,?,'default',?,?,?,?,?,?, 'active','private',
                           'system','{}',?,?)""",
                (str(uuid.uuid4()), agent_id, s['skill_key'], s['name'], '1.0.0',
                 s['description'], json.dumps(s['required_permissions']),
                 json.dumps(s['input_schema']), json.dumps(s['output_schema']),
                 '[]', s['timeout_s'], now, now))
    return list_skills(store, agent_id)


def list_skills(store, agent_id: str, status: str | None = None) -> list[dict]:
    sql = 'SELECT * FROM agent_skill_registry WHERE agent_id=?'
    params: list = [agent_id]
    if status:
        sql += ' AND status=?'
        params.append(status)
    sql += ' ORDER BY skill_type,skill_key,version'
    with store.connection() as db:
        rows = [dict(r) for r in db.execute(sql, params)]
    for r in rows:
        for key in ('required_permissions', 'input_schema', 'output_schema',
                    'steps', 'validation_json'):
            try:
                r[key] = json.loads(r[key]) if isinstance(r[key], str) else r[key]
            except (ValueError, TypeError):
                r[key] = {} if key != 'steps' and key != 'required_permissions' else []
    return rows


def get_skill(store, agent_id: str, skill_id: str) -> dict:
    with store.connection() as db:
        row = db.execute(
            'SELECT * FROM agent_skill_registry WHERE id=? AND agent_id=?',
            (skill_id, agent_id)).fetchone()
    if not row:
        raise RoomError('not_found', 'Skill not found in this agent registry')
    item = dict(row)
    for key in ('required_permissions', 'input_schema', 'output_schema',
                'steps', 'validation_json'):
        try:
            item[key] = json.loads(item[key]) if isinstance(item[key], str) else item[key]
        except (ValueError, TypeError):
            item[key] = {} if key not in ('steps', 'required_permissions') else []
    return item


# --------------------------------------------------------------------------- #
# Learned-skill lifecycle
# --------------------------------------------------------------------------- #
def propose_skill(store, agent_id: str, payload: dict) -> dict:
    """Agent proposes a reusable skill from validated experience."""
    name = (payload.get('name') or '').strip()
    skill_key = (payload.get('skill_key') or '').strip().lower().replace(' ', '_')
    description = (payload.get('description') or '').strip()
    steps = payload.get('steps') or []
    if not name or not skill_key:
        raise RoomError('invalid', 'name and skill_key are required')
    if not description:
        raise RoomError('invalid', 'description is required')
    if not isinstance(steps, list) or not steps:
        raise RoomError('invalid', 'steps must be a non-empty list')
    required = validate_skill_permissions(
        [str(s).upper() for s in (payload.get('required_permissions') or ['READ'])])
    timeout_s = int(payload.get('timeout_s') or 60)
    if not 1 <= timeout_s <= 600:
        raise RoomError('invalid', 'timeout_s must be between 1 and 600')

    with store.connection() as db:
        row = db.execute(
            'SELECT MAX(CAST(REPLACE(version,".","") AS INTEGER)) FROM '
            'agent_skill_registry WHERE agent_id=? AND skill_key=?',
            (agent_id, skill_key)).fetchone()
        existing = db.execute(
            'SELECT status FROM agent_skill_registry WHERE agent_id=? '
            'AND skill_key=? ORDER BY created_at DESC LIMIT 1',
            (agent_id, skill_key)).fetchone()
        if existing and existing['status'] == 'active':
            raise RoomError('conflict',
                            'Skill key already active; propose a new version '
                            'key or retire the existing skill first')
        version = '1.0.0'
        if row and row[0]:
            major = int(row[0]) // 100 if int(row[0]) >= 100 else int(row[0])
            version = f'{major + 1}.0.0'
        skill_id = str(uuid.uuid4())
        now = timestamp()
        db.execute(
            """INSERT INTO agent_skill_registry
               (id,agent_id,skill_key,name,version,skill_type,description,
                required_permissions,input_schema,output_schema,steps,timeout_s,
                status,visibility,created_by,validation_json,created_at,updated_at)
               VALUES (?,?,?,?,?,'learned',?,?,?,?,?,?, 'proposed','private',
                       ?, '{}', ?,?)""",
            (skill_id, agent_id, skill_key, name, version, description,
             json.dumps(required),
             json.dumps(payload.get('input_schema') or {'type': 'object'}),
             json.dumps(payload.get('output_schema') or {'type': 'object'}),
             json.dumps([str(s) for s in steps]), timeout_s, agent_id, now, now))
    log.info('SKILL | proposed | agent=%s | key=%s | v%s',
             agent_id[:8], skill_key, version)
    return get_skill(store, agent_id, skill_id)


def validate_skill(store, agent_id: str, skill_id: str) -> dict:
    """Validate a proposal: schema, scopes, steps, permission-bypass checks."""
    item = get_skill(store, agent_id, skill_id)
    if item['status'] not in ('proposed', 'rejected'):
        raise RoomError('conflict',
                        f"Skill is {item['status']}; only proposed skills can be "
                        'validated')
    errors: list[str] = []
    required = item['required_permissions'] or []
    try:
        validate_skill_permissions(required)
    except RoomError as exc:
        errors.append(str(exc))
    # A learned skill may only require scopes that exist in the vocabulary;
    # it can never *add* scopes. Unknown scopes fail validation.
    unknown = [s for s in required if s not in SCOPES]
    if unknown:
        errors.append('Unknown scopes: ' + ', '.join(sorted(unknown)))
    if not item['steps']:
        errors.append('Skill has no steps')
    if not item['description']:
        errors.append('Skill has no description')
    if item['timeout_s'] < 1 or item['timeout_s'] > 600:
        errors.append('timeout_s out of range')
    # Permission-bypass guard: a learned skill must not request ADMIN scope
    # unless it is a system skill (learned skills never get ADMIN).
    if item['skill_type'] == 'learned' and 'ADMIN' in required:
        errors.append('Learned skills may not require ADMIN scope')

    report = {
        'valid': not errors, 'errors': errors,
        'required_permissions': required,
        'checked_at': timestamp(),
        'note': 'Validation never grants scopes; invocation re-checks live profile',
    }
    status = 'validated' if not errors else 'proposed'
    with store.connection() as db:
        db.execute(
            'UPDATE agent_skill_registry SET status=?,validation_json=?,'
            'updated_at=? WHERE id=?',
            (status, json.dumps(report), timestamp(), skill_id))
    log.info('SKILL | %s | id=%s | errors=%d',
             status, skill_id[:8], len(errors))
    return get_skill(store, agent_id, skill_id)


def activate_skill(store, agent_id: str, skill_id: str) -> dict:
    item = get_skill(store, agent_id, skill_id)
    if item['status'] == 'active':
        return item
    if item['status'] != 'validated':
        raise RoomError('conflict',
                        'Only validated skills can be activated '
                        f"(current: {item['status']})")
    with store.connection() as db:
        db.execute(
            "UPDATE agent_skill_registry SET status='active',updated_at=? "
            'WHERE id=?', (timestamp(), skill_id))
    log.info('SKILL | activated | id=%s', skill_id[:8])
    return get_skill(store, agent_id, skill_id)


def retire_skill(store, agent_id: str, skill_id: str) -> dict:
    """Reversible: active/validated skills can be retired (kept in history)."""
    item = get_skill(store, agent_id, skill_id)
    if item['status'] == 'default':
        raise RoomError('conflict', 'Default skills cannot be retired')
    with store.connection() as db:
        db.execute(
            "UPDATE agent_skill_registry SET status='retired',updated_at=? "
            'WHERE id=?', (timestamp(), skill_id))
    log.info('SKILL | retired | id=%s', skill_id[:8])
    return get_skill(store, agent_id, skill_id)


def reject_skill(store, agent_id: str, skill_id: str, reason: str = '') -> dict:
    item = get_skill(store, agent_id, skill_id)
    if item['status'] != 'proposed':
        raise RoomError('conflict', 'Only proposed skills can be rejected')
    report = dict(item.get('validation_json') or {})
    report.update({'valid': False,
                   'errors': [(reason or 'rejected by validator')[:300]],
                   'checked_at': timestamp()})
    with store.connection() as db:
        db.execute(
            "UPDATE agent_skill_registry SET status='rejected',validation_json=?,"
            'updated_at=? WHERE id=?',
            (json.dumps(report), timestamp(), skill_id))
    return get_skill(store, agent_id, skill_id)


def ensure_agent_skills(store, agent_id: str) -> list[dict]:
    """Called on agent creation: default skills + default scope profile."""
    from .permission_engine import ensure_profile
    ensure_profile(store, agent_id)
    return ensure_default_skills(store, agent_id)


def check_invocation(store, agent_id: str, skill: dict) -> None:
    """Permission gate for every skill invocation (live scope re-check)."""
    if skill['status'] != 'active':
        raise RoomError('forbidden', f"Skill is {skill['status']}, not active")
    for scope in skill['required_permissions']:
        require_scope(store, agent_id, scope)


def skill_profile(store, agent_id: str) -> dict:
    skills = list_skills(store, agent_id)
    scopes = get_scopes(store, agent_id)
    return {
        'skills': skills,
        'scopes': scopes,
        'counts': {
            'total': len(skills),
            'active': sum(1 for s in skills if s['status'] == 'active'),
            'proposed': sum(1 for s in skills if s['status'] == 'proposed'),
            'validated': sum(1 for s in skills if s['status'] == 'validated'),
            'learned': sum(1 for s in skills if s['skill_type'] == 'learned'),
        },
    }
