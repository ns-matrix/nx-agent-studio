"""Non-destructive, versioned SQLite migrations with automatic backup.

Design rules:
- Every migration is additive (CREATE TABLE / ADD COLUMN). Nothing is dropped.
- A backup copy is taken before applying any migration that changes the schema.
- Progress is recorded in ``studio_settings.schema_version`` so restarts are cheap.
"""
from __future__ import annotations

import datetime as dt
import logging
import shutil
import sqlite3
from pathlib import Path
from typing import Callable

log = logging.getLogger('NX.migrations')

SCHEMA_VERSION = 4

_SETTINGS = """
CREATE TABLE IF NOT EXISTS studio_settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
)"""


def _add_column(db: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    cols = {r[1] for r in db.execute(f'PRAGMA table_info({table})')}
    if column not in cols:
        db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {decl}')


def _migration_v1(db: sqlite3.Connection) -> None:
    """Agent passports, benchmark persistence, execution events, approvals, reports."""
    # --- agent passport columns -------------------------------------------
    _add_column(db, 'agents', 'interests', "TEXT NOT NULL DEFAULT ''")
    _add_column(db, 'agents', 'system_instructions', "TEXT NOT NULL DEFAULT ''")
    _add_column(db, 'agents', 'llm_provider', "TEXT NOT NULL DEFAULT ''")
    _add_column(db, 'agents', 'llm_model', "TEXT NOT NULL DEFAULT ''")
    _add_column(db, 'agents', 'updated_at', 'TEXT')
    db.execute("UPDATE agents SET updated_at=created_at WHERE updated_at IS NULL")

    # --- benchmark definitions (imported or authored schemas) -------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS benchmark_schemas (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            instructions TEXT NOT NULL DEFAULT '',
            schema_json TEXT NOT NULL,
            builtin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""")

    # --- benchmark runs (one per started execution) -----------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS benchmark_runs (
            id TEXT PRIMARY KEY,
            benchmark_id TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'isolated',
            status TEXT NOT NULL DEFAULT 'queued',
            config_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT
        )""")

    # --- per-agent results inside a run -----------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS benchmark_agent_runs (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            answers_json TEXT NOT NULL DEFAULT '{}',
            validation_json TEXT NOT NULL DEFAULT '{}',
            verified INTEGER NOT NULL DEFAULT 0,
            sections_completed INTEGER NOT NULL DEFAULT 0,
            sections_total INTEGER NOT NULL DEFAULT 0,
            actions INTEGER NOT NULL DEFAULT 0,
            failed_actions INTEGER NOT NULL DEFAULT 0,
            recoveries INTEGER NOT NULL DEFAULT 0,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            llm_ms INTEGER NOT NULL DEFAULT 0,
            tokens INTEGER,
            error TEXT,
            error_class TEXT,
            report_json TEXT NOT NULL DEFAULT '{}',
            started_at TEXT,
            completed_at TEXT
        )""")

    # --- structured execution events --------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS execution_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            agent_id TEXT NOT NULL DEFAULT '',
            task_id TEXT,
            ts TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'task',
            action TEXT NOT NULL,
            target TEXT,
            status TEXT NOT NULL DEFAULT 'completed',
            duration_ms INTEGER NOT NULL DEFAULT 0,
            retry INTEGER NOT NULL DEFAULT 0,
            error_class TEXT,
            screenshot TEXT,
            summary TEXT NOT NULL DEFAULT ''
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS events_run_idx ON execution_events(run_id)")
    db.execute("CREATE INDEX IF NOT EXISTS bench_runs_status_idx ON benchmark_runs(status)")
    db.execute("CREATE INDEX IF NOT EXISTS bench_agent_runs_idx ON benchmark_agent_runs(run_id)")

    # --- approval records (genuine respondent workflow) -------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS approvals (
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'genuine_assist',
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            decided_at TEXT
        )""")

    # --- generated report metadata ----------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            format TEXT NOT NULL,
            path TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")


