"""V7 iterative agent runtime: tool loop, permissions, statuses, budgets.

Covers the V7 acceptance criteria that do not need a browser:
- tool loop executes tools, audits every step and completes only when the
  objective's verification checks pass (never on the model's say-so)
- unauthorized tool calls are blocked by the backend (no self-elevation)
- budgets (max iterations) and cancellation stop the loop deterministically
- native tool calling with validated structured-action fallback (capability
  detection on HTTP 400)
- Form Intelligence Engine schema normalization + shared context: the common
  source is extracted once and distributed to every selected agent
- API surface: POST/GET /api/executions, cancel, GET /api/tools

Browser-marked tests at the bottom exercise real Chromium against a local
data: fixture (offline, no network).
"""
import time
from urllib.parse import quote

import pytest

from studio import agent_runtime as ar
from studio import form_intelligence, memory_engine, notebook_engine
from studio import permission_engine, tool_registry as tr
from studio.browser_engine import BrowserSessionManager
from studio.llm_provider import LLMError
from studio.models import RuntimeSettings
from studio.room_errors import RoomError
from studio.core import Store


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture()
def store(tmp_path):
    return Store(tmp_path / 'v7.sqlite3')


@pytest.fixture()
def agents(store):
    ids = []
    for name, role in (('Atlas', 'Primary Agent'),
                       ('Nova', 'FinTech QA'),
                       ('Pixel', 'AI & Data Science QA')):
        item = store.add_agent({'name': name, 'role': role})
        room_engine_provision(store, item['id'])
        ids.append(item['id'])
    return ids


def room_engine_provision(store, agent_id):
    from studio import room_engine
    room_engine.provision_agent(store, agent_id)


def make_browsers(tmp_path):
    return BrowserSessionManager(RuntimeSettings(),
                                 screenshot_dir=tmp_path / 'shots')


class ScriptedClient:
    """Deterministic stand-in for ProviderToolClient (same interface)."""

    def __init__(self, queue):
        self.queue = queue
        self.native = True
        self.protocol = 'native'

    def turn(self, messages, tools):
        from studio.agent_runtime import Turn
        item = self.queue.pop(0) if self.queue else {
            'type': 'final', 'summary': 'Script queue exhausted.', 'declared': None}
        actions = item if isinstance(item, list) else [item]
        return Turn(content=str(actions[0].get('summary') or ''),
                    actions=actions, raw={}, usage={'total_tokens': 25},
                    protocol=self.protocol)


def make_runtime(store, browsers, script):
    queue = list(script)
    runtime = ar.AgentRuntime(store, provider=None, browsers=browsers,
                              settings=RuntimeSettings())
    runtime.client_factory = lambda: ScriptedClient(queue)
    return runtime


# --------------------------------------------------------------------------- #
# Tool loop, audit trail and honest completion
# --------------------------------------------------------------------------- #
def test_tool_loop_completes_and_audits_steps(store, agents, tmp_path):
    runtime = make_runtime(store, make_browsers(tmp_path), [
        {'type': 'tool', 'name': 'memory.write',
         'args': {'kind': 'episodic', 'content': 'observed the test run'}},
        {'type': 'final',
         'summary': 'Stored one observation in episodic memory.',
         'declared': 'completed'},
    ])
    created = runtime.create(agents[0],
                             'Record one observation in your own memory.',
                             title='Memory task')
    result = runtime.run(created['id'])

    assert result['status'] == 'completed'
    assert result['verified'] is True
    assert result['iterations'] == 2
    steps = result['steps']
    tool_step = next(s for s in steps if s['tool'] == 'memory.write')
    assert tool_step['phase'] == 'tool'
    assert tool_step['status'] == 'ok'
    assert tool_step['duration_ms'] >= 0
    assert tool_step['tool_args']['content'] == 'observed the test run'
    assert any(s['phase'] == 'verify' for s in steps)
    assert any(s['phase'] == 'learning' for s in steps)
    # evidence + audit persisted on the execution row
    assert result['evidence'] and result['evidence'][0]['tool'] == 'memory.write'
    assert result['verification']['passed'] == 1
    # the write really landed in the agent's own namespace
    memories = memory_engine.list_memories(store, agents[0], kind='episodic')
    assert any('observed the test run' in m['content'] for m in memories)
    reflections = notebook_engine.list_entries(store, agents[0],
                                               section='reflections')
    assert reflections, 'execution writes a learning reflection'


