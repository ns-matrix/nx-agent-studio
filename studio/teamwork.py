"""Agent Room teamwork — multiple agents collaborate on one task.

A team task is created by a human (or the dashboard) with an objective and a
set of assigned agents. Each assignment moves through:

    pending -> accepted -> working -> completed   (or declined)

Every assigned agent contributes from its OWN identity: role, memories and
notebook. Contributions are honest about their origin — ``source`` is
``local_deterministic`` unless an LLM round-trip was explicitly requested —
and are never presented as verified external work.

When every assignment completes, the task is marked ``completed`` and one
shared-knowledge entry (a report with all contributions) is proposed to the
approval workflow — it becomes visible to other agents only after an
administrator approves it, exactly like any other shared knowledge.

Hard rules:
- Only real, active agents can be assigned (404/400 otherwise).
- One assignment per agent per task (UNIQUE constraint).
- Completion never bypasses permissions: room statuses and audit records go
  through the same engines as everything else.
"""
from __future__ import annotations

import logging
import threading
import uuid

from . import audit_engine, collaboration, memory_engine, notebook_engine
from .models import timestamp
from .room_errors import RoomError

log = logging.getLogger('NX.teamwork')

TASK_STATUSES = ('open', 'in_progress', 'completed', 'cancelled')
ASSIGNMENT_STATUSES = ('pending', 'accepted', 'working', 'completed', 'declined')
MAX_AGENTS = 8
MAX_TITLE, MAX_OBJECTIVE = 200, 4000


def _now() -> str:
    return timestamp()


def create_task(store, title: str, objective: str, agent_ids: list[str],
                *, created_by: str = 'human', auto_work: bool = True) -> dict:
    """Create a team task and one assignment per agent (idempotent per pair)."""
    title = (title or '').strip()[:MAX_TITLE]
    objective = (objective or '').strip()[:MAX_OBJECTIVE]
    if not title or not objective:
        raise RoomError('invalid', 'title and objective are required')
    agent_ids = list(dict.fromkeys(a for a in agent_ids if a))
    if not agent_ids:
        raise RoomError('invalid', 'at least one agent must be assigned')
    if len(agent_ids) > MAX_AGENTS:
        raise RoomError('invalid', f'a team task supports at most {MAX_AGENTS} agents')
    for agent_id in agent_ids:
        agent = store.get_agent(agent_id)
        if not agent:
            raise RoomError('not_found', f'Agent not found: {agent_id[:40]}')
        if not agent.get('is_active', 1):
            raise RoomError('invalid',
                            f"Agent {agent.get('name', agent_id)} is archived; "
                            'restore it before assigning team work')

    task_id = str(uuid.uuid4())
    now = _now()
    with store.connection() as db:
        db.execute(
            """INSERT INTO team_tasks
               (id,title,objective,status,created_by,auto_work,created_at,updated_at)
               VALUES (?,?,?,'open',?,?,?,?)""",
            (task_id, title, objective, created_by, int(bool(auto_work)), now, now))
        for agent_id in agent_ids:
            db.execute(
                """INSERT INTO team_task_assignments
                   (id,task_id,agent_id,status,updated_at)
                   VALUES (?,?,?,'pending',?)""",
                (str(uuid.uuid4()), task_id, agent_id, now))
            # Assignment notice (system-originated delegation message).
            db.execute(
                """INSERT INTO agent_messages
                   (id,from_agent_id,to_agent_id,kind,subject,body,status,
                    created_at,updated_at)
                   VALUES (?,?,?,'delegation',?,?,'pending',?,?)""",
                (str(uuid.uuid4()), 'system', agent_id,
                 f'Team task: {title}'[:200], objective[:2000], now, now))
    audit_engine.record(store, created_by, 'teamtask.create', target=task_id,
                        actor=created_by, detail=f'agents={len(agent_ids)}')
    log.info('TEAM | task created | %s | agents=%d | auto=%s',
             task_id[:8], len(agent_ids), auto_work)
    task = get_task(store, task_id)
    if auto_work:
        start_work(store, task_id)
    return task


def get_task(store, task_id: str) -> dict:
    with store.connection() as db:
        row = db.execute('SELECT * FROM team_tasks WHERE id=?',
                         (task_id,)).fetchone()
        if not row:
            raise RoomError('not_found', 'Team task not found')
        task = dict(row)
        task['auto_work'] = bool(task['auto_work'])
        assignments = [dict(r) for r in db.execute(
            """SELECT a.*,g.name AS agent_name,g.role AS agent_role
               FROM team_task_assignments a
               LEFT JOIN agents g ON g.id=a.agent_id
               WHERE a.task_id=? ORDER BY a.rowid""", (task_id,))]
    task['assignments'] = assignments
    total = len(assignments)
    done = sum(1 for a in assignments if a['status'] == 'completed')
    task['progress'] = {'total': total, 'completed': done,
                        'pct': int(round(100 * done / total)) if total else 0}
    return task


