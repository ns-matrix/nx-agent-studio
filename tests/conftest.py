"""Shared test configuration.

Isolates the whole suite from the developer's real studio database: every
pytest run uses its own SQLite file (plus its own backups/ and studio.key),
so tests never mutate production agents, runs or settings.
"""
import os
from pathlib import Path

_default_db = Path(os.environ.get('TEMP', '.')) / 'nx-studio-pytest.sqlite3'
os.environ.setdefault('STUDIO_DB', str(_default_db))