def test_unverified_objective_is_never_marked_completed(store, agents, tmp_path):
    """The V6 bug: LLM answered but never opened the URL → not completed."""
    runtime = make_runtime(store, make_browsers(tmp_path), [
        {'type': 'final',
         'summary': 'I cannot open URLs; please paste the form content.',
         'declared': 'completed'},
    ])
    created = runtime.create(
        agents[0],
        'Open https://example.test/form and extract every question.',
        url='https://example.test/form', share_context=False)
    result = runtime.run(created['id'])

    assert result['status'] in ('failed', 'blocked', 'partially_completed')
    assert result['status'] != 'completed'
    assert result['verified'] is False
    assert '0/2' in result['result'], 'verification outcome is reported'
    assert 'NOT marked completed' in result['result']


def test_unauthorized_tool_call_is_blocked_by_backend(store, agents, tmp_path):
    permission_engine.set_scopes(
        store, agents[0],
        {s: (s != 'WRITE') for s in permission_engine.SCOPES}, actor='admin')
    runtime = make_runtime(store, make_browsers(tmp_path), [
        {'type': 'tool', 'name': 'memory.write', 'args': {'content': 'one'}},
        {'type': 'tool', 'name': 'memory.write', 'args': {'content': 'two'}},
        {'type': 'final', 'summary': 'could not write', 'declared': 'blocked'},
    ])
    created = runtime.create(agents[0], 'Write a memory entry.')
    result = runtime.run(created['id'])

    assert result['status'] == 'blocked'
    denied = [s for s in result['steps'] if s['status'] == 'blocked']
    assert denied, 'denied tool calls are audited as blocked steps'
    assert 'not granted' in denied[0]['error']
    assert 'self-elevate' in denied[0]['error']
    # nothing was written
    assert memory_engine.list_memories(store, agents[0]) == []


def test_iteration_budget_stops_the_loop(store, agents, tmp_path):
    runtime = make_runtime(store, make_browsers(tmp_path), [
        {'type': 'tool', 'name': 'memory.write', 'args': {'content': f'n{i}'}}
        for i in range(10)
    ])
    created = runtime.create(agents[0], 'Keep taking notes.', max_iterations=2)
    result = runtime.run(created['id'])

    assert result['iterations'] == 2
    budget = next(s for s in result['steps'] if s['phase'] == 'budget')
    assert budget['observation']['reason'] == 'max_iterations'
    assert result['status'] != 'completed'
    assert result['status'] in ('failed', 'partially_completed', 'blocked')


def test_cancellation_is_honored(store, agents, tmp_path):
    runtime = make_runtime(store, make_browsers(tmp_path),
                           [{'type': 'final', 'summary': 'never runs'}])
    created = runtime.create(agents[0], 'Do something')
    cancelled = runtime.cancel(created['id'])
    assert cancelled['status'] == 'cancelled'
    # a queued execution that gets cancelled never enters the loop
    with pytest.raises(RoomError) as exc:
        runtime.cancel(created['id'])
    assert exc.value.kind == 'conflict'
    # a cancel flag raised while the loop is running stops it before verify
    created2 = runtime.create(agents[0], 'Second task')
    with runtime.store.connection() as db:
        db.execute('UPDATE agent_executions SET cancel_requested=1 WHERE id=?',
                   (created2['id'],))
    result = runtime.run(created2['id'])
    assert result['status'] == 'cancelled'
    assert not any(s['phase'] == 'verify' for s in result['steps'])


