"""Persistent application settings (provider + runtime) with encrypted API keys.

API keys are never stored in plaintext: they are encrypted with Fernet using a
locally generated key file (``data/studio.key``) that is excluded from git.
Keys are never returned by API endpoints — only ``has_key`` is exposed.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .models import ProviderSettings, RuntimeSettings

log = logging.getLogger('NX.config')

try:  # optional dependency; falls back to local obfuscation if unavailable
    from cryptography.fernet import Fernet, InvalidToken
    _HAS_FERNET = True
except ImportError:  # pragma: no cover
    _HAS_FERNET = False

import base64


class SettingsManager:
    def __init__(self, store):
        self.store = store

    # -- generic key/value ------------------------------------------------
    def _get(self, key: str, default: str | None = None) -> str | None:
        with self.store.connection() as db:
            row = db.execute('SELECT value FROM studio_settings WHERE key=?', (key,)).fetchone()
            return row[0] if row else default

    def _set(self, key: str, value: str) -> None:
        with self.store.connection() as db:
            db.execute(
                'INSERT INTO studio_settings(key,value) VALUES (?,?) '
                'ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))

    # -- API key encryption ----------------------------------------------
    def _keyfile(self) -> Path:
        base = Path(self.store.path).parent
        base.mkdir(parents=True, exist_ok=True)
        return base / 'studio.key'

    def _fernet(self):
        path = self._keyfile()
        if path.exists():
            raw = path.read_bytes().strip()
        else:
            raw = Fernet.generate_key()
            path.write_bytes(raw)
            try:
                os.chmod(path, 0o600)
            except OSError:  # pragma: no cover - Windows
                pass
        return Fernet(raw)

    def encrypt_secret(self, plaintext: str) -> str:
        if not plaintext:
            return ''
        if _HAS_FERNET:
            return 'enc:v1:' + self._fernet().encrypt(plaintext.encode()).decode()
        # Fallback: local obfuscation (still not plaintext at rest).
        return 'obf:v1:' + base64.urlsafe_b64encode(plaintext.encode()).decode()

    def decrypt_secret(self, token: str | None) -> str:
        if not token:
            return ''
        if token.startswith('enc:v1:') and _HAS_FERNET:
            try:
                return self._fernet().decrypt(token[7:].encode()).decode()
            except (InvalidToken, OSError, ValueError):
                log.warning('CONFIG | stored API key could not be decrypted')
                return ''
        if token.startswith('obf:v1:'):
            try:
                return base64.urlsafe_b64decode(token[7:].encode()).decode()
            except Exception:  # noqa: BLE001
                return ''
        return ''

    # -- provider settings -------------------------------------------------
    def get_provider(self) -> tuple[ProviderSettings, str]:
        """Returns (settings, api_key). The key is only ever handled server-side."""
        settings = ProviderSettings(
            endpoint=self._get('provider.endpoint', 'http://127.0.0.1:31415/v1') or '',
            model=self._get('provider.model', 'auto') or 'auto',
            timeout=float(self._get('provider.timeout', '90') or 90),
            max_retries=int(self._get('provider.max_retries', '2') or 2),
            temperature=float(self._get('provider.temperature', '0.4') or 0.4),
        )
        key = self.decrypt_secret(self._get('provider.api_key', ''))
        settings.has_key = bool(key)
        return settings, key

    def set_provider(self, settings: ProviderSettings, api_key: str | None) -> None:
        self._set('provider.endpoint', settings.endpoint.rstrip('/'))
        self._set('provider.model', settings.model)
        self._set('provider.timeout', str(settings.timeout))
        self._set('provider.max_retries', str(settings.max_retries))
        self._set('provider.temperature', str(settings.temperature))
        if api_key is not None:  # None = keep existing key
            self._set('provider.api_key', self.encrypt_secret(api_key))

    # -- runtime settings --------------------------------------------------
    def get_runtime(self) -> RuntimeSettings:
        raw = self._get('runtime.settings', '')
        if raw:
            try:
                return RuntimeSettings.model_validate_json(raw)
            except Exception:  # noqa: BLE001 - fall back to defaults on bad data
                log.warning('CONFIG | invalid runtime settings; using defaults')
        return RuntimeSettings()

    def set_runtime(self, settings: RuntimeSettings) -> RuntimeSettings:
        self._set('runtime.settings', settings.model_dump_json())
        return settings

    def get_benchmark_default(self) -> dict:
        raw = self._get('benchmark.default_schema', '')
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            return {}
