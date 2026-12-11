"""Agent Room tests: identity, memory, notebook, permissions, skills,
learning lifecycle, collaboration, secrets, arena authorization gate.

Uses a fresh Store per test (isolated SQLite) and a mocked LLM client —
no network, no browser. The arena external-submission gate is asserted to
stay 501 for unauthorized URLs (the documented safety property).
"""
import json

import pytest

from studio import arena
from studio import (audit_engine, collaboration, learning_engine,
                    memory_engine, notebook_engine, permission_engine,
                    room_engine, secrets_manager, skill_engine, skill_runtime)
from studio.core import Store
from studio.genuine import GenuineError, submit_external
from studio.room_errors import RoomError


@pytest.fixture()
def store(tmp_path):
    return Store(tmp_path / 'room.sqlite3')


@pytest.fixture()
def agent(store):
    item = store.add_agent({'name': 'Atlas', 'role': 'Browser Automation Agent',
                            'description': 'Precise and methodical'})
    room_engine.provision_agent(store, item['id'])
    return item['id']


# --------------------------------------------------------------------------- #
# Identity / room provisioning
# --------------------------------------------------------------------------- #
def test_provisioning_is_idempotent(store, agent):
    first = room_engine.provision_agent(store, agent)
    second = room_engine.provision_agent(store, agent)
    assert first['skills'] == 16 and second['skills'] == 16
    skills = skill_engine.list_skills(store, agent)
    assert len(skills) == 16, 'default skills must not duplicate'
    assert all(s['status'] == 'active' for s in skills)
    scopes = permission_engine.get_scopes(store, agent)
    assert scopes['READ'] and scopes['WRITE'] and scopes['BROWSER']
    assert not scopes['EXTERNAL'] and not scopes['SYSTEM'] and not scopes['ADMIN']


def test_identity_persists_and_versions(store, agent):
    room = room_engine.get_room(store, agent)
    assert room['room_status'] == 'idle'
    assert room['memory_namespace'] == f'memory:{agent}'
    updated = room_engine.update_identity(store, agent, objective='Fill forms',
                                          status='working')
    assert updated['objective'] == 'Fill forms'
    assert updated['room_status'] == 'working'
    assert updated['version'] == room['version'] + 1
    # invalid status rejected
    with pytest.raises(RoomError) as exc:
        room_engine.update_identity(store, agent, status='on_fire')
    assert exc.value.kind == 'invalid'


def test_dashboard_shape(store, agent):
    dash = room_engine.dashboard(store)
    assert dash['totals']['agents'] >= 1
    row = next(r for r in dash['rooms'] if r['agent_id'] == agent)
    assert row['skills_active'] == 16
    assert row['level'] in permission_engine.LEVELS
    assert 'recent_activity' in dash


# --------------------------------------------------------------------------- #
# Memory engine
# --------------------------------------------------------------------------- #
def test_memory_crud_versioning_and_flagging(store, agent):
    mem = memory_engine.add_memory(store, agent, 'episodic',
                                   'Login form uses dynamic ids',
                                   source='task:42', confidence=0.8)
    assert mem['version'] == 1 and mem['flagged'] is False
    updated = memory_engine.update_memory(store, mem['id'],
                                          content='Role selectors work better',
                                          change_note='corrected after test')
    assert updated['version'] == 2
    history = memory_engine.memory_history(store, mem['id'])
    assert len(history) == 2
    assert history[0]['change_note'] == 'created'
    flagged = memory_engine.flag_memory(store, mem['id'], 'outdated')
    assert flagged['flagged'] is True and flagged['flag_reason'] == 'outdated'
    # flagged entries excluded by default search
    assert memory_engine.list_memories(store, agent,
                                       include_flagged=False) == []
    assert len(memory_engine.list_memories(store, agent)) == 1
    cleared = memory_engine.unflag_memory(store, mem['id'])
    assert cleared['flagged'] is False


