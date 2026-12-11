"""Agent Room memory engine.

Seven persistent memory categories per agent namespace:

  short_term    current task context / temporary variables
  long_term     persistent facts, preferences, learned information
  episodic      previous tasks, events, failures, experiences
  semantic      concepts, documentation, factual knowledge
  procedural    learned workflows and execution procedures
  reflective    task summaries, lessons, improvement notes
  shared        approved knowledge visible to other agents

Every entry carries ownership (agent namespace), timestamps, source reference,
confidence score, version number and full version history. Outdated or
conflicting entries are FLAGGED for correction instead of being treated as
facts. Secrets never live here — they go to the separate secrets manager
(:mod:`studio.secrets_manager`).
"""
from __future__ import annotations

import logging
import uuid

from .models import timestamp
from .room_errors import RoomError

log = logging.getLogger('NX.memory')

MEMORY_KINDS: tuple[str, ...] = (
    'short_term', 'long_term', 'episodic', 'semantic',
    'procedural', 'reflective', 'shared')

MAX_CONTENT = 8000
MAX_PER_AGENT = 500          # bounded storage per namespace
MIN_CONFIDENCE, MAX_CONFIDENCE = 0.0, 1.0


def _validate(kind: str, content: str, confidence: float) -> tuple[str, str]:
    if kind not in MEMORY_KINDS:
        raise RoomError('invalid', 'Unknown memory kind: ' + str(kind))
    content = (content or '').strip()
    if not content:
        raise RoomError('invalid', 'Memory content is required')
    if len(content) > MAX_CONTENT:
        raise RoomError('invalid',
                        f'Memory content exceeds {MAX_CONTENT} characters')
    try:
        confidence = float(confidence)
    except (TypeError, ValueError) as exc:
        raise RoomError('invalid', 'Confidence must be a number') from exc
    confidence = max(MIN_CONFIDENCE, min(MAX_CONFIDENCE, confidence))
    return content, round(confidence, 3)


def _row(row) -> dict:
    item = dict(row)
    item['flagged'] = bool(item.get('flagged'))
    return item


def add_memory(store, agent_id: str, kind: str, content: str, *,
               source: str = '', confidence: float = 1.0) -> dict:
    """Create a memory in the agent's namespace (v1 + version history row)."""
    content, confidence = _validate(kind, content, confidence)
    with store.connection() as db:
        n = db.execute('SELECT COUNT(*) FROM agent_memories WHERE agent_id=?',
                       (agent_id,)).fetchone()[0]
        if n >= MAX_PER_AGENT:
            raise RoomError('limit_reached',
                            f'Memory namespace is full ({MAX_PER_AGENT} entries)')
        memory_id = str(uuid.uuid4())
        now = timestamp()
        db.execute(
            """INSERT INTO agent_memories
               (id,agent_id,kind,content,source,confidence,flagged,flag_reason,
                version,created_at,updated_at)
               VALUES (?,?,?,?,?,?,0,'',1,?,?)""",
            (memory_id, agent_id, kind, content, (source or '')[:300],
             confidence, now, now))
        db.execute(
            """INSERT INTO agent_memory_versions
               (memory_id,version,content,changed_at,change_note)
               VALUES (?,?,?,?,?)""",
            (memory_id, 1, content, now, 'created'))
    log.info('MEMORY | created | agent=%s | kind=%s', agent_id[:8], kind)
    return get_memory(store, memory_id)


def get_memory(store, memory_id: str) -> dict:
    with store.connection() as db:
        row = db.execute('SELECT * FROM agent_memories WHERE id=?',
                         (memory_id,)).fetchone()
    if not row:
        raise RoomError('not_found', 'Memory not found')
    return _row(row)


