"""Unit tests: versioned, additive, non-destructive migrations with backups."""
import sqlite3

from studio.core import Store
from studio.migrations import SCHEMA_VERSION, current_version, migrate_store

AGENT_COLUMNS = {'interests', 'system_instructions', 'llm_provider',
                 'llm_model', 'updated_at', 'is_active'}

NEW_TABLES = ('benchmark_schemas', 'benchmark_runs', 'benchmark_agent_runs',
              'execution_events', 'approvals', 'reports', 'studio_settings')


def test_fresh_store_is_at_current_version(tmp_path):
    store = Store(tmp_path / 'fresh.sqlite3')
    with store.connection() as db:
        assert current_version(db) == SCHEMA_VERSION
        cols = {r['name'] for r in db.execute('PRAGMA table_info(agents)')}
        for table in NEW_TABLES:
            db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()
    assert AGENT_COLUMNS <= cols


def test_legacy_database_migrates_with_backup_and_preserves_data(tmp_path):
    path = tmp_path / 'legacy.sqlite3'
    raw = sqlite3.connect(path)
    raw.executescript('''
        CREATE TABLE agents (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL,
            age INTEGER, occupation TEXT, hobbies TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '', knowledge TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE runs (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, instructions TEXT NOT NULL,
            status TEXT NOT NULL, created_at TEXT NOT NULL, completed_at TEXT
        );
    ''')
    raw.execute("INSERT INTO agents (id,name,role,created_at) "
                "VALUES ('a1','Legacy Agent','Student','2024-01-01T00:00:00+00:00')")
    raw.execute("INSERT INTO runs VALUES ('r1','Old run','do thing','completed',"
                "'2024-01-01T00:00:00+00:00','2024-01-01T00:01:00+00:00')")
    raw.commit()
    raw.close()

    store = Store(path)  # runs the versioned migration
    with store.connection() as db:
        assert current_version(db) == SCHEMA_VERSION
        assert db.execute("SELECT name FROM agents WHERE id='a1'").fetchone()[0] == 'Legacy Agent'
        assert db.execute("SELECT status FROM runs WHERE id='r1'").fetchone()[0] == 'completed'
        cols = {r['name'] for r in db.execute('PRAGMA table_info(agents)')}
        assert AGENT_COLUMNS <= cols

    backups = list((tmp_path / 'backups').glob('legacy-*.sqlite3'))
    assert backups, 'a pre-migration backup must exist next to the database'


def test_migration_is_idempotent(tmp_path):
    store = Store(tmp_path / 'idem.sqlite3')
    first = migrate_store(store)
    assert first['applied'] == []  # already current after Store init
    second = migrate_store(store)
    assert second == first
    with store.connection() as db:
        assert current_version(db) == SCHEMA_VERSION


def test_repeated_stores_do_not_duplicate_personas_or_lose_agents(tmp_path):
    from studio.personas import register_personas
    path = tmp_path / 'personas.sqlite3'
    store = Store(path)
    r1 = register_personas(store)
    r2 = register_personas(store)
    assert len(r1['created']) == 5
    assert r2['created'] == [] and len(r2['skipped']) == 5
    names = [a['name'] for a in store.agents()]
    assert len(names) == len(set(names)) == 5
