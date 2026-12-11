"""OpenAI-compatible LLM provider manager with reliability handling.

Features: configurable endpoint/key/model, model discovery, connection test,
bounded retries with backoff for recoverable failures (429 / 5xx / timeout /
connection), HTTP error classification, structured JSON extraction with
validation, token usage tracking and latency measurement.

API keys are never logged, never returned by the API and never placed in
report payloads.
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
from typing import Any

import httpx

from .config import SettingsManager
from .models import ProviderSettings

log = logging.getLogger('NX.llm')


class LLMError(RuntimeError):
    """Classified LLM failure. ``kind`` drives retry and reporting policy."""

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind          # auth | rate_limit | server | timeout | connection |
                                  # invalid_json | empty | http | unavailable
        self.status = status

    @property
    def retryable(self) -> bool:
        return self.kind in ('rate_limit', 'server', 'timeout', 'connection')


def classify_status(code: int) -> str:
    if code in (401, 403):
        return 'auth'
    if code == 429:
        return 'rate_limit'
    if 500 <= code < 600:
        return 'server'
    return 'http'


class ChatResult:
    __slots__ = ('content', 'latency_ms', 'usage', 'model')

    def __init__(self, content: str, latency_ms: int, usage: dict | None, model: str):
        self.content = content
        self.latency_ms = latency_ms
        self.usage = usage or {}
        self.model = model

    @property
    def tokens(self) -> int | None:
        total = self.usage.get('total_tokens')
        return int(total) if total else None


def extract_json(text: str) -> dict[str, Any]:
    """Parse a JSON object out of an LLM response (tolerates code fences/prose)."""
    if not isinstance(text, str) or not text.strip():
        raise LLMError('invalid_json', 'LLM returned empty output')
    candidate = text.strip()
    fence = re.search(r'```(?:json)?\s*(.*?)```', candidate, re.S)
    if fence:
        candidate = fence.group(1).strip()
    if not candidate.startswith('{'):
        start, end = candidate.find('{'), candidate.rfind('}')
        if start >= 0 and end > start:
            candidate = candidate[start:end + 1]
    try:
        data = json.loads(candidate)
    except ValueError as exc:
        raise LLMError('invalid_json', f'LLM returned invalid JSON: {exc}') from exc
    if not isinstance(data, dict):
        raise LLMError('invalid_json', 'LLM returned JSON that is not an object')
    return data


class LLMProviderManager:
    """Stateful provider client. Drop-in compatible with ``core.LLMClient``."""

    def __init__(self, store, settings: SettingsManager | None = None):
        self.settings = settings or SettingsManager(store)
        self._cfg, self._key = self.settings.get_provider()
        self._latency_ms = 0
        self._last_usage: dict = {}

    # -- compat attributes used across the codebase ------------------------
    @property
    def base_url(self) -> str:
        return self._cfg.endpoint

    @property
    def model(self) -> str:
        return self._cfg.model

    @property
    def api_key(self) -> str:
        return self._key

    @property
    def timeout(self) -> float:
        return self._cfg.timeout

    @timeout.setter
    def timeout(self, value: float) -> None:
        self._cfg.timeout = float(value)

    @property
    def latency_ms(self) -> int:
        return self._latency_ms

    @property
    def last_usage(self) -> dict:
        return dict(self._last_usage)

    # -- configuration -----------------------------------------------------
    def apply(self, settings: ProviderSettings, api_key: str | None) -> ProviderSettings:
        self._cfg = settings
        if api_key is not None:
            self._key = api_key
        self.settings.set_provider(settings, api_key)
        return self._cfg

    def snapshot(self) -> ProviderSettings:
        snap = self._cfg.model_copy()
        snap.has_key = bool(self._key)
        return snap

    # -- HTTP ---------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        headers = {'Content-Type': 'application/json'}
        if self._key:
            headers['Authorization'] = 'Bearer ' + self._key
        return headers

    def _post(self, path: str, payload: dict, timeout: float | None = None) -> dict:
        url = self._cfg.endpoint.rstrip('/') + path
        attempts = self._cfg.max_retries + 1
        last_error: LLMError | None = None
        for attempt in range(attempts):
            started = time.monotonic()
            try:
                with httpx.Client(timeout=timeout or self._cfg.timeout,
                                  trust_env=False) as client:
                    response = client.post(url, json=payload, headers=self._headers())
            except httpx.TimeoutException as exc:
                last_error = LLMError('timeout', f'LLM request timed out after {timeout or self._cfg.timeout}s')
            except httpx.HTTPError as exc:
                last_error = LLMError('connection', f'LLM connection failed: {type(exc).__name__}')
            else:
                if response.status_code >= 400:
                    kind = classify_status(response.status_code)
                    body = response.text[:300].replace('\n', ' ')
                    last_error = LLMError(kind, f'LLM HTTP {response.status_code}: {body}',
                                          status=response.status_code)
                else:
                    try:
                        data = response.json()
                    except ValueError as exc:
                        raise LLMError('invalid_json', 'LLM returned a non-JSON body') from exc
                    self._latency_ms = round((time.monotonic() - started) * 1000)
                    if isinstance(data, dict) and isinstance(data.get('usage'), dict):
                        self._last_usage = data['usage']
                    log.info('LLM | REQUEST_OK | endpoint=%s | model=%s | %dms',
                             self._cfg.endpoint, self._cfg.model, self._latency_ms)
                    return data
            assert last_error is not None
            log.warning('LLM | %s | attempt=%d/%d | %s',
                        last_error.kind.upper(), attempt + 1, attempts, str(last_error)[:160])
            if not last_error.retryable or attempt == attempts - 1:
                raise last_error
            time.sleep(min(0.4 * (2 ** attempt) + random.uniform(0, 0.25), 4.0))
        raise last_error or LLMError('unavailable', 'LLM request failed')

    def _get(self, path: str, timeout: float = 10.0) -> dict:
        url = self._cfg.endpoint.rstrip('/') + path
        try:
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                response = client.get(url, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise LLMError('timeout', 'Model list request timed out') from exc
        except httpx.HTTPError as exc:
            raise LLMError('connection', f'Connection failed: {type(exc).__name__}') from exc
        if response.status_code >= 400:
            raise LLMError(classify_status(response.status_code),
                           f'LLM HTTP {response.status_code}', status=response.status_code)
        try:
            return response.json()
        except ValueError as exc:
            raise LLMError('invalid_json', 'Models endpoint returned non-JSON') from exc

    # -- public API --------------------------------------------------------
    def chat(self, system: str, user: str, *, json_mode: bool = False,
             temperature: float | None = None, timeout: float | None = None,
             model: str | None = None) -> ChatResult:
        payload: dict[str, Any] = {
            'model': (model or '').strip() or self._cfg.model,
            'temperature': self._cfg.temperature if temperature is None else temperature,
            'messages': [{'role': 'system', 'content': system},
                         {'role': 'user', 'content': user}],
        }
        if json_mode:
            payload['response_format'] = {'type': 'json_object'}
        data = self._post('/chat/completions', payload, timeout)
        choices = data.get('choices') or []
        if not choices:
            raise LLMError('empty', 'LLM response contained no choices')
        content = choices[0].get('message', {}).get('content', '')
        if not isinstance(content, str) or not content.strip():
            raise LLMError('empty', 'LLM returned empty text')
        usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
        return ChatResult(content, self._latency_ms, usage, data.get('model', self._cfg.model))

    def complete(self, system: str, user: str, model: str | None = None) -> str:
        """Drop-in replacement for ``LLMClient.complete`` (used by orchestrator).

        ``model`` optionally overrides the configured model for this call —
        used when an agent is bound to a specific provider model.
        """
        return self.chat(system, user, model=model).content

    def chat_messages(self, messages: list[dict], *, tools: list[dict] | None = None,
                      timeout: float | None = None,
                      model: str | None = None) -> dict:
        """Low-level chat with a full message list (V7 tool loop).

        Returns ``{'message': assistant_message, 'usage': dict, 'model': str}``
        where ``message`` may contain ``content`` and/or ``tool_calls``.
        Raises :class:`LLMError` (kind ``http``/400) when the endpoint rejects
        the ``tools`` parameter — the caller then falls back to the
        structured-action protocol. ``model`` overrides the configured model
        for this call only (per-agent model binding).
        """
        payload: dict[str, Any] = {
            'model': (model or '').strip() or self._cfg.model,
            'temperature': self._cfg.temperature,
            'messages': messages,
        }
        if tools:
            payload['tools'] = tools
            payload['tool_choice'] = 'auto'
        data = self._post('/chat/completions', payload, timeout)
        choices = data.get('choices') or []
        if not choices:
            raise LLMError('empty', 'LLM response contained no choices')
        message = choices[0].get('message') or {}
        usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
        return {'message': message, 'usage': usage,
                'model': data.get('model', self._cfg.model)}

    def complete_json(self, system: str, user: str, *, temperature: float | None = None) -> dict:
        """Request and robustly parse a JSON object response."""
        result = self.chat(system + '\nRespond with a single JSON object only.', user,
                           json_mode=True, temperature=temperature)
        return extract_json(result.content)

    def chat_json_result(self, system: str, user: str) -> tuple[dict, ChatResult]:
        result = self.chat(system + '\nRespond with a single JSON object only.', user,
                           json_mode=True)
        return extract_json(result.content), result

    def list_models(self) -> list[str]:
        data = self._get('/models')
        items = data.get('data') if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise LLMError('invalid_json', 'Models endpoint returned an unexpected shape')
        ids = [m.get('id') for m in items if isinstance(m, dict) and m.get('id')]
        return sorted(set(ids))

    def test_with(self, settings: ProviderSettings, api_key: str | None) -> dict:
        """Round-trip test of a candidate configuration without persisting it."""
        saved_cfg, saved_key = self._cfg, self._key
        self._cfg = settings
        if api_key is not None:
            self._key = api_key
        try:
            result = self.test_connection()
        finally:
            self._cfg, self._key = saved_cfg, saved_key
        result['endpoint'] = settings.endpoint
        result['model'] = settings.model
        return result

    def test_connection(self) -> dict:
        """Round-trip test. Returns structured status; never exposes the key."""
        started = time.monotonic()
        try:
            result = self.chat('Connection test.', 'Reply with OK only.', timeout=20.0)
        except LLMError as exc:
            return {'connected': False, 'kind': exc.kind, 'message': str(exc)[:300],
                    'model': self._cfg.model, 'endpoint': self._cfg.endpoint}
        return {'connected': True, 'kind': None, 'message': 'ok',
                'model': self._cfg.model, 'endpoint': self._cfg.endpoint,
                'latency_ms': round((time.monotonic() - started) * 1000),
                'reply': result.content[:80]}