def test_one_active_execution_per_agent(store, agents, tmp_path):
    runtime = make_runtime(store, make_browsers(tmp_path),
                           [{'type': 'final', 'summary': 'a'}])
    runtime.create(agents[0], 'first')
    with pytest.raises(RoomError) as exc:
        runtime.create(agents[0], 'second')
    assert exc.value.kind == 'conflict'


def test_external_submit_stays_disabled(store, agents, tmp_path):
    """Even with EXTERNAL granted, submission is blocked unless the URL is
    an administrator-authorized test form (V7 rule 17)."""
    permission_engine.set_scopes(
        store, agents[0],
        {s: s in ('READ', 'WRITE', 'BROWSER', 'EXTERNAL')
         for s in permission_engine.SCOPES}, actor='admin')
    runtime = make_runtime(store, make_browsers(tmp_path), [
        {'type': 'tool', 'name': 'form.submit',
         'args': {'url': 'https://not-authorized.test/form'}},
        {'type': 'tool', 'name': 'form.submit',
         'args': {'url': 'https://not-authorized.test/form'}},
        {'type': 'final', 'summary': 'submission unavailable',
         'declared': 'blocked'},
    ])
    created = runtime.create(agents[0],
                             'Submit answers to https://not-authorized.test/form')
    result = runtime.run(created['id'])
    assert result['status'] in ('blocked', 'awaiting_approval')
    assert result['status'] != 'completed'
    submit_steps = [s for s in result['steps'] if s['tool'] == 'form.submit']
    assert submit_steps
    assert any('external_submission_blocked' in s['observation'].get('kind', '')
               or 'blocked' in s['status'] for s in submit_steps)


# --------------------------------------------------------------------------- #
# LLM protocol: native tool calling + structured-action fallback
# --------------------------------------------------------------------------- #
def test_provider_client_detects_capability_and_falls_back():
    from studio.agent_runtime import ProviderToolClient

    class FakeProvider:
        def __init__(self):
            self.calls = []

        def chat_messages(self, messages, tools=None, timeout=None):
            self.calls.append(bool(tools))
            if tools:
                raise LLMError('http', 'LLM HTTP 400: tools unsupported',
                               status=400)
            if len(self.calls) == 2:
                return {'message': {
                    'content': '{"tool": "memory.write", "args": {"content": "hi"}}'},
                    'usage': {'total_tokens': 10}}
            return {'message': {
                'content': '{"final": {"summary": "done", "status": "completed"}}'},
                'usage': {'total_tokens': 5}}

    client = ProviderToolClient(FakeProvider())
    first = client.turn([{'role': 'user', 'content': 'go'}],
                        [{'type': 'function'}])
    assert client.native is False, 'HTTP 400 flips capability detection'
    assert client.protocol == 'structured'
    assert first.actions[0]['type'] == 'tool'
    assert first.actions[0]['name'] == 'memory.write'
    second = client.turn([{'role': 'user', 'content': 'go'}],
                         [{'type': 'function'}])
    assert second.actions[0]['type'] == 'final'
    assert second.actions[0]['summary'] == 'done'


def test_provider_client_uses_native_tool_calls():
    from studio.agent_runtime import ProviderToolClient

    class FakeProvider:
        def chat_messages(self, messages, tools=None, timeout=None):
            assert tools, 'first turn probes native tool calling'
            return {'message': {
                'content': '',
                'tool_calls': [{'id': 'call_1', 'function': {
                    'name': 'browser.read', 'arguments': '{}'}}]},
                'usage': {'total_tokens': 7}}

    client = ProviderToolClient(FakeProvider())
    turn = client.turn([{'role': 'user', 'content': 'go'}],
                       [{'type': 'function'}])
    assert client.native is True
    assert client.protocol == 'native'
    assert turn.actions[0]['name'] == 'browser.read'
    assert turn.actions[0]['type'] == 'tool'


