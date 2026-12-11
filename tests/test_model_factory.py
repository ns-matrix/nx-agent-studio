"""Agent factory: auto-detect provider models → one agent per model.

Covers:
- POST /api/agents/from-models creates one agent per detected model with the
  model bound (llm_model) and provisions its room/skills
- idempotency: models bound to active agents are skipped (archiving releases
  the model), subsets and prefixes work
- discovery failures surface honestly as 502 (never a partial silent run)
- the runtime actually USES the bound model: ProviderToolClient passes the
  model override through, and an execution with a bound passport model sends
  that model to the provider
"""
import json
import uuid

from fastapi.testclient import TestClient


def _archive(web, agent_ids):
    for agent_id in agent_ids:
        try:
            web.store.set_agent_status(agent_id, 'archived')
        except KeyError:
            pass


def test_from_models_factory_is_idempotent(monkeypatch):
    from studio import web

    suffix = uuid.uuid4().hex[:8]
    models = [f'model-a-{suffix}', f'model-b-{suffix}']
    monkeypatch.setattr(web.provider, 'list_models', lambda: list(models))
    created_ids = []
    try:
        with TestClient(web.app) as client:
            first = client.post('/api/agents/from-models', json={})
            assert first.status_code == 201, first.text
            body = first.json()
            assert body['detected'] == models
            assert [c['llm_model'] for c in body['created']] == models
            assert body['skipped'] == []
            created_ids = [c['id'] for c in body['created']]

            # every created agent carries its model binding
            for agent_id, model_id in zip(created_ids, models):
                detail = client.get(f'/api/agents/{agent_id}')
                assert detail.status_code == 200
                assert detail.json()['agent']['llm_model'] == model_id

            # second run: everything skipped, no duplicates
            second = client.post('/api/agents/from-models', json={})
            assert second.status_code == 201
            assert second.json()['created'] == []
            assert {s['reason'] for s in second.json()['skipped']} == \
                {'already_assigned'}

            # subset + name prefix creates only the requested fresh model
            extra = f'model-c-{suffix}'
            sub = client.post('/api/agents/from-models', json={
                'models': [extra], 'name_prefix': 'Bot '})
            assert sub.status_code == 201, sub.text
            created = sub.json()['created']
            assert len(created) == 1
            assert created[0]['name'] == f'Bot {extra}'
            created_ids.append(created[0]['id'])

            # empty subset -> 400, never a silent no-op
            assert client.post('/api/agents/from-models',
                               json={'models': []}).status_code == 400

            # rename flows through the existing PUT (nickname is the agent's)
            renamed = client.put(f'/api/agents/{created_ids[0]}', json={
                'name': f'Renamed {suffix}', 'role': 'Model specialist',
                'llm_model': models[0]})
            assert renamed.status_code == 200, renamed.text
            assert renamed.json()['name'] == f'Renamed {suffix}'
            assert renamed.json()['llm_model'] == models[0]
    finally:
        _archive(web, created_ids)


def test_archived_binding_releases_the_model(monkeypatch):
    """Archiving an agent frees its model for the factory again.

    Idempotency is about ACTIVE bindings: an archived agent must not dead-end
    its model (otherwise archive → recreate via the factory is impossible),
    while an active binding still skips.
    """
    from studio import web

    suffix = uuid.uuid4().hex[:8]
    model = f'model-arch-{suffix}'
    monkeypatch.setattr(web.provider, 'list_models', lambda: [model])
    created_id = None
    try:
        with TestClient(web.app) as client:
            first = client.post('/api/agents/from-models', json={})
            assert first.status_code == 201, first.text
            created_id = first.json()['created'][0]['id']

            # active binding -> skipped
            again = client.post('/api/agents/from-models', json={})
            assert again.json()['created'] == []
            assert again.json()['skipped'][0]['reason'] == 'already_assigned'

            # archive it -> the model is released, factory recreates a fresh
            # agent for the same model id
            arch = client.post(f'/api/agents/{created_id}/archive')
            assert arch.status_code == 200, arch.text
            third = client.post('/api/agents/from-models', json={})
            assert third.status_code == 201, third.text
            assert len(third.json()['created']) == 1
            assert third.json()['created'][0]['llm_model'] == model
            assert third.json()['created'][0]['id'] != created_id
            created_id = third.json()['created'][0]['id']
    finally:
        _archive(web, [created_id] if created_id else [])


def test_from_models_reports_discovery_failure(monkeypatch):
    from studio.llm_provider import LLMError
    from studio import web

    def boom():
        raise LLMError('connection', 'Connection failed: ConnectError')

    monkeypatch.setattr(web.provider, 'list_models', boom)
    with TestClient(web.app) as client:
        r = client.post('/api/agents/from-models', json={})
        assert r.status_code == 502
        detail = str(r.json()['detail']).lower()
        assert 'model discovery failed' in detail
        assert 'connection' in detail


# --------------------------------------------------------------------------- #
# Model binding actually reaches the provider
# --------------------------------------------------------------------------- #
def test_provider_client_passes_model_override():
    from studio.agent_runtime import ProviderToolClient

    class FakeProvider:
        def __init__(self):
            self.calls = []

        def chat_messages(self, messages, tools=None, timeout=None, model=None):
            self.calls.append({'tools': bool(tools), 'model': model})
            return {'message': {'content': json.dumps(
                {'final': {'summary': 'done', 'status': 'completed'}})},
                'usage': {}}

    bound = FakeProvider()
    turn = ProviderToolClient(bound, model='model-x').turn(
        [{'role': 'user', 'content': 'go'}], [{'type': 'function'}])
    assert bound.calls[0]['model'] == 'model-x'
    assert turn.actions[0]['type'] == 'final'

    # No binding -> the model kwarg is omitted entirely, so providers that
    # do not accept it keep working.
    class StrictProvider:
        def __init__(self):
            self.calls = 0

        def chat_messages(self, messages, tools=None):   # no model kwarg
            self.calls += 1
            return {'message': {'content': json.dumps(
                {'final': {'summary': 'ok', 'status': 'completed'}})},
                'usage': {}}

    strict = StrictProvider()
    ProviderToolClient(strict).turn([{'role': 'user', 'content': 'go'}], [])
    assert strict.calls == 1


def test_execution_sends_the_agent_bound_model(tmp_path):
    from studio.agent_runtime import AgentRuntime
    from studio.browser_engine import BrowserSessionManager
    from studio.core import Store
    from studio.models import RuntimeSettings
    from studio import room_engine

    store = Store(tmp_path / 'bind.sqlite3')
    agent = store.add_agent({'name': 'Bound Agent', 'role': 'QA',
                             'llm_model': 'model-bind'})
    room_engine.provision_agent(store, agent['id'])

    class CaptureProvider:
        def __init__(self):
            self.models = []

        def chat_messages(self, messages, tools=None, timeout=None, model=None):
            self.models.append(model)
            return {'message': {'content': json.dumps(
                {'final': {'summary': 'Model binding verified.',
                           'status': 'completed'}})},
                'usage': {'total_tokens': 5}}

    capture = CaptureProvider()
    browsers = BrowserSessionManager(RuntimeSettings())
    runtime = AgentRuntime(store, provider=capture, browsers=browsers,
                           settings=RuntimeSettings())
    execution = runtime.create(agent['id'],
                               'Prove the bound model reaches the provider.')
    runtime.run(execution['id'])

    detail = runtime.get(execution['id'])
    assert capture.models, 'the provider was never called'
    assert set(capture.models) == {'model-bind'}
    assert detail['status'] == 'completed'
    assert detail['verified'] is True