def _migration_v2(db: sqlite3.Connection) -> None:
    """Agent Room: identity, memory, notebook, skills, scopes, collaboration, audit."""
    # --- per-agent identity extension (room profile) -----------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_rooms (
            agent_id TEXT PRIMARY KEY REFERENCES agents(id),
            personality TEXT NOT NULL DEFAULT '',
            objective TEXT NOT NULL DEFAULT '',
            memory_namespace TEXT NOT NULL DEFAULT '',
            room_status TEXT NOT NULL DEFAULT 'idle',
            version INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )""")

    # --- memory system (7 kinds, versions, flags) -------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_memories (
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES agents(id),
            kind TEXT NOT NULL,
            content TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            confidence REAL NOT NULL DEFAULT 1.0,
            flagged INTEGER NOT NULL DEFAULT 0,
            flag_reason TEXT NOT NULL DEFAULT '',
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS mem_agent_idx ON agent_memories(agent_id,kind)")

    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_memory_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            content TEXT NOT NULL,
            changed_at TEXT NOT NULL,
            change_note TEXT NOT NULL DEFAULT ''
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS memver_idx ON agent_memory_versions(memory_id)")

    # --- personal notebook (10 sections) ----------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_notebook_entries (
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES agents(id),
            section TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            visibility TEXT NOT NULL DEFAULT 'private',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS note_agent_idx ON agent_notebook_entries(agent_id,section)")

    # --- skill registry (defaults + learned, versioned) --------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_skill_registry (
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES agents(id),
            skill_key TEXT NOT NULL,
            name TEXT NOT NULL,
            version TEXT NOT NULL DEFAULT '1.0.0',
            skill_type TEXT NOT NULL DEFAULT 'default',
            description TEXT NOT NULL DEFAULT '',
            required_permissions TEXT NOT NULL DEFAULT '[]',
            input_schema TEXT NOT NULL DEFAULT '{}',
            output_schema TEXT NOT NULL DEFAULT '{}',
            steps TEXT NOT NULL DEFAULT '[]',
            timeout_s INTEGER NOT NULL DEFAULT 60,
            status TEXT NOT NULL DEFAULT 'active',
            visibility TEXT NOT NULL DEFAULT 'private',
            created_by TEXT NOT NULL DEFAULT '',
            validation_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS skill_registry_idx
                  ON agent_skill_registry(agent_id,skill_key,version)""")

    # --- granular permission scopes (admin-managed; agents never self-elevate)
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_scopes (
            agent_id TEXT NOT NULL REFERENCES agents(id),
            scope TEXT NOT NULL,
            granted INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(agent_id,scope)
        )""")

    # --- secrets kept separate from ordinary memory ------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_secrets (
            agent_id TEXT NOT NULL REFERENCES agents(id),
            secret_key TEXT NOT NULL,
            ciphertext TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(agent_id,secret_key)
        )""")

    # --- shared knowledge repository (approval workflow) -------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS shared_knowledge (
            id TEXT PRIMARY KEY,
            author_agent_id TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'finding',
            status TEXT NOT NULL DEFAULT 'pending',
            decided_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            decided_at TEXT
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_status_idx ON shared_knowledge(status)")

    # --- agent-to-agent messages / task delegation -------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_messages (
            id TEXT PRIMARY KEY,
            from_agent_id TEXT NOT NULL,
            to_agent_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'message',
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS msg_to_idx ON agent_messages(to_agent_id,status)")

    # --- audit log ---------------------------------------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            agent_id TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT 'system',
            action TEXT NOT NULL,
            target TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'ok',
            detail TEXT NOT NULL DEFAULT ''
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS audit_agent_idx ON agent_audit(agent_id,id)")

    # --- authorized external forms (arena registry) ------------------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS authorized_forms (
            url TEXT PRIMARY KEY,
            label TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )""")


def _migration_v3(db: sqlite3.Connection) -> None:
    """Team tasks: multiple agents collaborate on one task (assignments +
    honest per-agent contributions), plus scheduler bookkeeping."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS team_tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            objective TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            created_by TEXT NOT NULL DEFAULT 'human',
            auto_work INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS team_status_idx ON team_tasks(status)")

    db.execute("""
        CREATE TABLE IF NOT EXISTS team_task_assignments (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES team_tasks(id),
            agent_id TEXT NOT NULL REFERENCES agents(id),
            status TEXT NOT NULL DEFAULT 'pending',
            contribution TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            started_at TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(task_id, agent_id)
        )""")
    db.execute("""CREATE INDEX IF NOT EXISTS tta_agent_idx
                  ON team_task_assignments(agent_id,status)""")
    db.execute("""CREATE INDEX IF NOT EXISTS tta_task_idx
                  ON team_task_assignments(task_id,status)""")

    # Scheduler state: which agent last did autonomous work (fair rotation).
    db.execute("""
        CREATE TABLE IF NOT EXISTS auto_work_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'learn',
            detail TEXT NOT NULL DEFAULT ''
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS awl_agent_idx ON auto_work_log(agent_id,id)")


def _migration_v4(db: sqlite3.Connection) -> None:
    """V7: iterative tool-enabled executions with per-step audit and
    shared task context (extract once, distribute to many agents)."""
    # --- one row per agent execution (objective-based statuses) -----------
    db.execute("""
        CREATE TABLE IF NOT EXISTS agent_executions (
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES agents(id),
            title TEXT NOT NULL DEFAULT '',
            objective TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            source_url TEXT NOT NULL DEFAULT '',
            shared_context_id TEXT,
            protocol TEXT NOT NULL DEFAULT '',
            iterations INTEGER NOT NULL DEFAULT 0,
            max_iterations INTEGER NOT NULL DEFAULT 8,
            max_tokens INTEGER NOT NULL DEFAULT 100000,
            timeout_s INTEGER NOT NULL DEFAULT 300,
            verification_json TEXT NOT NULL DEFAULT '{}',
            share_context INTEGER NOT NULL DEFAULT 1,
            tokens INTEGER NOT NULL DEFAULT 0,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            verified INTEGER NOT NULL DEFAULT 0,
            result TEXT NOT NULL DEFAULT '',
            evidence_json TEXT NOT NULL DEFAULT '[]',
            error TEXT NOT NULL DEFAULT '',
            error_kind TEXT NOT NULL DEFAULT '',
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL
        )""")
    db.execute("""CREATE INDEX IF NOT EXISTS exec_agent_idx
                  ON agent_executions(agent_id, status)""")
    db.execute("""CREATE INDEX IF NOT EXISTS exec_status_idx
                  ON agent_executions(status, created_at)""")

    # --- per-step audit: tool calls, observations, durations --------------
    db.execute("""
        CREATE TABLE IF NOT EXISTS execution_steps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            execution_id TEXT NOT NULL REFERENCES agent_executions(id),
            seq INTEGER NOT NULL,
            phase TEXT NOT NULL DEFAULT 'plan',
            tool TEXT NOT NULL DEFAULT '',
            tool_args_json TEXT NOT NULL DEFAULT '{}',
            observation_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'ok',
            duration_ms INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )""")
    db.execute("""CREATE INDEX IF NOT EXISTS steps_exec_idx
                  ON execution_steps(execution_id, seq)""")

    # --- shared context: common source extracted once, reused by agents ---
    db.execute("""
        CREATE TABLE IF NOT EXISTS shared_context (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL DEFAULT 'page',
            source_url TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}',
            extraction_count INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS sctx_url_idx ON shared_context(source_url)")


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _migration_v1, 2: _migration_v2, 3: _migration_v3, 4: _migration_v4}


