"""Agent Room audit log.

Every sensitive Agent Room operation (permission change, skill lifecycle,
knowledge decision, external submission attempt, identity change) is recorded
with actor, action, target, status and a bounded detail string. The log is
append-only and readable through the dashboard.
"""
from __future__ import annotations

import logging

from .models import timestamp

log = logging.getLogger('NX.audit')

MAX_DETAIL = 1200


def record(store, agent_id: str, action: str, *, target: str = '',
           status: str = 'ok', detail: str = '', actor: str = 'agent') -> dict:
    """Append one audit entry. Never raises: audit failures must not break flows."""
    try:
        with store.connection() as db:
            cur = db.execute(
                """INSERT INTO agent_audit (ts,agent_id,actor,action,target,status,detail)
                   VALUES (?,?,?,?,?,?,?)""",
                (timestamp(), agent_id or '', actor, action, target or '',
                 status, (detail or '')[:MAX_DETAIL]))
            row_id = cur.lastrowid
        log.info('AUDIT | %s | agent=%s | target=%s | status=%s',
                 action, (agent_id or '-')[:8], (target or '-')[:40], status)
        return {'id': row_id, 'action': action, 'status': status}
    except Exception as exc:  # noqa: BLE001 - audit must never break the flow
        log.warning('AUDIT | write failed | %s', type(exc).__name__)
        return {'id': None, 'action': action, 'status': 'audit_failed'}


def list_audit(store, agent_id: str | None = None, limit: int = 100) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    with store.connection() as db:
        if agent_id:
            rows = db.execute(
                """SELECT * FROM agent_audit WHERE agent_id=?
                   ORDER BY id DESC LIMIT ?""", (agent_id, limit))
        else:
            rows = db.execute(
                'SELECT * FROM agent_audit ORDER BY id DESC LIMIT ?', (limit,))
        return [dict(r) for r in rows]