def test_memory_validation_and_ownership(store, agent):
    with pytest.raises(RoomError) as exc:
        memory_engine.add_memory(store, agent, 'telepathy', 'content')
    assert exc.value.kind == 'invalid'
    with pytest.raises(RoomError):
        memory_engine.add_memory(store, agent, 'long_term', '   ')
    # another agent's namespace never sees it
    other = store.add_agent({'name': 'Other', 'role': 'QA'})['id']
    memory_engine.add_memory(store, other, 'long_term', 'other secret fact')
    assert memory_engine.list_memories(store, other) != \
        memory_engine.list_memories(store, agent)
    assert all(m['agent_id'] == other
               for m in memory_engine.list_memories(store, other))


def test_shared_memory_visibility(store, agent):
    memory_engine.add_memory(store, agent, 'shared', 'Approved finding')
    memory_engine.add_memory(store, agent, 'long_term', 'Private fact')
    shared = memory_engine.shared_memories(store)
    assert len(shared) == 1 and shared[0]['content'] == 'Approved finding'


# --------------------------------------------------------------------------- #
# Notebook engine
# --------------------------------------------------------------------------- #
def test_notebook_has_ten_sections(store, agent):
    assert len(notebook_engine.NOTEBOOK_SECTIONS) == 10
    sections = notebook_engine.NOTEBOOK_SECTIONS
    entry = notebook_engine.add_entry(store, agent, 'observations',
                                      'Observation #42',
                                      'Dynamic ids; prefer role selectors.')
    assert entry['visibility'] == 'private'
    listed = notebook_engine.list_entries(store, agent, section='observations')
    assert len(listed) == 1
    updated = notebook_engine.update_entry(store, entry['id'],
                                           body='Updated lesson')
    assert updated['body'] == 'Updated lesson'
    summary = notebook_engine.notebook_summary(store, agent)
    assert summary['total'] == 1 and summary['observations'] == 1
    with pytest.raises(RoomError) as exc:
        notebook_engine.add_entry(store, agent, 'dream_journal', 'x', 'y')
    assert exc.value.kind == 'invalid'
    notebook_engine.delete_entry(store, entry['id'])
    assert notebook_engine.list_entries(store, agent) == []


# --------------------------------------------------------------------------- #
# Permission engine
# --------------------------------------------------------------------------- #
def test_default_profile_and_levels(store, agent):
    scopes = permission_engine.get_scopes(store, agent)
    assert permission_engine.level_of(scopes) == 'L2'  # READ/WRITE/BROWSER
    permission_engine.require_scope(store, agent, 'BROWSER')  # no raise
    with pytest.raises(RoomError) as exc:
        permission_engine.require_scope(store, agent, 'EXTERNAL')
    assert exc.value.kind == 'forbidden'
    with pytest.raises(RoomError):
        permission_engine.require_scope(store, agent, 'ADMIN')


def test_agents_cannot_self_elevate(store, agent):
    with pytest.raises(RoomError) as exc:
        permission_engine.set_scopes(store, agent, {'EXTERNAL': True},
                                     actor=agent)
    assert exc.value.kind == 'self_elevation'
    # still not granted
    assert permission_engine.get_scopes(store, agent)['EXTERNAL'] is False
    # admin grant works and is reflected
    after = permission_engine.set_scopes(store, agent, {'EXTERNAL': True},
                                         actor='admin')
    assert after['EXTERNAL'] is True
    permission_engine.require_scope(store, agent, 'EXTERNAL')


def test_level_gate_blocks_lower_authority(store, agent):
    with pytest.raises(RoomError) as exc:
        permission_engine.require_level(store, agent, 'L5')
    assert exc.value.kind == 'forbidden'
    permission_engine.require_level(store, agent, 'L2')  # no raise


# --------------------------------------------------------------------------- #
# Skill engine: defaults, lifecycle, no permission bypass
# --------------------------------------------------------------------------- #
def test_sixteen_default_skills_have_schemas(store, agent):
    skills = skill_engine.list_skills(store, agent)
    assert len(skills) == 16
    for s in skills:
        assert isinstance(s['input_schema'], dict)
        assert isinstance(s['output_schema'], dict) and s['output_schema']
        assert s['required_permissions']
        assert 1 <= s['timeout_s'] <= 600
        assert s['skill_type'] == 'default'
    keys = {s['skill_key'] for s in skills}
    assert keys == skill_engine.SKILL_KEYS


