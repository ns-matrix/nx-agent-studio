"""Agent Room secrets manager — credentials NEVER enter memory or notebook.

Secrets are stored in a dedicated table, encrypted with the same Fernet key
file as the provider API key (``data/studio.key``). Values are never returned
by any API endpoint: callers only ever see key names + timestamps
(``has_value`` flags). Reads of the plaintext are server-side only and used
exclusively by tool execution paths that need them.
"""
from __future__ import annotations

import logging

from .config import SettingsManager
from .models import timestamp
from .room_errors import RoomError

log = logging.getLogger('NX.secrets')

MAX_KEY_LEN, MAX_VALUE_LEN = 100, 8000


def _crypto(store) -> SettingsManager:
    return SettingsManager(store)


def set_secret(store, agent_id: str, key: str, value: str) -> dict:
    key = (key or '').strip()
    value = value or ''
    if not key or len(key) > MAX_KEY_LEN:
        raise RoomError('invalid', 'Secret key is required (max 100 chars)')
    if len(value) > MAX_VALUE_LEN:
        raise RoomError('invalid', 'Secret value too large')
    token = _crypto(store).encrypt_secret(value)
    with store.connection() as db:
        db.execute(
            """INSERT INTO agent_secrets (agent_id,secret_key,ciphertext,updated_at)
               VALUES (?,?,?,?)
               ON CONFLICT(agent_id,secret_key) DO UPDATE SET
                 ciphertext=excluded.ciphertext, updated_at=excluded.updated_at""",
            (agent_id, key, token, timestamp()))
    log.info('SECRETS | stored | agent=%s | key=%s', agent_id[:8], key)
    return get_secret_meta(store, agent_id, key)


def get_secret_meta(store, agent_id: str, key: str) -> dict:
    with store.connection() as db:
        row = db.execute(
            'SELECT secret_key,updated_at FROM agent_secrets '
            'WHERE agent_id=? AND secret_key=?', (agent_id, key)).fetchone()
    if not row:
        raise RoomError('not_found', 'Secret not found')
    return {'secret_key': row['secret_key'], 'updated_at': row['updated_at'],
            'has_value': True}


def list_secrets(store, agent_id: str) -> list[dict]:
    """Metadata only — ciphertext and plaintext never leave this module."""
    with store.connection() as db:
        rows = db.execute(
            'SELECT secret_key,updated_at FROM agent_secrets WHERE agent_id=? '
            'ORDER BY secret_key', (agent_id,))
        return [{'secret_key': r['secret_key'], 'updated_at': r['updated_at'],
                 'has_value': True} for r in rows]


def reveal_secret(store, agent_id: str, key: str) -> str:
    """Server-side only: decrypt for tool execution. Never exposed via API."""
    with store.connection() as db:
        row = db.execute(
            'SELECT ciphertext FROM agent_secrets WHERE agent_id=? AND secret_key=?',
            (agent_id, key)).fetchone()
    if not row:
        raise RoomError('not_found', 'Secret not found')
    return _crypto(store).decrypt_secret(row['ciphertext'])


def delete_secret(store, agent_id: str, key: str) -> None:
    with store.connection() as db:
        cur = db.execute(
            'DELETE FROM agent_secrets WHERE agent_id=? AND secret_key=?',
            (agent_id, key))
        if not cur.rowcount:
            raise RoomError('not_found', 'Secret not found')
    log.info('SECRETS | deleted | agent=%s | key=%s', agent_id[:8], key)
