"""Agent Room identity — the persistent per-agent room profile.

Every agent gets a unique room identity when it is created: personality,
objective, memory namespace, status (idle/working/learning/blocked), and a
configuration version. Identity persists across restarts and LLM model changes
because it lives in SQLite alongside the passport, not in the model.

The room profile is the entry point the dashboard uses to assemble an agent's
room: identity + memory summary + notebook summary + skill profile + scopes +
collaboration summary + recent activity.
"""
from __future__ import annotations

import logging
import uuid

from . import (audit_engine, collaboration, memory_engine, notebook_engine,
               permission_engine, skill_engine)
from .models import timestamp
from .room_errors import RoomError

log = logging.getLogger('NX.room')

ROOM_STATUSES: tuple[str, ...] = ('idle', 'working', 'learning', 'blocked')
MAX_TEXT = 4000


def ensure_room(store, agent_id: str) -> dict:
    """Idempotently create the room profile for an agent (default identity)."""
    agent = store.get_agent(agent_id)
    if not agent:
        raise RoomError('not_found', 'Agent not found')
    with store.connection() as db:
        row = db.execute('SELECT * FROM agent_rooms WHERE agent_id=?',
                         (agent_id,)).fetchone()
        if not row:
            namespace = f'memory:{agent_id}'
            db.execute(
                """INSERT INTO agent_rooms
                   (agent_id,personality,objective,memory_namespace,room_status,
                    version,updated_at)
                   VALUES (?,?,?,?,?,1,?)""",
                (agent_id, (agent.get('description') or '')[:MAX_TEXT],
                 '', namespace, 'idle', timestamp()))
            row = db.execute('SELECT * FROM agent_rooms WHERE agent_id=?',
                             (agent_id,)).fetchone()
    return dict(row)


def get_room(store, agent_id: str) -> dict:
    with store.connection() as db:
        row = db.execute('SELECT * FROM agent_rooms WHERE agent_id=?',
                         (agent_id,)).fetchone()
    if not row:
        return ensure_room(store, agent_id)
    return dict(row)


def update_identity(store, agent_id: str, *, personality: str | None = None,
                    objective: str | None = None,
                    status: str | None = None) -> dict:
    """Update the room identity. Bumps the configuration version."""
    room = get_room(store, agent_id)
    if status is not None and status not in ROOM_STATUSES:
        raise RoomError('invalid', 'Unknown room status: ' + str(status))
    new_personality = room['personality'] if personality is None \
        else personality.strip()[:MAX_TEXT]
    new_objective = room['objective'] if objective is None \
        else objective.strip()[:MAX_TEXT]
    new_status = room['room_status'] if status is None else status
    with store.connection() as db:
        db.execute(
            """UPDATE agent_rooms SET personality=?,objective=?,room_status=?,
               version=version+1,updated_at=? WHERE agent_id=?""",
            (new_personality, new_objective, new_status, timestamp(), agent_id))
    audit_engine.record(store, agent_id, 'identity.update',
                        detail=f'status={new_status}')
    return get_room(store, agent_id)


def set_status(store, agent_id: str, status: str) -> dict:
    return update_identity(store, agent_id, status=status)


def room_overview(store, agent_id: str) -> dict:
    """Full room payload for the dashboard (single call per agent)."""
    agent = store.get_agent(agent_id)
    if not agent:
        raise RoomError('not_found', 'Agent not found')
    # Lazy idempotent provisioning: agents created before the Agent Room
    # (or by direct DB edits) get their room + scopes + default skills here.
    provision_agent(store, agent_id)
    room = get_room(store, agent_id)
    scopes = permission_engine.get_scopes(store, agent_id)
    return {
        'identity': {
            'agent_id': agent_id,
            'name': agent['name'],
            'role': agent['role'],
            'personality': room['personality'],
            'objective': room['objective'],
            'memory_namespace': room['memory_namespace'],
            'status': room['room_status'],
            'version': room['version'],
            'llm_provider': agent.get('llm_provider', ''),
            'llm_model': agent.get('llm_model', ''),
            'created_at': agent.get('created_at', ''),
            'updated_at': room.get('updated_at', ''),
            'is_active': bool(agent.get('is_active', 1)),
        },
        'memory': memory_engine.memory_summary(store, agent_id),
        'notebook': notebook_engine.notebook_summary(store, agent_id),
        'skills': skill_engine.skill_profile(store, agent_id)['counts'],
        'scopes': scopes,
        'level': permission_engine.level_of(scopes),
        'collaboration': collaboration.collab_summary(store, agent_id),
        'activity': audit_engine.list_audit(store, agent_id, limit=25),
        'history': store.agent_history(agent_id)[:10],
    }


