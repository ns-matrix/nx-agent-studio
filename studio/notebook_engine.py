"""Agent Room personal notebook — the agent's persistent learning journal.

Ten fixed sections per agent (private by default; other agents need an
explicitly granted READ permission to see them):

  notes             agent-generated working notes
  observations      information collected from the environment
  learning_journal  knowledge acquired during execution
  mistake_log       errors and their resolutions
  ideas             potential improvements
  experiments       hypotheses and validation results
  reflections       post-execution summaries
  skill_development proposed reusable capabilities
  todo              future internal tasks
  references        supporting documents and sources

Entries store observable decision summaries and outcomes — never hidden model
reasoning.
"""
from __future__ import annotations

import logging
import uuid

from .models import timestamp
from .room_errors import RoomError

log = logging.getLogger('NX.notebook')

NOTEBOOK_SECTIONS: tuple[str, ...] = (
    'notes', 'observations', 'learning_journal', 'mistake_log', 'ideas',
    'experiments', 'reflections', 'skill_development', 'todo', 'references')

SECTION_LABELS: dict[str, str] = {
    'notes': 'Personal notes',
    'observations': 'Observations',
    'learning_journal': 'Learning journal',
    'mistake_log': 'Mistake log',
    'ideas': 'Ideas',
    'experiments': 'Experiments',
    'reflections': 'Task reflections',
    'skill_development': 'Skill development',
    'todo': 'To-do list',
    'references': 'References',
}

MAX_TITLE, MAX_BODY = 200, 8000
MAX_PER_SECTION = 300


def add_entry(store, agent_id: str, section: str, title: str, body: str,
              *, visibility: str = 'private') -> dict:
    if section not in NOTEBOOK_SECTIONS:
        raise RoomError('invalid', 'Unknown notebook section: ' + str(section))
    if visibility not in ('private', 'shared'):
        raise RoomError('invalid', 'visibility must be private or shared')
    title = (title or '').strip()[:MAX_TITLE]
    body = (body or '').strip()
    if not body and not title:
        raise RoomError('invalid', 'Notebook entry needs a title or body')
    if len(body) > MAX_BODY:
        raise RoomError('invalid', f'Body exceeds {MAX_BODY} characters')
    with store.connection() as db:
        n = db.execute(
            'SELECT COUNT(*) FROM agent_notebook_entries '
            'WHERE agent_id=? AND section=?', (agent_id, section)).fetchone()[0]
        if n >= MAX_PER_SECTION:
            raise RoomError('limit_reached', 'Notebook section is full')
        entry_id = str(uuid.uuid4())
        now = timestamp()
        db.execute(
            """INSERT INTO agent_notebook_entries
               (id,agent_id,section,title,body,visibility,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (entry_id, agent_id, section, title, body, visibility, now, now))
    log.info('NOTEBOOK | added | agent=%s | section=%s', agent_id[:8], section)
    return get_entry(store, entry_id)


def get_entry(store, entry_id: str) -> dict:
    with store.connection() as db:
        row = db.execute('SELECT * FROM agent_notebook_entries WHERE id=?',
                         (entry_id,)).fetchone()
    if not row:
        raise RoomError('not_found', 'Notebook entry not found')
    return dict(row)


def list_entries(store, agent_id: str, section: str | None = None,
                 query: str = '', limit: int = 200) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    sql = 'SELECT * FROM agent_notebook_entries WHERE agent_id=?'
    params: list = [agent_id]
    if section:
        if section not in NOTEBOOK_SECTIONS:
            raise RoomError('invalid', 'Unknown notebook section: ' + str(section))
        sql += ' AND section=?'
        params.append(section)
    if query:
        sql += ' AND (title LIKE ? OR body LIKE ?)'
        params.extend([f'%{query}%', f'%{query}%'])
    sql += ' ORDER BY updated_at DESC,id DESC LIMIT ?'
    params.append(limit)
    with store.connection() as db:
        return [dict(r) for r in db.execute(sql, params)]


def update_entry(store, entry_id: str, *, title: str | None = None,
                 body: str | None = None, section: str | None = None) -> dict:
    item = get_entry(store, entry_id)
    if section is not None and section not in NOTEBOOK_SECTIONS:
        raise RoomError('invalid', 'Unknown notebook section: ' + str(section))
    new_title = item['title'] if title is None else title.strip()[:MAX_TITLE]
    new_body = item['body'] if body is None else body.strip()
    if len(new_body) > MAX_BODY:
        raise RoomError('invalid', f'Body exceeds {MAX_BODY} characters')
    with store.connection() as db:
        db.execute(
            'UPDATE agent_notebook_entries SET title=?,body=?,section=?,'
            'updated_at=? WHERE id=?',
            (new_title, new_body, section or item['section'], timestamp(),
             entry_id))
    return get_entry(store, entry_id)


def delete_entry(store, entry_id: str) -> None:
    with store.connection() as db:
        cur = db.execute('DELETE FROM agent_notebook_entries WHERE id=?',
                         (entry_id,))
        if not cur.rowcount:
            raise RoomError('not_found', 'Notebook entry not found')
    log.info('NOTEBOOK | deleted | id=%s', entry_id[:8])


def notebook_summary(store, agent_id: str) -> dict[str, int]:
    with store.connection() as db:
        rows = db.execute(
            'SELECT section,COUNT(*) AS n FROM agent_notebook_entries '
            'WHERE agent_id=? GROUP BY section', (agent_id,)).fetchall()
        summary = {s: 0 for s in NOTEBOOK_SECTIONS}
        for r in rows:
            summary[r['section']] = r['n']
        summary['total'] = sum(summary.values())
        return summary