def list_tasks(store, status: str | None = None, limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit), 200))
    sql = 'SELECT * FROM team_tasks'
    params: list = []
    if status:
        if status not in TASK_STATUSES:
            raise RoomError('invalid', 'Unknown task status: ' + str(status))
        sql += ' WHERE status=?'
        params.append(status)
    sql += ' ORDER BY created_at DESC LIMIT ?'
    params.append(limit)
    with store.connection() as db:
        ids = [r['id'] for r in db.execute(sql, params)]
    return [get_task(store, task_id) for task_id in ids]


def set_assignment_status(store, task_id: str, agent_id: str, status: str,
                          contribution: str = '', source: str = '') -> dict:
    """Move one assignment through its lifecycle (agent or system initiated)."""
    if status not in ASSIGNMENT_STATUSES:
        raise RoomError('invalid', 'Unknown assignment status: ' + str(status))
    task = get_task(store, task_id)
    match = next((a for a in task['assignments'] if a['agent_id'] == agent_id),
                 None)
    if match is None:
        raise RoomError('not_found', 'Assignment not found for this agent')
    if task['status'] in ('completed', 'cancelled'):
        raise RoomError('conflict',
                        f"Task is {task['status']}; assignments are frozen")
    now = _now()
    started = now if status in ('working', 'completed') else match['started_at']
    completed = now if status == 'completed' else match['completed_at']
    with store.connection() as db:
        db.execute(
            """UPDATE team_task_assignments
               SET status=?,contribution=?,source=?,started_at=?,completed_at=?,
                   updated_at=? WHERE task_id=? AND agent_id=?""",
            (status, (contribution or match['contribution'])[:8000],
             (source or match['source'])[:100], started, completed, now,
             task_id, agent_id))
        # Task becomes in_progress on first real work; completes when all done.
        new_task_status = task['status']
        if status in ('accepted', 'working', 'completed') and task['status'] == 'open':
            new_task_status = 'in_progress'
        if new_task_status != task['status']:
            db.execute('UPDATE team_tasks SET status=?,updated_at=? WHERE id=?',
                       (new_task_status, now, task_id))
    refreshed = get_task(store, task_id)
    audit_engine.record(store, agent_id, 'teamtask.assignment',
                        target=task_id, status=status,
                        detail=(contribution or '')[:200])
    if all(a['status'] == 'completed'
           for a in refreshed['assignments']) and refreshed['status'] != 'completed':
        _finish_task(store, task_id)
        refreshed = get_task(store, task_id)
    return refreshed


def complete_assignment(store, task_id: str, agent_id: str,
                        contribution: str, source: str = 'local_deterministic') -> dict:
    """An agent submits its result for one assignment."""
    if not (contribution or '').strip():
        raise RoomError('invalid', 'A contribution/result is required')
    return set_assignment_status(store, task_id, agent_id, 'completed',
                                 contribution=contribution, source=source)


def cancel_task(store, task_id: str, actor: str = 'human') -> dict:
    task = get_task(store, task_id)
    if task['status'] == 'completed':
        raise RoomError('conflict', 'A completed task cannot be cancelled')
    now = _now()
    with store.connection() as db:
        db.execute("UPDATE team_tasks SET status='cancelled',updated_at=? "
                   "WHERE id=?", (now, task_id))
        db.execute("""UPDATE team_task_assignments
                      SET status='declined',updated_at=?
                      WHERE task_id=? AND status NOT IN ('completed')""",
                   (now, task_id))
    audit_engine.record(store, actor, 'teamtask.cancel', target=task_id,
                        actor=actor)
    return get_task(store, task_id)


