"""Structured execution events: persistence, CMD-style logs, live polling.

Every event carries run/agent/task identity, execution mode, action, target,
status, duration, retry count, error class and an optional screenshot path.
Sensitive answer values are never written into event summaries by default.
"""
from __future__ import annotations

import logging

from .models import ExecutionEvent, ExecutionMode, timestamp

log = logging.getLogger('NX.events')


class EventRecorder:
    def __init__(self, store):
        self.store = store

    def emit(self, event: ExecutionEvent) -> ExecutionEvent:
        with self.store.connection() as db:
            cur = db.execute(
                """INSERT INTO execution_events
                   (run_id,agent_id,task_id,ts,mode,action,target,status,
                    duration_ms,retry,error_class,screenshot,summary)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event.run_id, event.agent_id, event.task_id, event.ts, event.mode,
                 event.action, event.target, event.status, event.duration_ms,
                 event.retry, event.error_class, event.screenshot, event.summary[:1200]))
            event.id = cur.lastrowid
        level = logging.WARNING if event.status in ('failed', 'error') else logging.INFO
        log.log(level, '%s | %s', event.mode.upper(), event.cmd_line())
        return event

    def record(self, run_id: str, action: str, *, agent_id: str = '',
               mode: ExecutionMode = 'task', status: str = 'completed',
               target: str | None = None, summary: str = '', duration_ms: int = 0,
               retry: int = 0, error_class: str | None = None,
               screenshot: str | None = None, task_id: str | None = None) -> ExecutionEvent:
        event = ExecutionEvent(run_id=run_id, agent_id=agent_id, task_id=task_id,
                               mode=mode, action=action, target=target, status=status,
                               summary=summary, duration_ms=duration_ms, retry=retry,
                               error_class=error_class, screenshot=screenshot)
        return self.emit(event)

    def for_run(self, run_id: str, after: int = 0, limit: int = 500) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute(
                """SELECT * FROM execution_events WHERE run_id=? AND id>?
                   ORDER BY id LIMIT ?""", (run_id, after, limit)).fetchall()
        return [dict(r) for r in rows]

    def tail(self, run_id: str, limit: int = 40) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute(
                """SELECT * FROM (SELECT * FROM execution_events WHERE run_id=?
                   ORDER BY id DESC LIMIT ?) ORDER BY id""", (run_id, limit)).fetchall()
        return [dict(r) for r in rows]
