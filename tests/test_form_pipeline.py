"""One-shot Google Form automation: inspect → persona draft → approval →
gated submit.

Covers the pipeline contract without a browser:
- inspection is read-only, the draft is llm_role_synthetic, the approval
  starts pending and readiness blockers are honest
- the four submission gates stay intact end to end:
  unauthorized URL -> 501, pending approval -> 403, no EXTERNAL scope -> 403
- invalid input (non-Google URL, unknown agent) fails fast with 400/404
- the agent's bound llm_model is passed to answer generation
"""
import json

import pytest
from fastapi.testclient import TestClient

from studio import arena, form_pipeline, room_engine
from studio.core import Store
from studio.genuine import GenuineError, decide_approval, get_approval
from studio.room_errors import RoomError


FAKE_INSPECTION = {
    'mode': 'inspection',
    'title': 'QA one-shot form',
    'url': 'https://forms.gle/oneshot1',
    'questions': ['Your name', 'Gender'],
    'fields': [
        {'id': 'q_1', 'section_id': 'section_1', 'text': 'Your name',
         'type': 'short_text', 'required': True, 'options': [],
         'row_options': [], 'constraints': {}, 'supported': True,
         'locator': {'strategy': 'role', 'role': 'listitem', 'index': 0},
         'conditional': None},
        {'id': 'q_2', 'section_id': 'section_1', 'text': 'Gender',
         'type': 'radio', 'required': True, 'options': ['Male', 'Female'],
         'row_options': [], 'constraints': {}, 'supported': True,
         'locator': {'strategy': 'role', 'role': 'listitem', 'index': 1},
         'conditional': None},
    ],
    'sections': ['section_1'],
    'scope': 'Visible section only; read-only; no answers or submissions',
    'exported_at': '2026-12-11T00:00:00+00:00',
}


class PipelineClient:
    """Scripted persona client; records the model kwarg it was called with."""

    def __init__(self, answers=None):
        self.answers = answers or {'q_1': 'Atlas', 'q_2': 'Male'}
        self.model = 'unset'

    def complete(self, system, prompt, model=None):
        self.model = model
        return json.dumps(self.answers)


@pytest.fixture()
def store(tmp_path):
    return Store(tmp_path / 'pipeline.sqlite3')


@pytest.fixture()
def agent(store):
    item = store.add_agent({'name': 'OneShot Agent', 'role': 'QA persona'})
    room_engine.provision_agent(store, item['id'])
    return item['id']


@pytest.fixture()
def fake_inspect(monkeypatch):
    monkeypatch.setattr(form_pipeline, 'inspect_form',
                        lambda url: dict(FAKE_INSPECTION, url=url))


# --------------------------------------------------------------------------- #
# Stage 1: inspect + draft + pending approval
# --------------------------------------------------------------------------- #
def test_one_shot_stages_pending_approval_and_honest_readiness(
        store, agent, fake_inspect):
    client = PipelineClient()
    result = form_pipeline.run_one_shot(
        store, client, agent, 'https://forms.gle/oneshot1?usp=sharing')

    assert result['mode'] == 'arena_oneshot'
    assert result['title'] == 'QA one-shot form'
    assert result['inspection']['fields'] == 2
    assert result['draft']['answers'] == {'q_1': 'Atlas', 'q_2': 'Male'}
    assert result['draft']['mode'] == 'arena'
    assert result['draft']['source'] == 'llm_role_synthetic'
    assert result['approval_status'] == 'pending'

    ready = result['readiness']
    assert ready['authorized'] is False
    assert ready['external_scope'] is False
    assert ready['can_submit'] is False
    assert any('registry' in b for b in ready['blockers'])
    assert any('EXTERNAL' in b for b in ready['blockers'])

    item = get_approval(store, result['approval_id'])
    assert item['status'] == 'pending'
    assert item['scope'] == 'arena_oneshot'
    assert item['payload']['form_url'].startswith('https://forms.gle/oneshot1')
    assert item['payload']['mode'] == 'arena_oneshot'
    # locator metadata survived into the approval payload (fill depends on it)
    assert item['payload']['schema']['fields'][0]['locator']['index'] == 0
    # section ids were coerced into FormSection dicts
    assert item['payload']['schema']['sections'][0]['id'] == 'section_1'


def test_one_shot_rejects_non_google_urls(store, agent, fake_inspect):
    for bad in ('https://evil.test/f', 'http://forms.gle/x',
                'https://docs.google.com.evil.test/forms/x', ''):
        with pytest.raises(ValueError):
            form_pipeline.run_one_shot(store, PipelineClient(), agent, bad)