# --------------------------------------------------------------------------- #
# Verification checks (the completion gate)
# --------------------------------------------------------------------------- #
def test_verification_checks_require_observed_evidence():
    opened = [{'tool': 'browser.open', 'ok': True,
               'result': {'url': 'https://a.test/form'}}]
    assert ar.check_passed({'type': 'url_opened', 'url': 'https://a.test/form'},
                           opened, None)
    assert not ar.check_passed({'type': 'url_opened', 'url': 'https://b.test/'},
                               opened, None)
    read = [{'tool': 'browser.read', 'ok': True,
             'result': {'text': 'Welcome to the team survey'}}]
    assert ar.check_passed({'type': 'observed'}, read, None)
    assert ar.check_passed({'type': 'content_contains', 'text': 'survey'},
                           read, None)
    assert not ar.check_passed({'type': 'content_contains', 'text': 'absent'},
                               read, None)
    form = [{'tool': 'form.extract', 'ok': True,
             'result': {'questions': [{'id': 'q1'}, {'id': 'q2'}]}}]
    assert ar.check_passed({'type': 'form_extracted', 'min_questions': 2},
                           form, None)
    assert not ar.check_passed({'type': 'form_extracted', 'min_questions': 3},
                               form, None)
    # unknown check types never pass — success can never be faked
    assert not ar.check_passed({'type': 'made_up_check'}, form, None)
    assert not ar.check_passed({'type': 'observed'}, [], None)
    # audit-truncated URL evidence still matches the requested URL
    long_url = 'data:text/html;charset=utf-8,' + 'a' * 2500
    truncated = long_url[:2000] + f'… [{len(long_url)} chars]'
    assert ar.check_passed(
        {'type': 'url_opened', 'url': long_url},
        [{'tool': 'browser.open', 'ok': True, 'result': {'url': truncated}}],
        None)


# --------------------------------------------------------------------------- #
# Tool registry: scope gates, schemas, redaction
# --------------------------------------------------------------------------- #
def test_tool_registry_scope_gates_and_redaction(store, agents):
    ctx = tr.ToolContext(store=store, agent_id=agents[0], browsers=None)
    # READ is granted by default
    out = tr.invoke(ctx, 'memory.read', {'limit': 5})
    assert out['ok'] is True
    # unknown tools are rejected
    with pytest.raises(tr.ToolError) as exc:
        tr.invoke(ctx, 'nope.tool', {})
    assert exc.value.kind == 'unknown_tool'
    # EXTERNAL is not granted by default → ToolDenied (backend enforcement)
    with pytest.raises(tr.ToolDenied) as exc:
        tr.invoke(ctx, 'form.submit', {'url': 'https://x.test/form'})
    assert exc.value.scope == 'EXTERNAL'
    # every tool carries a JSON schema and a known scope
    for tool in tr.list_tools():
        assert tool.scope in permission_engine.SCOPES
        assert tool.parameters.get('type') == 'object'
        payload = tool.openai()
        assert payload['type'] == 'function'
        assert payload['function']['name'] == tool.name
    # audit redaction: secrets out, long values trimmed
    red = tr.redact_args('browser.type',
                         {'selector': '#p', 'value': 'v' * 400,
                          'password': 'hunter2', 'api_key': 'sk-x'})
    assert red['password'] == '<redacted>'
    assert red['api_key'] == '<redacted>'
    assert len(red['value']) < 400 and '…' in red['value']
    assert 'hunter2' not in str(red)


# --------------------------------------------------------------------------- #
# Form Intelligence Engine: schema normalization
# --------------------------------------------------------------------------- #
def test_form_schema_normalization():
    schema = form_intelligence.build_schema(
        url='https://x.test/form', title='Team Survey',
        questions=[{'text': 'Which track?', 'type': 'radio', 'required': True,
                    'options': ['Robotics', 'Cloud']},
                   {'text': 'Comments', 'type': 'short_text'}])
    assert schema['submission_enabled'] is False
    assert schema['mode'] == 'read_only'
    assert schema['source'] == 'page'
    assert schema['questions'][0]['type'] == 'multiple_choice'
    assert schema['questions'][1]['type'] == 'short_answer'
    assert schema['questions'][1]['required'] is False
    assert schema['questions'][1]['id'] == 'q_2'
    assert schema['form_id'].startswith('form_')

    inspector = {'title': 'Tech Assessment',
                 'fields': [{'id': 'q_1', 'section_id': 'section_1',
                             'text': 'Pick one', 'type': 'dropdown',
                             'required': True, 'options': ['A', 'B'],
                             'supported': True}],
                 'sections': ['section_1'], 'scope': 'read-only'}
    schema2 = form_intelligence.schema_from_inspector(
        inspector, 'https://docs.google.com/forms/d/abc')
    assert schema2['source'] == 'google_forms'
    assert schema2['questions'][0]['type'] == 'dropdown'
    assert schema2['submission_enabled'] is False


