"""Auto-work scheduler — agents are active from program start.

When the studio starts, every active agent is (re)provisioned and marked
``idle`` (ready). A background worker then keeps the ecosystem alive:

- stale ``working``/``learning`` rooms from a previous process are reset to
  ``idle`` (crash recovery), and half-finished team assignments are resumed;
- on every tick one idle agent (least recently worked — fair rotation) runs a
  learning cycle from its own identity: retrieve memory -> plan -> validate
  permissions -> execute locally -> evaluate -> record in notebook + memory;
- work is recorded in ``auto_work_log`` + the audit log, so the digital board
  shows exactly what each agent has been doing.

Honesty rules:
- cycles are **local and deterministic** (no LLM calls, no external side
  effects) and are labeled ``auto.local`` in the audit log;
- the worker never touches permissions, never elevates anyone, and never
  overrides a human or team-task driven status;
- it can be disabled at any time (toggle or ``STUDIO_AUTO_WORK=0``) and every
  failure is caught, logged and rotated past — a broken agent never stalls
  the ecosystem.
"""
from __future__ import annotations

import logging
import os
import threading
import time

from . import learning_engine, memory_engine, room_engine
from .audit_engine import record as audit
from .models import timestamp
from .room_errors import RoomError

log = logging.getLogger('NX.scheduler')

DEFAULT_INTERVAL_S = 60
MAX_PER_TICK = 1
LOG_KEEP = 1000

#: Rotating objectives for autonomous learning (local, deterministic).
OBJECTIVES: tuple[str, ...] = (
    'Consolidate your recent memories into reusable lessons',
    'Review your notebook mistake log and write one reflection',
    'Scan shared knowledge relevant to your role and summarize it',
    'Practice your role workflow end to end in a local dry run',
    'Plan how you would assist a teammate on a form QA task',
    'Identify one skill you could propose from recent experience',
)


def _env_enabled() -> bool:
    return os.getenv('STUDIO_AUTO_WORK', '1').strip().lower() not in (
        '0', 'false', 'no', 'off')


