"""Unit tests: API-key encryption, error classification, no secret leakage."""
import json

from studio.config import SettingsManager
from studio.core import Store
from studio.llm_provider import LLMError, LLMProviderManager, classify_status
from studio.models import ProviderSettings

SECRET = 'sk-SECRET-XYZ-DO-NOT-LEAK'


def test_api_key_encrypted_at_rest_and_roundtrips(tmp_path):
    settings = SettingsManager(Store(tmp_path / 'sec.sqlite3'))
    settings.set_provider(
        ProviderSettings(endpoint='http://127.0.0.1:31415/v1', model='auto'), SECRET)
    with settings.store.connection() as db:
        dump = json.dumps([dict(r) for r in db.execute('SELECT * FROM studio_settings')])
    assert SECRET not in dump, 'plaintext key must never touch the database'
    assert 'enc:v1:' in dump or 'obf:v1:' in dump
    cfg, key = settings.get_provider()
    assert key == SECRET
    assert cfg.endpoint == 'http://127.0.0.1:31415/v1'


def test_snapshot_reports_presence_not_value(tmp_path):
    store = Store(tmp_path / 'snap.sqlite3')
    mgr = LLMProviderManager(store)
    mgr.apply(ProviderSettings(endpoint='http://127.0.0.1:31415/v1', model='auto'), SECRET)
    snap = mgr.snapshot()
    assert snap.has_key is True
    assert SECRET not in snap.model_dump_json()
    assert SECRET not in repr(snap)


def test_candidate_settings_test_does_not_persist(tmp_path):
    store = Store(tmp_path / 'cand.sqlite3')
    mgr = LLMProviderManager(store)
    before = mgr.snapshot()
    candidate = ProviderSettings(endpoint='http://127.0.0.1:9/v1', model='nope',
                                 max_retries=0)
    result = mgr.test_with(candidate, SECRET)
    assert result['connected'] is False
    assert SECRET not in json.dumps(result), 'test result must not echo the key'
    after = mgr.snapshot()
    assert after.endpoint == before.endpoint
    assert after.model == before.model


def test_status_classification_and_retry_policy():
    assert classify_status(401) == 'auth'
    assert classify_status(403) == 'auth'
    assert classify_status(429) == 'rate_limit'
    assert classify_status(503) == 'server'
    assert classify_status(404) == 'http'
    assert LLMError('auth', 'x').retryable is False
    assert LLMError('invalid_json', 'x').retryable is False
    assert LLMError('rate_limit', 'x').retryable is True
    assert LLMError('server', 'x').retryable is True
    assert LLMError('timeout', 'x').retryable is True
    assert LLMError('connection', 'x').retryable is True


def test_extract_json_tolerates_code_fences():
    from studio.llm_provider import extract_json
    assert extract_json('```json\n{"a": 1}\n```') == {'a': 1}
    assert extract_json('Sure! {"a": 1} hope that helps') == {'a': 1}
    try:
        extract_json('no json here')
        assert False, 'must raise for unparseable output'
    except LLMError as exc:
        assert exc.kind == 'invalid_json'