def test_shared_context_extracted_once_and_distributed(store, agents,
                                                       monkeypatch):
    calls = []

    def fake_extract(url, **kwargs):
        calls.append(url)
        return form_intelligence.build_schema(
            url=url, title='Team Form',
            questions=[{'text': 'Q1', 'type': 'radio', 'options': ['a', 'b']}])

    monkeypatch.setattr(form_intelligence, 'extract', fake_extract)
    first = form_intelligence.extract_once(store, 'https://forms.test/team',
                                           kind='form', agent_id=agents[0])
    second = form_intelligence.extract_once(store, 'https://forms.test/team',
                                            kind='form', agent_id=agents[1])
    assert len(calls) == 1, 'one extraction serves the whole team'
    assert first['reused'] is False
    assert second['reused'] is True
    assert second['extraction_count'] == 2
    assert second['payload']['questions'][0]['text'] == 'Q1'
    listed = form_intelligence.list_shared_context(store)
    assert listed and listed[0]['id'] == second['id']


def test_runtime_distributes_shared_context(store, agents, tmp_path,
                                            monkeypatch):
    calls = []

    def fake_extract(url, **kwargs):
        calls.append(url)
        return form_intelligence.build_schema(
            url=url, title='Team Form',
            questions=[{'text': 'Q1', 'type': 'radio', 'options': ['a', 'b']},
                       {'text': 'Q2', 'type': 'short_text'}])

    monkeypatch.setattr(form_intelligence, 'extract', fake_extract)
    runtime = make_runtime(store, make_browsers(tmp_path), [
        {'type': 'final', 'summary': 'Analysis A', 'declared': 'completed'},
        {'type': 'final', 'summary': 'Analysis B', 'declared': 'completed'},
    ])
    url = 'https://forms.test/shared'
    ex1 = runtime.create(agents[0], f'Analyze {url}', url=url)
    ex2 = runtime.create(agents[1], f'Analyze {url}', url=url)
    r1 = runtime.run(ex1['id'])
    r2 = runtime.run(ex2['id'])

    assert len(calls) == 1, 'both agents shared a single extraction'
    assert r1['shared_context_id'] == r2['shared_context_id']
    context = form_intelligence.get_shared_context(store, r1['shared_context_id'])
    assert context['extraction_count'] == 2
    assert any(s['phase'] == 'context' and s['tool'] == 'context.extract'
               for s in r1['steps'])
    assert any(s['phase'] == 'context' and s['tool'] == 'context.reuse'
               for s in r2['steps'])
    # shared context counts as observed evidence for both agents
    assert r1['status'] == 'completed' and r2['status'] == 'completed'
    assert r1['verified'] and r2['verified']