def test_learned_skill_lifecycle(store, agent):
    proposal = skill_engine.propose_skill(store, agent, {
        'skill_key': 'universal_form_filler',
        'name': 'Universal Form Filler',
        'description': 'Detect and populate authorized form fields.',
        'steps': ['Observe the page', 'Detect fields', 'Populate',
                  'Validate', 'Request approval'],
        'required_permissions': ['BROWSER', 'READ'],
        'timeout_s': 120})
    assert proposal['status'] == 'proposed'
    assert proposal['skill_type'] == 'learned'
    validated = skill_engine.validate_skill(store, agent, proposal['id'])
    assert validated['status'] == 'validated'
    assert validated['validation_json']['valid'] is True
    activated = skill_engine.activate_skill(store, agent, proposal['id'])
    assert activated['status'] == 'active'
    # retire is reversible (row kept in history)
    retired = skill_engine.retire_skill(store, agent, proposal['id'])
    assert retired['status'] == 'retired'
    # activation from proposed is refused
    p2 = skill_engine.propose_skill(store, agent, {
        'skill_key': 'other_skill', 'name': 'Other',
        'description': 'd', 'steps': ['s'],
        'required_permissions': ['READ']})
    with pytest.raises(RoomError) as exc:
        skill_engine.activate_skill(store, agent, p2['id'])
    assert exc.value.kind == 'conflict'


def test_validation_rejects_unknown_and_admin_scopes(store, agent):
    bad = skill_engine.propose_skill(store, agent, {
        'skill_key': 'sneaky', 'name': 'Sneaky',
        'description': 'tries to escalate',
        'steps': ['step 1'],
        'required_permissions': ['ADMIN']})
    report = skill_engine.validate_skill(store, agent, bad['id'])
    assert report['status'] == 'proposed'  # stays proposed when invalid
    assert report['validation_json']['valid'] is False
    assert any('ADMIN' in e for e in report['validation_json']['errors'])
    with pytest.raises(RoomError) as exc:
        skill_engine.propose_skill(store, agent, {
            'skill_key': 'bogus', 'name': 'Bogus', 'description': 'd',
            'steps': ['s'], 'required_permissions': ['MIND_CONTROL']})
    assert exc.value.kind == 'invalid'


def test_skill_invocation_respects_live_scopes(store, agent):
    # remember requires WRITE (granted by default) -> works
    out = skill_runtime.invoke(store, agent, 'remember',
                               {'kind': 'semantic', 'content': 'Lesson learned'})
    assert out['status'] == 'completed'
    assert out['result']['memory_id']
    # simulate an admin revoking WRITE
    permission_engine.set_scopes(store, agent, {'WRITE': False}, actor='admin')
    with pytest.raises(RoomError) as exc:
        skill_runtime.invoke(store, agent, 'remember', {'content': 'x'})
    assert exc.value.kind == 'forbidden'
    # unknown skill
    with pytest.raises(RoomError) as exc:
        skill_runtime.invoke(store, agent, 'teleport', {})
    assert exc.value.kind == 'not_found'
    # browser skill without session -> structured session_required
    with pytest.raises(RoomError) as exc:
        skill_runtime.invoke(store, agent, 'screenshot', {})
    assert exc.value.kind == 'session_required'


def test_skill_timeout_is_enforced(store, agent, monkeypatch):
    def slow(ctx, payload):
        import time
        time.sleep(5)
        return {}
    monkeypatch.setitem(skill_runtime.HANDLERS, 'plan', slow)
    # shrink the registered timeout for this skill
    with store.connection() as db:
        db.execute("UPDATE agent_skill_registry SET timeout_s=1 "
                   "WHERE skill_key='plan'")
    with pytest.raises(RoomError) as exc:
        skill_runtime.invoke(store, agent, 'plan', {})
    assert exc.value.kind == 'skill_timeout'


