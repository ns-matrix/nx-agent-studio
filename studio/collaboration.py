"""Agent Room collaboration — shared knowledge repository + messaging.

Agents keep their own identities and private namespaces; collaboration happens
through two controlled channels:

1. Shared knowledge repository — entries are PENDING until an administrator
   (or a designated reviewer) approves them; only APPROVED entries are
   readable by other agents. Individual agents can never approve their own
   publication into the shared layer.
2. Agent-to-agent messages / task delegation — messages are addressed to a
   specific agent, carry a kind (message | delegation), and move through
   pending -> accepted/declined -> completed.

Data isolation is preserved: reading another agent's memory/notebook always
requires an explicit scope check at the call site.
"""
from __future__ import annotations

import logging
import uuid

from .audit_engine import record as audit
from .models import timestamp
from .room_errors import RoomError

log = logging.getLogger('NX.collab')

MAX_TITLE, MAX_CONTENT = 200, 8000
KNOWLEDGE_KINDS = ('finding', 'procedure', 'report', 'reference')
MESSAGE_KINDS = ('message', 'delegation')


def _require_agent(store, agent_id: str) -> dict:
    agent = store.get_agent(agent_id)
    if not agent:
        raise RoomError('not_found', 'Agent not found: ' + str(agent_id)[:40])
    return agent


# --------------------------------------------------------------------------- #
# Shared knowledge repository (approval workflow)
# --------------------------------------------------------------------------- #
def propose_knowledge(store, author_agent_id: str, title: str, content: str,
                      kind: str = 'finding') -> dict:
    _require_agent(store, author_agent_id)
    title = (title or '').strip()[:MAX_TITLE]
    content = (content or '').strip()
    if not title or not content:
        raise RoomError('invalid', 'title and content are required')
    if len(content) > MAX_CONTENT:
        raise RoomError('invalid', f'content exceeds {MAX_CONTENT} characters')
    if kind not in KNOWLEDGE_KINDS:
        raise RoomError('invalid', 'Unknown knowledge kind: ' + str(kind))
    entry_id = str(uuid.uuid4())
    with store.connection() as db:
        db.execute(
            """INSERT INTO shared_knowledge
               (id,author_agent_id,title,content,kind,status,created_at)
               VALUES (?,?,?,?,?,'pending',?)""",
            (entry_id, author_agent_id, title, content, kind, timestamp()))
    audit(store, author_agent_id, 'knowledge.propose', target=entry_id,
          status='pending', detail=title)
    log.info('COLLAB | knowledge proposed | agent=%s | id=%s',
             author_agent_id[:8], entry_id[:8])
    return get_knowledge(store, entry_id)


def get_knowledge(store, entry_id: str) -> dict:
    with store.connection() as db:
        row = db.execute('SELECT * FROM shared_knowledge WHERE id=?',
                         (entry_id,)).fetchone()
    if not row:
        raise RoomError('not_found', 'Knowledge entry not found')
    return dict(row)


def list_knowledge(store, status: str | None = 'approved',
                   kind: str | None = None) -> list[dict]:
    """Default view: only APPROVED entries (what other agents may read)."""
    sql = 'SELECT * FROM shared_knowledge WHERE 1=1'
    params: list = []
    if status:
        if status not in ('pending', 'approved', 'rejected'):
            raise RoomError('invalid', 'Unknown status: ' + str(status))
        sql += ' AND status=?'
        params.append(status)
    if kind:
        if kind not in KNOWLEDGE_KINDS:
            raise RoomError('invalid', 'Unknown knowledge kind: ' + str(kind))
        sql += ' AND kind=?'
        params.append(kind)
    sql += ' ORDER BY created_at DESC LIMIT 300'
    with store.connection() as db:
        return [dict(r) for r in db.execute(sql, params)]


