# Database Migrations

NX Studio uses **non-destructive, versioned migrations**. The schema version is stored in
the `studio_settings` table under the key `schema_version` (current: **4**).

## History

| Version | Adds |
|---------|------|
| 1 | benchmark persistence, execution events, approvals, reports |
| 2 | Agent Room: identity, memory (7 kinds + versions), notebook, skills, scopes, secrets, knowledge, messages, audit (11 tables) |
| 3 | wave 2: team tasks + assignments, scheduler settings |
| 4 | V7: `agent_executions` (statuses, budgets, verification, shared-context link, cancel flag), `execution_steps` (per-step tool audit), `shared_context` (extract once → distribute) |

Every version is additive and auto-backs up the database first; nothing is ever dropped.

## Rules

1. **Never destructive.** Migrations only add tables/columns/indexes or relax
   constraints. No drops, no rewrites of existing rows.
2. **Versioned.** Each migration has an explicit version number and is applied in order.
3. **Backed up.** Before applying anything, `migrations.py` copies the database to
   `<dbdir>/backups/studio-v<from-version>-<timestamp>.sqlite3`. If migration fails, the
   original file is left untouched (the copy is the rollback path).
4. **Idempotent.** Re-running migrations on an up-to-date database is a no-op.
5. **Preserving data.** Existing agents, runs, events and settings are never deleted.
   Deletions in the product are soft (archive) only.

## Flow

```
app start / update.bat
  → migrations.ensure(db)
      → read schema_version from studio_settings (default 0)
      → if version == SCHEMA_VERSION: return
      → backup current file to <dbdir>/backups/
      → apply migrations version+1 … SCHEMA_VERSION inside one transaction
      → write new schema_version
```

## Creating a new migration (V6+)

1. Bump `SCHEMA_VERSION` in `studio/migrations.py`.
2. Add a function `migrate_vN(conn)` that only adds/relaxes — no destructive SQL.
3. Register it in the ordered migration list.
4. Add a test in `tests/test_unit_migrations.py` proving:
   - a v(N-1) database upgrades to vN without losing rows,
   - the backup file exists and is a valid SQLite file,
   - running twice is a no-op.
5. `update.bat` performs a **pre-update backup** of the live DB before pulling code, so an
   update can always be rolled back by restoring a file from `<dbdir>/backups/`.

## Backups

| Trigger | Location |
|---------|----------|
| Pre-migration (automatic) | `data/backups/studio-v<from>-<timestamp>.sqlite3` |
| Pre-update (`update.bat`) | `data/backups/pre-update-<timestamp>.sqlite3` |
| Manual | copy `data/studio.sqlite3` while the server is stopped |

Restore = stop the server, replace `data/studio.sqlite3` with the backup file, start.