# --------------------------------------------------------------------------- #
# Learning lifecycle
# --------------------------------------------------------------------------- #
def test_learning_cycle_runs_all_ten_steps(store, agent):
    report = learning_engine.run_cycle(
        store, agent, 'Fill the QA form reliably',
        executor=lambda s, a, o, p: {'ok': True,
                                     'observed': 'form filled and verified',
                                     'expected': 'form filled and verified'},
        propose={'skill_key': 'fast_form_fill', 'name': 'Fast Form Fill',
                 'description': 'Fill and verify quickly.',
                 'steps': ['observe', 'fill', 'verify'],
                 'required_permissions': ['BROWSER']},
        auto_activate=True)
    assert report['status'] == 'completed'
    assert len(report['steps']) == 10
    names = [s['name'] for s in report['steps']]
    assert names == list(learning_engine.CYCLE_STEPS)
    assert all(s['status'] in ('ok', 'skipped') for s in report['steps'])
    # learning recorded in notebook + memory
    notes = notebook_engine.list_entries(store, agent,
                                         section='learning_journal')
    assert notes and report['cycle_id'] in notes[0]['title']
    mems = memory_engine.list_memories(store, agent, kind='episodic')
    assert mems and report['cycle_id'] in mems[0]['content']
    # proposed skill was validated and (auto) activated
    assert report['proposal_id'] and report['activated_skill_id']


def test_learning_cycle_fails_before_execution_without_scope(store, agent):
    permission_engine.set_scopes(store, agent, {'WRITE': False}, actor='admin')
    report = learning_engine.run_cycle(store, agent, 'objective',
                                       required_scopes=['WRITE'])
    assert report['status'] == 'failed'
    assert report['failed_step'] == 'validate_permissions'
    # executor never ran
    assert not any(s['name'] == 'execute_observe' and s['status'] != 'failed'
                   for s in report['steps'])


def test_learning_cycle_records_mismatch_honestly(store, agent):
    report = learning_engine.run_cycle(
        store, agent, 'objective',
        executor=lambda s, a, o, p: {'ok': False, 'observed': 'differs',
                                     'expected': 'matches'})
    assert report['status'] == 'completed_with_mismatch'
    assert report['ok'] is False


# --------------------------------------------------------------------------- #
# Collaboration
# --------------------------------------------------------------------------- #
def test_shared_knowledge_requires_approval(store, agent):
    other = store.add_agent({'name': 'Reviewer', 'role': 'QA'})['id']
    entry = collaboration.propose_knowledge(store, agent, 'Finding',
                                            'Login needs role selectors')
    assert entry['status'] == 'pending'
    # pending entries are not in the default (approved) view
    assert collaboration.list_knowledge(store) == []
    # the author cannot approve their own publication
    with pytest.raises(RoomError) as exc:
        collaboration.decide_knowledge(store, entry['id'], True,
                                       decided_by=agent)
    assert exc.value.kind == 'forbidden'
    approved = collaboration.decide_knowledge(store, entry['id'], True,
                                              decided_by='admin')
    assert approved['status'] == 'approved'
    assert len(collaboration.list_knowledge(store)) == 1
    # double decision refused
    with pytest.raises(RoomError) as exc:
        collaboration.decide_knowledge(store, entry['id'], False,
                                       decided_by='admin')
    assert exc.value.kind == 'conflict'
    assert other  # reviewer exists (read happens through approved view)


def test_agent_messages_and_delegation(store, agent):
    other = store.add_agent({'name': 'Worker', 'role': 'QA'})['id']
    msg = collaboration.send_message(store, agent, other, 'Validate PR',
                                     'Please run the QA checklist.',
                                     kind='delegation')
    assert msg['status'] == 'pending'
    inbox = collaboration.list_messages(store, other, 'inbox')
    assert len(inbox) == 1 and inbox[0]['subject'] == 'Validate PR'
    outbox = collaboration.list_messages(store, agent, 'outbox')
    assert outbox[0]['id'] == msg['id']
    done = collaboration.update_message_status(store, msg['id'], 'completed')
    assert done['status'] == 'completed'
    with pytest.raises(RoomError):
        collaboration.update_message_status(store, msg['id'], 'exploded')