def decide_knowledge(store, entry_id: str, approve: bool,
                     decided_by: str = 'admin') -> dict:
    """Approval workflow. The DECISION actor must never be the author
    (an agent cannot approve its own publication into shared knowledge)."""
    item = get_knowledge(store, entry_id)
    if item['status'] != 'pending':
        raise RoomError('conflict',
                        f"Entry already {item['status']}; create a new proposal")
    if decided_by == item['author_agent_id']:
        raise RoomError('forbidden',
                        'An agent cannot approve its own shared-knowledge '
                        'publication; an administrator must decide')
    status = 'approved' if approve else 'rejected'
    with store.connection() as db:
        db.execute(
            'UPDATE shared_knowledge SET status=?,decided_by=?,decided_at=? '
            'WHERE id=?', (status, decided_by, timestamp(), entry_id))
    audit(store, item['author_agent_id'], 'knowledge.decision',
          target=entry_id, status=status,
          detail=f'decided_by={decided_by}', actor=decided_by)
    log.info('COLLAB | knowledge %s | id=%s | by=%s', status, entry_id[:8],
             decided_by)
    return get_knowledge(store, entry_id)


# --------------------------------------------------------------------------- #
# Agent-to-agent messages / task delegation
# --------------------------------------------------------------------------- #
def send_message(store, from_agent_id: str, to_agent_id: str, subject: str,
                 body: str, kind: str = 'message') -> dict:
    _require_agent(store, from_agent_id)
    _require_agent(store, to_agent_id)
    if kind not in MESSAGE_KINDS:
        raise RoomError('invalid', 'kind must be message or delegation')
    subject = (subject or '').strip()[:MAX_TITLE]
    body = (body or '').strip()
    if not subject or not body:
        raise RoomError('invalid', 'subject and body are required')
    if len(body) > MAX_CONTENT:
        raise RoomError('invalid', f'body exceeds {MAX_CONTENT} characters')
    msg_id = str(uuid.uuid4())
    now = timestamp()
    with store.connection() as db:
        db.execute(
            """INSERT INTO agent_messages
               (id,from_agent_id,to_agent_id,kind,subject,body,status,
                created_at,updated_at)
               VALUES (?,?,?,?,?,?,'pending',?,?)""",
            (msg_id, from_agent_id, to_agent_id, kind, subject, body,
             now, now))
    audit(store, from_agent_id, 'message.send', target=msg_id, status='pending',
          detail=f'to={to_agent_id[:8]} kind={kind}')
    log.info('COLLAB | message sent | from=%s | to=%s | kind=%s',
             from_agent_id[:8], to_agent_id[:8], kind)
    return get_message(store, msg_id)


def get_message(store, message_id: str) -> dict:
    with store.connection() as db:
        row = db.execute('SELECT * FROM agent_messages WHERE id=?',
                         (message_id,)).fetchone()
    if not row:
        raise RoomError('not_found', 'Message not found')
    return dict(row)


def list_messages(store, agent_id: str, direction: str = 'inbox',
                  status: str | None = None) -> list[dict]:
    """direction: inbox (to me) | outbox (from me) | both."""
    if direction == 'inbox':
        sql, params = 'SELECT * FROM agent_messages WHERE to_agent_id=?', [agent_id]
    elif direction == 'outbox':
        sql, params = 'SELECT * FROM agent_messages WHERE from_agent_id=?', [agent_id]
    elif direction == 'both':
        sql = ('SELECT * FROM agent_messages WHERE to_agent_id=? '
               'OR from_agent_id=?')
        params = [agent_id, agent_id]
    else:
        raise RoomError('invalid', 'direction must be inbox, outbox or both')
    if status:
        sql += ' AND status=?'
        params.append(status)
    sql += ' ORDER BY created_at DESC LIMIT 300'
    with store.connection() as db:
        return [dict(r) for r in db.execute(sql, params)]


def update_message_status(store, message_id: str, status: str) -> dict:
    allowed = ('pending', 'accepted', 'declined', 'completed')
    if status not in allowed:
        raise RoomError('invalid', 'status must be one of ' + ', '.join(allowed))
    item = get_message(store, message_id)
    with store.connection() as db:
        db.execute('UPDATE agent_messages SET status=?,updated_at=? WHERE id=?',
                   (status, timestamp(), message_id))
    audit(store, item['to_agent_id'], 'message.status', target=message_id,
          status=status)
    return get_message(store, message_id)


def collab_summary(store, agent_id: str) -> dict:
    return {
        'messages_in': len(list_messages(store, agent_id, 'inbox')),
        'messages_out': len(list_messages(store, agent_id, 'outbox')),
        'knowledge_mine': len([
            k for k in list_knowledge(store, status=None)
            if k['author_agent_id'] == agent_id]),
        'knowledge_approved': len(list_knowledge(store, 'approved')),
        'knowledge_pending': len(list_knowledge(store, 'pending')),
    }