def list_memories(store, agent_id: str, kind: str | None = None,
                  query: str = '', include_flagged: bool = True,
                  limit: int = 100) -> list[dict]:
    """Search the agent's own namespace (ownership enforced by agent_id)."""
    limit = max(1, min(int(limit), 500))
    sql = 'SELECT * FROM agent_memories WHERE agent_id=?'
    params: list = [agent_id]
    if kind:
        if kind not in MEMORY_KINDS:
            raise RoomError('invalid', 'Unknown memory kind: ' + str(kind))
        sql += ' AND kind=?'
        params.append(kind)
    if query:
        sql += ' AND (content LIKE ? OR source LIKE ?)'
        params.extend([f'%{query}%', f'%{query}%'])
    if not include_flagged:
        sql += ' AND flagged=0'
    sql += ' ORDER BY updated_at DESC,id DESC LIMIT ?'
    params.append(limit)
    with store.connection() as db:
        return [_row(r) for r in db.execute(sql, params)]


def update_memory(store, memory_id: str, *, content: str | None = None,
                  source: str | None = None, confidence: float | None = None,
                  change_note: str = '') -> dict:
    """Update an entry; bumps version and appends to version history."""
    item = get_memory(store, memory_id)
    new_content = item['content'] if content is None else content
    new_source = item['source'] if source is None else source
    new_conf = item['confidence'] if confidence is None else confidence
    new_content, new_conf = _validate(item['kind'], new_content, new_conf)
    version = item['version'] + 1
    now = timestamp()
    with store.connection() as db:
        db.execute(
            """UPDATE agent_memories SET content=?,source=?,confidence=?,
               version=?,updated_at=? WHERE id=?""",
            (new_content, (new_source or '')[:300], new_conf, version, now,
             memory_id))
        db.execute(
            """INSERT INTO agent_memory_versions
               (memory_id,version,content,changed_at,change_note)
               VALUES (?,?,?,?,?)""",
            (memory_id, version, new_content, now, (change_note or '')[:300]))
    log.info('MEMORY | updated | id=%s | version=%d', memory_id[:8], version)
    return get_memory(store, memory_id)


def flag_memory(store, memory_id: str, reason: str) -> dict:
    """Mark an entry outdated/conflicting so it is not treated as fact."""
    get_memory(store, memory_id)  # 404 check
    reason = (reason or '').strip() or 'flagged for review'
    with store.connection() as db:
        db.execute(
            'UPDATE agent_memories SET flagged=1,flag_reason=?,updated_at=? '
            'WHERE id=?', (reason[:300], timestamp(), memory_id))
    log.warning('MEMORY | flagged | id=%s | reason=%s', memory_id[:8], reason[:60])
    return get_memory(store, memory_id)


def unflag_memory(store, memory_id: str) -> dict:
    get_memory(store, memory_id)
    with store.connection() as db:
        db.execute('UPDATE agent_memories SET flagged=0,flag_reason=?,updated_at=? '
                   'WHERE id=?', ('', timestamp(), memory_id))
    return get_memory(store, memory_id)


def memory_history(store, memory_id: str) -> list[dict]:
    get_memory(store, memory_id)
    with store.connection() as db:
        rows = db.execute(
            'SELECT version,content,changed_at,change_note FROM '
            'agent_memory_versions WHERE memory_id=? ORDER BY version',
            (memory_id,))
        return [dict(r) for r in rows]


def shared_memories(store, limit: int = 100) -> list[dict]:
    """Approved shared knowledge from every namespace (read-only view)."""
    limit = max(1, min(int(limit), 500))
    with store.connection() as db:
        rows = db.execute(
            """SELECT m.*,a.name AS owner_name FROM agent_memories m
               LEFT JOIN agents a ON a.id=m.agent_id
               WHERE m.kind='shared' AND m.flagged=0
               ORDER BY m.updated_at DESC LIMIT ?""", (limit,))
        return [_row(r) for r in rows]


def memory_summary(store, agent_id: str) -> dict[str, int]:
    with store.connection() as db:
        rows = db.execute(
            'SELECT kind,COUNT(*) AS n FROM agent_memories WHERE agent_id=? '
            'GROUP BY kind', (agent_id,)).fetchall()
        summary = {k: 0 for k in MEMORY_KINDS}
        for r in rows:
            summary[r['kind']] = r['n']
        flagged = db.execute(
            'SELECT COUNT(*) FROM agent_memories WHERE agent_id=? AND flagged=1',
            (agent_id,)).fetchone()[0]
        summary['flagged'] = flagged
        summary['total'] = sum(v for k, v in summary.items() if k != 'flagged')
        return summary