def dashboard(store) -> dict:
    """Central Agent Room dashboard: every active agent's room at a glance."""
    agents = store.agents()
    rooms = []
    for agent in agents:
        provision_agent(store, agent['id'])  # lazy + idempotent
        room = get_room(store, agent['id'])
        scopes = permission_engine.get_scopes(store, agent['id'])
        mem = memory_engine.memory_summary(store, agent['id'])
        note = notebook_engine.notebook_summary(store, agent['id'])
        counts = skill_engine.skill_profile(store, agent['id'])['counts']
        rooms.append({
            'agent_id': agent['id'],
            'name': agent['name'],
            'role': agent['role'],
            'status': room['room_status'],
            'version': room['version'],
            'level': permission_engine.level_of(scopes),
            'scopes': scopes,
            'memories': mem['total'],
            'flagged_memories': mem['flagged'],
            'notebook_entries': note['total'],
            'skills_active': counts['active'],
            'skills_proposed': counts['proposed'],
            'skills_learned': counts['learned'],
            'objective': room['objective'],
            'updated_at': room['updated_at'],
        })
    with store.connection() as db:
        pending = db.execute(
            "SELECT COUNT(*) FROM shared_knowledge WHERE status='pending'"
        ).fetchone()[0]
        recent = [dict(r) for r in db.execute(
            'SELECT * FROM agent_audit ORDER BY id DESC LIMIT 30')]
    return {
        'rooms': rooms,
        'archived_agents': store.archived_agent_count(),
        'pending_knowledge': pending,
        'recent_activity': recent,
        'totals': {
            'agents': len(rooms),
            'memories': sum(r['memories'] for r in rooms),
            'notebook_entries': sum(r['notebook_entries'] for r in rooms),
            'skills_active': sum(r['skills_active'] for r in rooms),
            'skills_proposed': sum(r['skills_proposed'] for r in rooms),
        },
    }


def provision_agent(store, agent_id: str) -> dict:
    """One-call provisioning when an agent is created: identity + scopes +
    16 default skills. Idempotent; safe to call again after migration."""
    existed = bool(get_room_raw(store, agent_id))
    room = ensure_room(store, agent_id)
    skills = skill_engine.ensure_agent_skills(store, agent_id)
    if not existed:  # audit only the first provisioning, not every dashboard load
        audit_engine.record(store, agent_id, 'room.provision',
                            detail=f'skills={len(skills)}')
    return {'room': room, 'skills': len(skills)}


def get_room_raw(store, agent_id: str) -> dict | None:
    with store.connection() as db:
        row = db.execute('SELECT * FROM agent_rooms WHERE agent_id=?',
                         (agent_id,)).fetchone()
    return dict(row) if row else None