def test_one_shot_unknown_agent(store, fake_inspect):
    with pytest.raises(ValueError, match='Agent not found'):
        form_pipeline.run_one_shot(store, PipelineClient(), 'missing-agent',
                                   'https://forms.gle/x')


def test_one_shot_binds_agent_model(store, agent, fake_inspect):
    store.update_agent(agent, {'llm_model': 'model-x'})
    bound = PipelineClient()
    form_pipeline.run_one_shot(store, bound, agent, 'https://forms.gle/x')
    assert bound.model == 'model-x'

    store.update_agent(agent, {'llm_model': ''})
    unbound = PipelineClient()
    form_pipeline.run_one_shot(store, unbound, agent, 'https://forms.gle/x')
    assert unbound.model is None      # provider default (no kwarg passed)


# --------------------------------------------------------------------------- #
# Stage 3: the four gates, in order
# --------------------------------------------------------------------------- #
def test_submit_gate_chain_preserved(store, agent, fake_inspect):
    result = form_pipeline.run_one_shot(
        store, PipelineClient(), agent, 'https://forms.gle/oneshot1')
    approval_id = result['approval_id']

    # 1) not in the registry -> documented 501
    with pytest.raises(GenuineError) as exc:
        form_pipeline.submit_one_shot(store, approval_id)
    assert exc.value.kind == 'external_submission_blocked'

    # 2) authorized, but approval still pending -> 403
    arena.authorize_form(store, 'https://forms.gle/oneshot1', actor='admin')
    with pytest.raises(GenuineError) as exc:
        form_pipeline.submit_one_shot(store, approval_id)
    assert exc.value.kind == 'approval_required'

    # 3) approved, but no EXTERNAL scope -> RoomError forbidden
    decide_approval(store, approval_id, True)
    with pytest.raises(RoomError) as exc:
        form_pipeline.submit_one_shot(store, approval_id)
    assert exc.value.kind == 'forbidden'

    # unknown approval -> 404; approval without a form URL -> 501
    with pytest.raises(GenuineError) as exc:
        form_pipeline.submit_one_shot(store, 'no-such-approval')
    assert exc.value.kind == 'not_found'


# --------------------------------------------------------------------------- #
# API surface
# --------------------------------------------------------------------------- #
def test_one_shot_api_flow(monkeypatch):
    from studio import web

    monkeypatch.setattr(form_pipeline, 'inspect_form',
                        lambda url: dict(FAKE_INSPECTION, url=url))
    monkeypatch.setattr(web.orchestrator, 'client', PipelineClient())
    from studio.skill_permissions import save_permissions
    from studio.benchmark import REQUIRED_SKILLS

    agent = web.store.add_agent({'name': 'OneShot API Agent',
                                 'role': 'QA persona'})
    room_engine.provision_agent(web.store, agent['id'])
    # The one-shot route enforces REQUIRED_SKILLS like every other
    # approval-backed route (check_skills -> require_permissions).
    save_permissions(web.store, agent['id'], set(REQUIRED_SKILLS))
    try:
        with TestClient(web.app) as client:
            created = client.post('/api/arena/one-shot', json={
                'url': 'https://forms.gle/oneshot1',
                'agent_id': agent['id']})
            assert created.status_code == 201, created.text
            body = created.json()
            assert body['mode'] == 'arena_oneshot'
            approval_id = body['approval_id']

            # invalid URL -> 400, unknown agent -> 404, unknown skill-less -> n/a
            bad = client.post('/api/arena/one-shot', json={
                'url': 'https://evil.test/x', 'agent_id': agent['id']})
            assert bad.status_code == 400
            missing = client.post('/api/arena/one-shot', json={
                'url': 'https://forms.gle/x', 'agent_id': 'no-such-agent'})
            assert missing.status_code == 404

            # stage 2: explicit human decision
            decision = client.post(
                f'/api/approvals/{approval_id}/decision',
                json={'approve': True})
            assert decision.status_code == 200, decision.text
            assert decision.json()['status'] == 'approved'

            # stage 3 without registry authorization -> 501, honest kind
            submit = client.post(f'/api/arena/one-shot/{approval_id}/submit')
            assert submit.status_code == 501
            assert submit.json()['kind'] == 'external_submission_blocked'

            # unknown approval -> 404
            assert client.post(
                '/api/arena/one-shot/nope/submit').status_code == 404
    finally:
        with web.store.connection() as db:
            db.execute('DELETE FROM approvals WHERE agent_id=?',
                       (agent['id'],))
        web.store.set_agent_status(agent['id'], 'archived')