# --------------------------------------------------------------------------- #
# API surface
# --------------------------------------------------------------------------- #
def test_executions_api_and_tool_registry(monkeypatch):
    from fastapi.testclient import TestClient
    from studio import web

    agent = web.store.add_agent({'name': 'API V7 Agent', 'role': 'QA persona'})
    queue = [{'type': 'final',
              'summary': 'API execution finished with a verified answer.',
              'declared': 'completed'}]
    monkeypatch.setattr(web.agent_runtime, 'client_factory',
                        lambda: ScriptedClient(queue))
    try:
        with TestClient(web.app) as client:
            started = client.post('/api/executions', json={
                'objective': 'Prove the V7 execution API works end to end.',
                'agent_ids': [agent['id']], 'title': 'V7 API test',
                'share_context': False})
            assert started.status_code == 202, started.text
            execution = started.json()['executions'][0]
            assert execution['status'] in ('queued', 'planning', 'running',
                                           'completed')
            # poll the background run to completion
            detail = execution
            deadline = time.time() + 15
            while time.time() < deadline:
                detail = client.get(
                    f"/api/executions/{execution['id']}").json()
                if detail['status'] in ar.TERMINAL_STATUSES:
                    break
                time.sleep(0.1)
            assert detail['status'] == 'completed', detail
            assert detail['verified'] is True
            assert any(s['phase'] == 'verify' for s in detail['steps'])
            # listing + filtering
            listing = client.get('/api/executions',
                                 params={'agent_id': agent['id']}).json()
            assert any(e['id'] == execution['id']
                       for e in listing['executions'])
            assert 'completed' in listing['statuses']
            # cancel of a finished execution conflicts (409)
            conflict = client.post(f'/api/executions/{execution["id"]}/cancel')
            assert conflict.status_code == 409
            # unknown execution → 404
            assert client.get('/api/executions/exec_nope').status_code == 404
            # tool registry with per-agent grants
            tools = client.get('/api/tools',
                               params={'agent_id': agent['id']}).json()
            names = {t['name'] for t in tools['tools']}
            assert {'browser.open', 'form.extract', 'memory.write',
                    'notebook.write', 'learning.record'} <= names
            by_name = {t['name']: t for t in tools['tools']}
            assert by_name['browser.open']['granted'] is True
            assert by_name['form.submit']['granted'] is False
            assert by_name['form.submit']['scope'] == 'EXTERNAL'
            # second execution for a busy agent → 409
            queue.append({'type': 'final', 'summary': 'x', 'declared': None})
            web.agent_runtime.create(agent['id'], 'hold the slot')
            dup = client.post('/api/executions', json={
                'objective': 'conflict test', 'agent_ids': [agent['id']],
                'share_context': False})
            assert dup.status_code == 409
    finally:
        # remove this test's execution rows and archive the agent so the
        # shared pytest DB never accumulates duplicate active agent names
        with web.store.connection() as db:
            db.execute('DELETE FROM execution_steps WHERE execution_id IN '
                       '(SELECT id FROM agent_executions WHERE agent_id=?)',
                       (agent['id'],))
            db.execute('DELETE FROM agent_executions WHERE agent_id=?',
                       (agent['id'],))
        web.store.set_agent_status(agent['id'], 'archived')


# --------------------------------------------------------------------------- #
# Browser-backed tests (real Chromium, offline data: fixture)
# --------------------------------------------------------------------------- #
FIXTURE_HTML = """<!doctype html>
<html><head><title>Team Knowledge Survey</title>
<meta name="description" content="Synthetic assessment form."></head>
<body>
<h1>Team Knowledge Survey</h1>
<p>Assess the team's technical knowledge. Synthetic test form.</p>
<form>
<fieldset><legend>Basics</legend>
<label for="q1">Which track do you work on?</label>
<select id="q1" name="track" required>
  <option value="">Choose</option><option>Robotics</option><option>Cloud</option>
</select>
<label><input type="radio" name="hours" value="5" required> 5 hours</label>
<label><input type="radio" name="hours" value="10"> 10 hours</label>
</fieldset>
<fieldset><legend>Details</legend>
<label for="q3">Comments</label>
<textarea id="q3" name="comments" maxlength="500"></textarea>
<label><input type="checkbox" name="tools" value="Python"> Python</label>
<label><input type="checkbox" name="tools" value="Docker"> Docker</label>
</fieldset>
</form></body></html>"""


def fixture_url():
    return 'data:text/html;charset=utf-8,' + quote(FIXTURE_HTML)