class AutoWorker:
    """Keeps agents active: fair-rotation learning ticks + crash recovery."""

    def __init__(self, store, interval_s: int = DEFAULT_INTERVAL_S,
                 max_per_tick: int = MAX_PER_TICK):
        self.store = store
        self.interval_s = max(5, int(interval_s))
        self.max_per_tick = max(1, int(max_per_tick))
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._enabled = False
        self._tick_count = 0
        self._worked_total = 0
        self._last_tick_at: str | None = None
        self._last_result: dict = {}
        self._rotation: dict[str, int] = {}

    # -- lifecycle --------------------------------------------------------
    def start(self) -> dict:
        """Recover stale state, then run the worker loop in a daemon thread."""
        with self._lock:
            self._recover_stale_state()
            self._enabled = _env_enabled()
            if self._thread is not None and self._thread.is_alive():
                return self.status()
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop,
                                            name='auto-worker', daemon=True)
            self._thread.start()
        log.info('SCHEDULER | started | interval=%ds | enabled=%s',
                 self.interval_s, self._enabled)
        return self.status()

    def stop(self, join_s: float = 3.0) -> dict:
        with self._lock:
            self._stop.set()
            thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=join_s)
        log.info('SCHEDULER | stopped')
        return self.status()

    def set_enabled(self, on: bool) -> dict:
        """Human toggle: enable/disable autonomous work (keeps the thread)."""
        with self._lock:
            self._enabled = bool(on) and _env_enabled()
            if self._enabled and (self._thread is None
                                  or not self._thread.is_alive()):
                self._stop.clear()
                self._thread = threading.Thread(target=self._loop,
                                                name='auto-worker', daemon=True)
                self._thread.start()
        audit(self.store, 'human', 'scheduler.toggle',
              actor='human', status='on' if on else 'off')
        log.info('SCHEDULER | toggle | enabled=%s', on)
        return self.status()

    def status(self) -> dict:
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            return {
                'enabled': self._enabled,
                'running': running,
                'interval_s': self.interval_s,
                'tick_count': self._tick_count,
                'worked_total': self._worked_total,
                'last_tick_at': self._last_tick_at,
                'last_result': self._last_result,
                'env_default': _env_enabled(),
                'mode': 'local_deterministic',
                'note': 'Autonomous work is local learning only — no LLM '
                        'calls, no external side effects, no permission '
                        'changes. Toggle any time.',
            }

    # -- crash recovery ---------------------------------------------------
    def _recover_stale_state(self) -> dict:
        """Reset statuses left behind by a previous process."""
        recovered = {'rooms': 0, 'assignments': 0}
        with self.store.connection() as db:
            cur = db.execute(
                """UPDATE agent_rooms SET room_status='idle',updated_at=?
                   WHERE room_status IN ('working','learning')""",
                (timestamp(),))
            recovered['rooms'] = cur.rowcount
            cur = db.execute(
                """UPDATE team_task_assignments SET status='accepted',
                          updated_at=?
                   WHERE status='working'""",
                (timestamp(),))
            recovered['assignments'] = cur.rowcount
            # keep the log bounded
            total = db.execute('SELECT COUNT(*) FROM auto_work_log').fetchone()[0]
            if total > LOG_KEEP:
                db.execute(
                    """DELETE FROM auto_work_log WHERE id IN (
                       SELECT id FROM auto_work_log ORDER BY id DESC
                       LIMIT -1 OFFSET ?)""", (LOG_KEEP,))
        if recovered['rooms'] or recovered['assignments']:
            log.info('SCHEDULER | recovered stale state | rooms=%d | assignments=%d',
                     recovered['rooms'], recovered['assignments'])
        return recovered

    # -- one tick ---------------------------------------------------------
    def _pick_agents(self) -> list[str]:
        """Idle agents, least recently worked first (fair rotation)."""
        last_work: dict[str, str] = {}
        with self.store.connection() as db:
            for row in db.execute(
                    'SELECT agent_id,MAX(ts) AS ts FROM auto_work_log '
                    'GROUP BY agent_id'):
                last_work[row['agent_id']] = row['ts'] or ''
        idle = []
        for agent in self.store.agents():
            if not agent.get('is_active', 1):
                continue
            try:
                room = room_engine.get_room(self.store, agent['id'])
            except RoomError:
                continue
            if room['room_status'] == 'idle':
                idle.append(agent['id'])
        idle.sort(key=lambda a: last_work.get(a, ''))
        return idle

    def tick(self) -> dict:
        """Run one autonomous pass (deterministic; callable from tests)."""
        result = {'worked': [], 'skipped': [], 'ts': timestamp()}
        try:
            for agent_id in self._pick_agents()[:self.max_per_tick]:
                try:
                    room_engine.set_status(self.store, agent_id, 'working')
                    n = (self._rotation.get(agent_id, 0)) % len(OBJECTIVES)
                    self._rotation[agent_id] = n + 1
                    objective = OBJECTIVES[n]
                    report = learning_engine.run_cycle(
                        self.store, agent_id, objective)
                    room_engine.set_status(self.store, agent_id, 'idle')
                    with self.store.connection() as db:
                        db.execute(
                            'INSERT INTO auto_work_log (ts,agent_id,kind,detail) '
                            "VALUES (?,?,'learn',?)",
                            (timestamp(), agent_id,
                             f"{report['status']} :: {objective}"))
                    audit(self.store, agent_id, 'auto.work', actor='scheduler',
                          status=report['status'],
                          detail=f'local learning :: {objective}')
                    result['worked'].append(
                        {'agent_id': agent_id, 'status': report['status'],
                         'objective': objective})
                    self._worked_total += 1
                except RoomError as exc:
                    # Never stall the ecosystem: record and rotate past.
                    with self.store.connection() as db:
                        db.execute(
                            'INSERT INTO auto_work_log (ts,agent_id,kind,detail) '
                            "VALUES (?,?,'skip',?)",
                            (timestamp(), agent_id, str(exc)[:200]))
                    result['skipped'].append({'agent_id': agent_id,
                                              'reason': str(exc)[:200]})
                    try:
                        room_engine.set_status(self.store, agent_id, 'idle')
                    except RoomError:
                        pass
        finally:
            with self._lock:
                self._tick_count += 1
                self._last_tick_at = result['ts']
                self._last_result = result
        return result

    # -- loop -------------------------------------------------------------
    def _loop(self) -> None:
        # Immediate first pass: agents are active as soon as the program starts.
        if self._enabled:
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                log.warning('SCHEDULER | first tick failed | %s',
                            type(exc).__name__)
        while not self._stop.wait(self.interval_s):
            if not self._enabled:
                continue
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                log.warning('SCHEDULER | tick failed | %s', type(exc).__name__)


#: Process-wide worker (started by app.py).
worker: AutoWorker | None = None


def get_worker(store) -> AutoWorker:
    global worker
    if worker is None:
        worker = AutoWorker(store)
    return worker