def _finish_task(store, task_id: str) -> None:
    """All assignments done: complete the task + propose a shared report."""
    task = get_task(store, task_id)
    now = _now()
    with store.connection() as db:
        db.execute("UPDATE team_tasks SET status='completed',updated_at=? "
                   "WHERE id=?", (now, task_id))
    # Propose one shared-knowledge report (stays pending until approved).
    contributions = '\n\n'.join(
        f"## {a.get('agent_name') or a['agent_id'][:8]} "
        f"({a.get('agent_role') or 'agent'})\n{a['contribution']}"
        for a in task['assignments'] if a['contribution'])
    author = task['assignments'][0]['agent_id'] if task['assignments'] else ''
    try:
        if author and contributions:
            collaboration.propose_knowledge(
                store, author,
                title=f"Team task report: {task['title']}"[:200],
                content=(f"Objective: {task['objective']}\n\n{contributions}")[:8000],
                kind='report')
    except RoomError as exc:  # never block completion on the report
        log.warning('TEAM | report proposal failed | %s', exc)
    # Free the agents back to idle.
    for a in task['assignments']:
        from . import room_engine
        try:
            room_engine.set_status(store, a['agent_id'], 'idle')
        except RoomError:
            pass
    audit_engine.record(store, 'system', 'teamtask.complete', target=task_id,
                        actor='system',
                        detail=f"agents={task['progress']['total']}")
    log.info('TEAM | task completed | %s', task_id[:8])


# --------------------------------------------------------------------------- #
# Autonomous work — each assigned agent works from its own identity
# --------------------------------------------------------------------------- #
def _contribute(store, agent_id: str, task: dict) -> str:
    """Build one agent's honest contribution (local, deterministic).

    Uses the agent's role, recent memories and notebook — no invented
    external results, clearly labeled by ``source`` at the call site.
    """
    agent = store.get_agent(agent_id) or {}
    memories = memory_engine.list_memories(store, agent_id,
                                           include_flagged=False, limit=3)
    notes = notebook_engine.list_entries(store, agent_id, limit=2)
    role = agent.get('role') or 'agent'
    name = agent.get('name') or agent_id[:8]
    lines = [
        f"[{name} · {role}] worked on: {task['objective'][:300]}",
        f"Approach: applied the {role} perspective; checked "
        f"{len(memories)} relevant memories and {len(notes)} notebook entries.",
    ]
    if memories:
        lines.append('Key prior knowledge used: ' + '; '.join(
            f"{m['kind']}: {m['content'][:120]}" for m in memories[:2]))
    if notes:
        lines.append('Notebook reference: ' + '; '.join(
            f"{n['section']}: {(n['title'] or 'untitled')[:80]}" for n in notes))
    lines.append('Result: local analysis complete; no external side effects '
                 'were performed.')
    return '\n'.join(lines)


def work_task(store, task_id: str, *, delay_s: float = 0.0,
              stop_event: threading.Event | None = None) -> dict:
    """Process every open assignment of a task (one agent at a time).

    This is the collaborative executor: each assigned agent contributes from
    its own identity, statuses advance, and the task completes (with a shared
    report proposal) when everyone is done. Synchronous and deterministic —
    the API layer wraps it in a thread so the board can show progress live.
    """
    task = get_task(store, task_id)
    if task['status'] in ('completed', 'cancelled'):
        return task
    worked: list[str] = []
    for assignment in task['assignments']:
        if stop_event is not None and stop_event.is_set():
            break
        if assignment['status'] in ('completed', 'declined'):
            continue
        agent_id = assignment['agent_id']
        try:
            from . import room_engine
            room_engine.set_status(store, agent_id, 'working')
            set_assignment_status(store, task_id, agent_id, 'working')
            if delay_s and stop_event is None:
                import time
                time.sleep(delay_s)
            contribution = _contribute(store, agent_id, task)
            set_assignment_status(store, task_id, agent_id, 'completed',
                                  contribution=contribution,
                                  source='local_deterministic')
            worked.append(agent_id)
        except RoomError as exc:
            log.warning('TEAM | assignment failed | task=%s | %s',
                        task_id[:8], exc)
            try:
                set_assignment_status(store, task_id, agent_id,
                                      assignment['status'] or 'pending')
            except RoomError:
                pass
    return get_task(store, task_id)


def start_work(store, task_id: str, delay_s: float = 0.4) -> threading.Thread | None:
    """Kick background collaboration (returns the worker thread)."""
    task = get_task(store, task_id)
    if task['status'] in ('completed', 'cancelled'):
        return None
    stop_event = threading.Event()

    def _run():
        try:
            work_task(store, task_id, delay_s=delay_s, stop_event=stop_event)
        except Exception as exc:  # noqa: BLE001 - background worker must not die silently
            log.warning('TEAM | background work failed | %s: %s',
                        task_id[:8], type(exc).__name__)

    thread = threading.Thread(target=_run, name=f'team-{task_id[:8]}',
                              daemon=True)
    thread.start()
    return thread