@pytest.mark.browser
def test_form_intelligence_extracts_local_fixture(tmp_path):
    browsers = make_browsers(tmp_path)
    url = fixture_url()
    try:
        schema = form_intelligence.extract(url, browsers=browsers,
                                           agent_id='fixture-agent')
    finally:
        browsers.close('fixture-agent')

    assert schema['title'] == 'Team Knowledge Survey'
    assert schema['submission_enabled'] is False
    assert schema['mode'] == 'read_only'
    questions = schema['questions']
    assert len(questions) >= 4
    assert all(q['supported'] for q in questions)

    track = next(q for q in questions if 'Which track' in q['text'])
    assert track['type'] == 'dropdown'
    assert 'Robotics' in track['options'] and 'Cloud' in track['options']
    assert track['required'] is True

    hours = next(q for q in questions
                 if q['type'] == 'multiple_choice' and '5 hours' in q['options'])
    assert hours['required'] is True

    tools = next(q for q in questions if 'Python' in (q.get('options') or []))
    assert tools['type'] == 'checkboxes'
    assert 'Docker' in tools['options']

    comments = next(q for q in questions if 'Comments' in q['text'])
    assert comments['type'] == 'paragraph'
    assert comments['constraints'].get('max_length') == 500

    assert len(schema['sections']) >= 2, 'fieldsets become sections'


@pytest.mark.browser
def test_runtime_opens_url_extracts_form_and_verifies(store, agents, tmp_path):
    url = fixture_url()
    browsers = make_browsers(tmp_path)
    runtime = ar.AgentRuntime(store, provider=None, browsers=browsers,
                              settings=RuntimeSettings())
    runtime.client_factory = lambda: ScriptedClient([
        {'type': 'tool', 'name': 'browser.open', 'args': {'url': url}},
        {'type': 'tool', 'name': 'form.extract', 'args': {}},
        {'type': 'final',
         'summary': 'Form has a required track dropdown and hours radio.',
         'declared': 'completed'},
    ])
    created = runtime.create(
        agents[0], f'Open {url} and extract the form questions.', url=url,
        share_context=False,
        verification={'checks': [{'type': 'url_opened'},
                                 {'type': 'form_extracted', 'min_questions': 3}]})
    try:
        result = runtime.run(created['id'])
    finally:
        browsers.close(agents[0])

    assert result['status'] == 'completed', result['result']
    assert result['verified'] is True
    tools = [s['tool'] for s in result['steps'] if s['phase'] == 'tool']
    assert 'browser.open' in tools and 'form.extract' in tools
    form_step = next(s for s in result['steps'] if s['tool'] == 'form.extract')
    assert len(form_step['observation']['result']['questions']) >= 3
    open_step = next(s for s in result['steps'] if s['tool'] == 'browser.open')
    assert open_step['observation']['result']['url'].startswith('data:text/html')
    assert result['protocol'] in ('native', 'structured')
    # a screenshot step is available too (evidence capture)
    assert any(t == 'browser.screenshot' for t in tr.TOOLS)


@pytest.mark.browser
def test_browser_navigation_policy_blocks_foreign_hosts(store, agents,
                                                        tmp_path):
    """The backend (not the prompt) blocks a navigation to a non-allowlisted
    host: the session allow-list is derived from the task URL only."""
    browsers = make_browsers(tmp_path)
    runtime = ar.AgentRuntime(store, provider=None, browsers=browsers,
                              settings=RuntimeSettings())
    allowed = fixture_url()
    runtime.client_factory = lambda: ScriptedClient([
        {'type': 'tool', 'name': 'browser.open', 'args': {'url': allowed}},
        {'type': 'tool', 'name': 'browser.open',
         'args': {'url': 'https://evil.example/steal'}},
        {'type': 'final', 'summary': 'stopped at the policy boundary',
         'declared': 'blocked'},
    ])
    created = runtime.create(agents[0], 'Open the local fixture.', url=allowed,
                             share_context=False)
    try:
        result = runtime.run(created['id'])
    finally:
        browsers.close(agents[0])
    blocked = [s for s in result['steps']
               if s['tool'] == 'browser.open' and s['status'] == 'blocked']
    assert blocked, 'foreign host navigation blocked by NavigationPolicy'
    assert 'allow-listed' in blocked[0]['observation'].get('error', '')
    assert result['status'] != 'completed'