# --------------------------------------------------------------------------- #
# Digital board — live monitoring: what every agent is doing / has done
# --------------------------------------------------------------------------- #
def _board_cards(store) -> list[dict]:
    """One card per active agent with status, latest action and current task."""
    # Latest audit entry per agent (single pass over recent rows).
    latest: dict[str, dict] = {}
    with store.connection() as db:
        for row in db.execute(
                'SELECT agent_id,action,status,ts,detail FROM agent_audit '
                'ORDER BY id DESC LIMIT 500'):
            if row['agent_id'] and row['agent_id'] not in latest:
                latest[row['agent_id']] = dict(row)
        # Current (unfinished) team task per agent.
        current: dict[str, dict] = {}
        for row in db.execute(
                """SELECT a.agent_id,t.id,t.title,a.status
                   FROM team_task_assignments a
                   JOIN team_tasks t ON t.id=a.task_id
                   WHERE t.status IN ('open','in_progress')
                     AND a.status NOT IN ('completed','declined')"""):
            current[row['agent_id']] = {
                'task_id': row['id'], 'title': row['title'],
                'assignment': row['status']}
    cards: list[dict] = []
    for agent in store.agents():
        agent_id = agent['id']
        room = get_room(store, agent_id)
        scopes = permission_engine.get_scopes(store, agent_id)
        mem = memory_engine.memory_summary(store, agent_id)
        note = notebook_engine.notebook_summary(store, agent_id)
        counts = skill_engine.skill_profile(store, agent_id)['counts']
        act = latest.get(agent_id)
        cards.append({
            'agent_id': agent_id,
            'name': agent['name'],
            'role': agent['role'],
            'status': room['room_status'],
            'version': room['version'],
            'level': permission_engine.level_of(scopes),
            'memories': mem['total'],
            'flagged_memories': mem['flagged'],
            'notebook_entries': note['total'],
            'skills_active': counts['active'],
            'objective': room['objective'],
            'last_action': (act['action'] if act else ''),
            'last_action_status': (act['status'] if act else ''),
            'last_active_at': (act['ts'] if act else room['updated_at']),
            'current_task': current.get(agent_id),
            'updated_at': room['updated_at'],
        })
    return cards


def board(store) -> dict:
    """Digital board: status columns + what each agent has done + team tasks."""
    cards = _board_cards(store)
    columns: dict[str, list[dict]] = {s: [] for s in ROOM_STATUSES}
    for card in cards:
        columns.setdefault(card['status'], []).append(card)
    for rows in columns.values():
        rows.sort(key=lambda c: (c['last_active_at'] or ''), reverse=True)

    with store.connection() as db:
        recent = [dict(r) for r in db.execute(
            """SELECT a.ts,a.agent_id,g.name AS agent_name,a.action,
                      a.status,a.detail
               FROM agent_audit a LEFT JOIN agents g ON g.id=a.agent_id
               WHERE a.action NOT IN ('room.provision')
               ORDER BY a.id DESC LIMIT 30""")]
        task_rows = [dict(r) for r in db.execute(
            """SELECT id,title,status,created_at,updated_at
               FROM team_tasks WHERE status IN ('open','in_progress')
               ORDER BY created_at DESC LIMIT 20""")]
        progress = {r['task_id']: dict(r) for r in db.execute(
            """SELECT task_id, COUNT(*) AS total,
                      SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS done
               FROM team_task_assignments GROUP BY task_id""")}
        pending_knowledge = db.execute(
            "SELECT COUNT(*) FROM shared_knowledge WHERE status='pending'"
        ).fetchone()[0]
        done_tasks = [dict(r) for r in db.execute(
            """SELECT id,title,status,updated_at FROM team_tasks
               WHERE status IN ('completed','cancelled')
               ORDER BY updated_at DESC LIMIT 10""")]

    tasks = []
    for row in task_rows:
        prog = progress.get(row['id'], {'total': 0, 'done': 0})
        total = prog['total'] or 0
        done = prog['done'] or 0
        row['progress'] = {'total': total, 'completed': done,
                           'pct': int(round(100 * done / total)) if total else 0}
        tasks.append(row)

    return {
        'columns': [{'key': key, 'label': key.capitalize(), 'cards': rows}
                    for key, rows in columns.items()],
        'cards': cards,
        'recent_done': recent,
        'team_tasks': tasks,
        'finished_tasks': done_tasks,
        'monitor': {
            'agents': len(cards),
            'by_status': {key: len(rows) for key, rows in columns.items()},
            'working_on_task': sum(1 for c in cards if c['current_task']),
            'pending_knowledge': pending_knowledge,
            'active_team_tasks': len(tasks),
        },
        'generated_at': timestamp(),
    }