def current_version(db: sqlite3.Connection) -> int:
    db.execute(_SETTINGS)
    row = db.execute("SELECT value FROM studio_settings WHERE key='schema_version'").fetchone()
    try:
        return int(row[0]) if row else 0
    except (TypeError, ValueError):
        return 0


def backup_database(path: str | Path) -> Path | None:
    """Copy the SQLite file (plus WAL) to data/backups before migrating."""
    src = Path(path)
    if not src.exists() or src.stat().st_size == 0:
        return None
    backup_dir = src.parent / 'backups'
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
    dst = backup_dir / f'{src.stem}-{stamp}{src.suffix}'
    n = 1
    while dst.exists():
        dst = backup_dir / f'{src.stem}-{stamp}-{n}{src.suffix}'
        n += 1
    shutil.copy2(src, dst)
    _prune(backup_dir, keep=20)
    return dst


def _prune(directory: Path, keep: int) -> None:
    backups = sorted(directory.glob('*.sqlite3'), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def migrate(db: sqlite3.Connection, path: str | Path | None = None) -> dict:
    """Apply pending migrations. Returns {'from':v,'to':v,'applied':[...],'backup':path}."""
    version = current_version(db)
    pending = sorted(v for v in MIGRATIONS if v > version)
    if not pending:
        return {'from': version, 'to': version, 'applied': [], 'backup': None}
    backup = None
    if path is not None:
        backup = backup_database(path)
        if backup:
            log.info('MIGRATION | backup created | %s', backup.name)
    applied: list[int] = []
    for v in pending:
        MIGRATIONS[v](db)
        applied.append(v)
        db.execute(
            "INSERT INTO studio_settings(key,value) VALUES ('schema_version',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(v),))
        log.info('MIGRATION | applied | version=%d', v)
    return {'from': version, 'to': applied[-1], 'applied': applied,
            'backup': str(backup) if backup else None}


def migrate_store(store) -> dict:
    """Migrate a :class:`studio.core.Store`, backing up its file first."""
    with store.connection() as db:
        return migrate(db, store.path)
