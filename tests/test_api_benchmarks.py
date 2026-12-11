"""Integration tests: benchmark definition/run lifecycle over the HTTP API.

Browser execution is stubbed out (runs stay queued) so these tests exercise
only the API contract: validation, permission enforcement, duplicate-start
conflicts, cancellation and structured errors.
"""
import pytest
from fastapi.testclient import TestClient

from studio import web
from studio.benchmark import REQUIRED_SKILLS
from studio.skill_permissions import save_permissions


@pytest.fixture()
def client(monkeypatch):
    # Keep runs queued: no browser execution in API-contract tests.
    monkeypatch.setattr(web.benchmark_manager, '_execute_run',
                        lambda *args, **kwargs: None)
    with TestClient(web.app) as c:
        yield c


def _make_agent(name):
    agent = web.store.add_agent({'name': name, 'role': 'QA persona'})
    save_permissions(web.store, agent['id'], set(REQUIRED_SKILLS))
    return agent


def _archive(agent_id):
    try:
        web.store.set_agent_status(agent_id, 'archived')
    except KeyError:
        pass


def test_definitions_include_builtin(client):
    defs = client.get('/api/benchmarks/definitions').json()
    assert defs, 'built-in benchmark definitions must be registered'
    assert all('id' in d and 'name' in d for d in defs)
    assert any(d.get('builtin') for d in defs)


def test_definition_creation_validates_schema(client):
    bad = client.post('/api/benchmarks/definitions',
                      json={'name': 'Bad', 'schema': {
                          'fields': [{'id': 'x', 'type': 'nonsense'}]}})
    assert bad.status_code == 400
    empty = client.post('/api/benchmarks/definitions',
                        json={'name': 'Empty', 'schema': {'fields': []}})
    assert empty.status_code == 400
    good = client.post('/api/benchmarks/definitions', json={
        'name': 'API Spec', 'description': 'created by test',
        'schema': {'fields': [
            {'id': 'f1', 'type': 'short_text', 'required': True, 'text': 'Name?'}]}})
    assert good.status_code == 201, good.text
    assert good.json()['name'] == 'API Spec'
    listed = client.get('/api/benchmarks/definitions').json()
    assert any(d['id'] == good.json()['id'] for d in listed)


def test_start_requires_active_agent_and_permissions(client):
    unknown = client.post('/api/benchmarks', json={'agent_ids': ['no-such-id']})
    assert unknown.status_code == 404

    no_perm = web.store.add_agent({'name': 'Bench NoPerm', 'role': 'QA'})
    try:
        denied = client.post('/api/benchmarks', json={'agent_ids': [no_perm['id']]})
        assert denied.status_code == 403
        assert 'skill' in denied.json()['detail'].lower()
    finally:
        _archive(no_perm['id'])


def test_start_validates_agent_count(client):
    too_many = client.post('/api/benchmarks',
                           json={'agent_ids': ['a', 'b', 'c', 'd', 'e', 'f']})
    assert too_many.status_code == 422
    none = client.post('/api/benchmarks', json={'agent_ids': []})
    assert none.status_code == 422


def test_async_start_duplicate_conflict_cancel_and_events(client):
    agent = _make_agent('Bench Contract')
    try:
        first = client.post('/api/benchmarks', json={'agent_ids': [agent['id']]})
        assert first.status_code == 202, first.text
        body = first.json()
        assert body['status'] == 'queued'
        assert body['mode'] == 'isolated'
        run_id = body['run_id']

        # identical active run -> structured 409
        dup = client.post('/api/benchmarks', json={'agent_ids': [agent['id']]})
        assert dup.status_code == 409
        assert 'already active' in dup.json()['detail']

        # queued run is observable
        detail = client.get(f'/api/benchmarks/{run_id}')
        assert detail.status_code == 200
        assert detail.json()['status'] == 'queued'
        assert len(detail.json()['agents']) == 1

        events = client.get(f'/api/benchmarks/{run_id}/events').json()
        assert events['events'], 'STARTED event must be recorded'
        assert events['events'][0]['action'] == 'STARTED'
        assert events['last_id'] >= events['events'][0]['id']

        # structured error surfaces for unknown runs
        assert client.get('/api/benchmarks/unknown-run/events').status_code == 404
        assert client.get('/api/benchmarks/unknown-run/comparison').status_code == 404
        assert client.get('/api/benchmarks/unknown-run/report').status_code == 404

        # cancellation
        cancelled = client.post(f'/api/benchmarks/{run_id}/cancel')
        assert cancelled.status_code == 200
        assert cancelled.json()['cancelled'] is True
        again = client.post(f'/api/benchmarks/{run_id}/cancel')
        assert again.json()['cancelled'] is False
        assert again.json()['status'] == 'already_finished'
        # cancelled run no longer blocks an identical start
        restart = client.post('/api/benchmarks', json={'agent_ids': [agent['id']]})
        assert restart.status_code == 202
        client.post(f"/api/benchmarks/{restart.json()['run_id']}/cancel")
    finally:
        _archive(agent['id'])


def test_report_format_validation(client):
    assert client.get('/api/benchmarks/unknown/report?format=pdf').status_code in (400, 404)
