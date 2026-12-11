"""Integration tests: API security, validation and structured error contracts."""
import pytest
from fastapi.testclient import TestClient

from studio import web

SECRET = 'sk-SECURITY-TEST-KEY-987'


@pytest.fixture()
def client():
    with TestClient(web.app) as c:
        yield c


def test_provider_settings_never_expose_the_key(client):
    snap = web.provider.snapshot()
    saved = client.put('/api/settings/provider', json={
        'endpoint': snap.endpoint, 'model': snap.model, 'api_key': SECRET})
    assert saved.status_code == 200, saved.text
    try:
        settings = client.get('/api/settings/provider')
        assert SECRET not in settings.text
        assert settings.json()['has_key'] is True
        assert 'api_key' not in settings.json()
        assert SECRET not in client.get('/api/status').text
        assert SECRET not in client.get('/api/overview').text
        test = client.post('/api/settings/provider/test', json={
            'endpoint': snap.endpoint, 'model': snap.model})
        # The live gateway may reject us (auth) — but never echo the key back.
        assert SECRET not in test.text
    finally:
        client.put('/api/settings/provider', json={
            'endpoint': snap.endpoint, 'model': snap.model, 'api_key': ''})
    assert client.get('/api/settings/provider').json()['has_key'] is False


def test_endpoint_validation(client):
    remote_plain = client.put('/api/settings/provider',
                              json={'endpoint': 'http://example.com/v1', 'model': 'm'})
    assert remote_plain.status_code == 400
    bogus = client.put('/api/settings/provider',
                       json={'endpoint': 'ftp://local/v1', 'model': 'm'})
    assert bogus.status_code == 400
    creds = client.put('/api/settings/provider',
                       json={'endpoint': 'http://user:pass@127.0.0.1:1/v1', 'model': 'm'})
    assert creds.status_code == 400


def test_runtime_settings_bounds(client):
    assert client.put('/api/settings/runtime',
                      json={'workers': 99}).status_code == 422
    assert client.put('/api/settings/runtime',
                      json={'max_actions': 0}).status_code == 422
    assert client.put('/api/settings/runtime',
                      json={'log_level': 'chatty'}).status_code == 422
    ok = client.put('/api/settings/runtime', json={'log_level': 'warning'})
    assert ok.status_code == 200
    assert ok.json()['log_level'] == 'warning'


def test_agent_crud_partial_update_and_archive(client):
    created = client.post('/api/agents', json={
        'name': 'Security Agent', 'role': 'Tester', 'interests': 'testing',
        'system_instructions': 'stay concise', 'llm_model': 'auto'})
    assert created.status_code == 201, created.text
    agent_id = created.json()['id']
    try:
        assert created.json()['system_instructions'] == 'stay concise'
        # partial update must not wipe unspecified passport fields
        updated = client.put(f'/api/agents/{agent_id}',
                             json={'name': 'Security Agent II', 'role': 'Tester'})
        assert updated.status_code == 200
        assert updated.json()['system_instructions'] == 'stay concise'
        assert updated.json()['name'] == 'Security Agent II'

        assert client.post(f'/api/agents/{agent_id}/archive').status_code == 200
        active = [a['id'] for a in client.get('/api/agents').json()]
        assert agent_id not in active
        archived = [a['id'] for a in
                    client.get('/api/agents', params={'archived': True}).json()]
        assert agent_id in archived
        assert client.post(f'/api/agents/{agent_id}/restore').status_code == 200
        assert agent_id in [a['id'] for a in client.get('/api/agents').json()]
    finally:
        client.post(f'/api/agents/{agent_id}/archive')


def test_agent_input_validation(client):
    assert client.post('/api/agents', json={'role': 'x'}).status_code == 422
    assert client.post('/api/agents',
                       json={'name': '', 'role': 'x'}).status_code == 422
    assert client.post('/api/agents',
                       json={'name': 'x', 'role': 'y', 'age': 999}).status_code == 422
    assert client.put('/api/agents/missing-id',
                      json={'name': 'x', 'role': 'y'}).status_code == 404


def test_seed_demo_is_retired(client):
    r = client.post('/api/agents/seed-demo')
    assert r.status_code == 410


def test_personas_registration_is_idempotent(client):
    first = client.post('/api/personas/register')
    second = client.post('/api/personas/register')
    assert first.status_code == 201 and second.status_code == 201
    assert len(first.json()['created']) + len(first.json()['skipped']) == 5
    assert second.json()['created'] == []
    assert second.json()['total'] == 5
    names = [a['name'] for a in client.get('/api/agents').json()]
    assert len(names) == len(set(names)), 'personas must not duplicate'


def test_status_and_overview_shapes(client):
    status = client.get('/api/status').json()
    required = {'agents', 'runs', 'workers', 'model', 'endpoint',
                'archived_agents', 'benchmarks', 'runtime', 'llm', 'personas'}
    assert required <= set(status)
    assert 'api_key' not in status
    overview = client.get('/api/overview').json()
    assert 'agents_total' in overview and 'success_rate' in overview
    analytics = client.get('/api/analytics').json()
    assert {'job_counts', 'comparison_rows', 'benchmark_history'} <= set(analytics)


def test_structured_errors_for_missing_routes(client):
    assert client.get('/api/runs/missing').status_code == 404
    assert client.get('/api/agents/missing').status_code == 404
    assert client.post('/api/runs', json={}).status_code == 422