# --------------------------------------------------------------------------- #
# Secrets manager
# --------------------------------------------------------------------------- #
def test_secrets_are_separate_and_never_returned(store, agent):
    secrets_manager.set_secret(store, agent, 'form_token', 'sk-SUPER-SECRET')
    listed = secrets_manager.list_secrets(store, agent)
    assert listed[0]['secret_key'] == 'form_token'
    blob = json.dumps(listed)
    assert 'sk-SUPER-SECRET' not in blob, 'secret value leaked in listing'
    # stored ciphertext is not plaintext
    with store.connection() as db:
        row = db.execute('SELECT ciphertext FROM agent_secrets').fetchone()
    assert 'sk-SUPER-SECRET' not in row['ciphertext']
    # server-side reveal works for tool execution
    assert secrets_manager.reveal_secret(store, agent, 'form_token') == \
        'sk-SUPER-SECRET'
    # secrets never appear in memory/notebook listings
    assert memory_engine.list_memories(store, agent) == []


# --------------------------------------------------------------------------- #
# Audit log
# --------------------------------------------------------------------------- #
def test_audit_records_sensitive_actions(store, agent):
    permission_engine.set_scopes(store, agent, {'EXTERNAL': True},
                                 actor='admin')
    entries = audit_engine.list_audit(store, agent)
    actions = {e['action'] for e in entries}
    assert 'permissions.scopes_updated' in actions or \
           'room.provision' in actions
    assert all('ts' in e and 'action' in e for e in entries)


# --------------------------------------------------------------------------- #
# Arena: authorization registry + honest gating
# --------------------------------------------------------------------------- #
def test_arena_registry_requires_admin(store, agent):
    with pytest.raises(RoomError) as exc:
        arena.authorize_form(store, 'https://forms.gle/x', actor=agent)
    assert exc.value.kind == 'self_elevation'
    with pytest.raises(RoomError) as exc:
        arena.authorize_form(store, 'https://evil.example.com/x',
                             actor='admin')
    assert exc.value.kind == 'invalid'
    entry = arena.authorize_form(store, 'https://forms.gle/abc123',
                                 label='QA test form', actor='admin')
    assert entry['url'] == 'https://forms.gle/abc123'
    assert arena.is_authorized(store, 'https://forms.gle/abc123?usp=sharing')
    assert not arena.is_authorized(store, 'https://forms.gle/other')
    arena.revoke_form(store, 'https://forms.gle/abc123', actor='admin')
    assert not arena.is_authorized(store, 'https://forms.gle/abc123')


def test_submit_external_stays_blocked_without_registry(store):
    # No store / no authorization -> documented 501 behaviour (unit contract).
    with pytest.raises(GenuineError) as exc:
        submit_external('https://forms.gle/abc', 'approval-1')
    assert exc.value.kind == 'external_submission_blocked'
    with pytest.raises(GenuineError) as exc:
        submit_external('https://forms.gle/abc', 'approval-1', store)
    assert exc.value.kind == 'external_submission_blocked'
    assert 'authorized test form' in str(exc.value)


class RoleClient:
    def complete(self, system, prompt):
        return json.dumps({'q_name': 'Atlas', 'q_track': 'Robotics'})


def test_arena_role_answers_are_synthetic_and_labeled(store, agent):
    from studio.benchmark import default_benchmark
    schema = default_benchmark().model_dump()
    result = arena.generate_answers(store, RoleClient(), agent, schema)
    assert result['mode'] == 'arena'
    assert result['source'] == 'llm_role_synthetic'
    assert result['answers']['q_name'] == 'Atlas'
    assert set(result['sources'].values()) == {'llm_role_synthetic'}
    assert 'approval required' in result['scope']


def test_arena_submission_requires_approval_and_scope(store, agent):
    # authorized form + approval record, but approval still pending
    arena.authorize_form(store, 'https://forms.gle/qa1', actor='admin')
    from studio.genuine import create_approval, decide_approval
    from studio.benchmark import default_benchmark
    item = create_approval(store, agent, {
        'schema': default_benchmark().model_dump(), 'answers': {},
        'url': 'https://forms.gle/qa1'})
    with pytest.raises(GenuineError) as exc:
        arena.execute_submission(store, None, None, item['id'],
                                 'https://forms.gle/qa1')
    assert exc.value.kind == 'approval_required'
    decide_approval(store, item['id'], True)
    # approved but EXTERNAL scope not granted -> RoomError forbidden
    with pytest.raises(RoomError) as exc:
        arena.execute_submission(store, None, None, item['id'],
                                 'https://forms.gle/qa1')
    assert exc.value.kind == 'forbidden'
