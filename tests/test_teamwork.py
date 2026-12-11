"""Teamwork, digital board, auto-work scheduler and settings persistence.

Covers the second feature wave:
- LLM provider settings survive a restart (same DB, new manager instance)
- team tasks: all agents work together on one task (assignments, honest
  contributions, shared report via the approval workflow, cancellation)
- digital board: monitoring columns, latest actions, current tasks
- scheduler: agents activate on start, learn on fair rotation, recover stale
  state, never interfere with human-driven work, toggle on/off

No network, no browser, no real LLM: learning cycles use the local
deterministic executor and team contributions are labeled
``local_deterministic``.
"""
import pytest

from studio import room_engine, scheduler, teamwork
from studio.config import SettingsManager
from studio.core import Store
from studio.models import ProviderSettings
from studio.room_errors import RoomError


@pytest.fixture()
def store(tmp_path):
    return Store(tmp_path / 'team.sqlite3')


@pytest.fixture()
def agents(store):
    ids = []
    for name, role in (('Atlas', 'Browser Automation Agent'),
                       ('Nova', 'Cloud Engineering QA'),
                       ('Pixel', 'Data Science QA')):
        item = store.add_agent({'name': name, 'role': role})
        room_engine.provision_agent(store, item['id'])
        ids.append(item['id'])
    return ids


# --------------------------------------------------------------------------- #
# LLM endpoint settings persist across a restart
# --------------------------------------------------------------------------- #
def test_provider_settings_survive_restart(tmp_path):
    db = tmp_path / 'persist.sqlite3'
    settings = ProviderSettings(endpoint='http://127.0.0.1:9999/v1',
                                model='restart-model', timeout=42.0,
                                max_retries=3, temperature=0.7)
    SettingsManager(Store(db)).set_provider(settings, api_key='sk-RESTART-KEY')

    # "restart": brand-new Store + SettingsManager over the same file
    reloaded, key = SettingsManager(Store(db)).get_provider()
    assert reloaded.endpoint == 'http://127.0.0.1:9999/v1'
    assert reloaded.model == 'restart-model'
    assert reloaded.timeout == 42.0
    assert reloaded.max_retries == 3
    assert reloaded.temperature == 0.7
    assert reloaded.has_key is True
    assert key == 'sk-RESTART-KEY', 'key must decrypt after restart'
    # and the key is never stored in plaintext
    with Store(db).connection() as conn:
        row = conn.execute(
            "SELECT value FROM studio_settings WHERE key='provider.api_key'"
        ).fetchone()
    assert 'sk-RESTART-KEY' not in row['value']


def test_provider_roundtrip_through_api():
    """The LLM endpoint settings survive PUT -> GET (and are restored)."""
    from fastapi.testclient import TestClient
    from studio import web

    original = web.provider.snapshot()
    with TestClient(web.app) as client:
        try:
            saved = client.put('/api/settings/provider', json={
                'endpoint': 'http://127.0.0.1:9999/v1',
                'model': 'roundtrip-model', 'timeout': 55.0,
                'max_retries': 4, 'temperature': 0.2})
            assert saved.status_code == 200, saved.text
            loaded = client.get('/api/settings/provider').json()
            assert loaded['endpoint'] == 'http://127.0.0.1:9999/v1'
            assert loaded['model'] == 'roundtrip-model'
            assert loaded['timeout'] == 55.0
            assert loaded['max_retries'] == 4
            # a "restart" inside the same DB: fresh manager reads it back
            from studio.config import SettingsManager
            reloaded, _ = SettingsManager(web.store).get_provider()
            assert reloaded.endpoint == 'http://127.0.0.1:9999/v1'
            assert reloaded.model == 'roundtrip-model'
        finally:
            web.provider.apply(original, api_key=None)


# --------------------------------------------------------------------------- #
# Migration v3
# --------------------------------------------------------------------------- #
def test_migration_v3_creates_team_tables(store):
    with store.connection() as db:
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        version = db.execute(
            "SELECT value FROM studio_settings WHERE key='schema_version'"
        ).fetchone()[0]
    assert {'team_tasks', 'team_task_assignments', 'auto_work_log'} <= tables
    assert int(version) >= 3


# --------------------------------------------------------------------------- #
# Team tasks — all agents work together
# --------------------------------------------------------------------------- #
def test_team_task_creation_assigns_every_agent(store, agents):
    task = teamwork.create_task(
        store, 'Ship release checklist',
        'Run the full QA checklist for the release', agents,
        auto_work=False)
    assert task['status'] == 'open'
    assert len(task['assignments']) == 3
    assert all(a['status'] == 'pending' for a in task['assignments'])
    assert task['progress'] == {'total': 3, 'completed': 0, 'pct': 0}
    # every agent got a system-originated delegation message
    for agent_id in agents:
        inbox = teamwork.collaboration.list_messages(store, agent_id, 'inbox')
        assert any(m['subject'] == 'Team task: Ship release checklist'
                   for m in inbox)


def test_team_task_validation(store, agents):
    with pytest.raises(RoomError) as exc:
        teamwork.create_task(store, '', 'objective', agents, auto_work=False)
    assert exc.value.kind == 'invalid'
    with pytest.raises(RoomError) as exc:
        teamwork.create_task(store, 'title', 'objective', [], auto_work=False)
    assert exc.value.kind == 'invalid'
    with pytest.raises(RoomError) as exc:
        teamwork.create_task(store, 'title', 'objective',
                             ['does-not-exist'], auto_work=False)
    assert exc.value.kind == 'not_found'
    with pytest.raises(RoomError) as exc:
        teamwork.create_task(store, 'title', 'objective',
                             agents + ['does-not-exist'] * 8, auto_work=False)
    assert exc.value.kind in ('invalid', 'not_found')
    # archived agents cannot be assigned
    store.set_agent_status(agents[0], 'archived')
    with pytest.raises(RoomError) as exc:
        teamwork.create_task(store, 'title', 'objective', [agents[0]],
                             auto_work=False)
    assert exc.value.kind == 'invalid'


def test_team_task_collaboration_completes(store, agents):
    task = teamwork.create_task(
        store, 'Cross-team review',
        'Review the form QA pipeline together', agents, auto_work=False)
    # synchronous collaboration (the API wraps this in a thread)
    done = teamwork.work_task(store, task['id'])
    assert done['status'] == 'completed'
    assert done['progress']['completed'] == 3
    for assignment in done['assignments']:
        assert assignment['status'] == 'completed'
        assert assignment['contribution'], 'each agent must contribute'
        assert assignment['source'] == 'local_deterministic'
        assert assignment['completed_at']
    # agents are freed back to idle
    for agent_id in agents:
        assert room_engine.get_room(store, agent_id)['room_status'] == 'idle'
    # one shared-knowledge report was proposed (pending approval, not visible)
    from studio import collaboration
    assert collaboration.list_knowledge(store, 'approved') == []
    pending = collaboration.list_knowledge(store, 'pending')
    report = next(k for k in pending
                  if k['title'].startswith('Team task report:'))
    assert 'Cross-team review' in report['title']
    assert 'Review the form QA pipeline together' in report['content']
    assert all((store.get_agent(a)['name'] in report['content'])
               for a in agents), 'every contribution appears in the report'


def test_team_task_manual_completion_and_conflicts(store, agents):
    task = teamwork.create_task(
        store, 'Manual task', 'objective', agents[:2], auto_work=False)
    # agent 1 completes via the explicit API path
    updated = teamwork.complete_assignment(
        store, task['id'], agents[0], 'Analysed the pipeline; no blockers.')
    assert updated['assignments'][0]['status'] == 'completed'
    assert updated['status'] == 'in_progress'
    # empty contribution refused
    with pytest.raises(RoomError) as exc:
        teamwork.complete_assignment(store, task['id'], agents[1], '   ')
    assert exc.value.kind == 'invalid'
    # unknown assignment
    with pytest.raises(RoomError) as exc:
        teamwork.set_assignment_status(store, task['id'], 'ghost', 'working')
    assert exc.value.kind == 'not_found'
    # second agent completes -> task completes
    final = teamwork.complete_assignment(
        store, task['id'], agents[1], 'Validated the other half.')
    assert final['status'] == 'completed'
    # frozen: further assignment changes refused
    with pytest.raises(RoomError) as exc:
        teamwork.set_assignment_status(store, task['id'], agents[0], 'working')
    assert exc.value.kind == 'conflict'
    # completed tasks cannot be cancelled
    with pytest.raises(RoomError) as exc:
        teamwork.cancel_task(store, task['id'])
    assert exc.value.kind == 'conflict'


def test_team_task_cancel(store, agents):
    task = teamwork.create_task(
        store, 'Doomed task', 'objective', agents, auto_work=False)
    cancelled = teamwork.cancel_task(store, task['id'])
    assert cancelled['status'] == 'cancelled'
    assert all(a['status'] == 'declined'
               for a in cancelled['assignments'] if a['status'] != 'completed')
    # work_task on a cancelled task is a no-op
    assert teamwork.work_task(store, task['id'])['status'] == 'cancelled'


def test_team_task_auto_work_via_api():
    """POST /api/room/team-tasks with auto_work runs collaboration in the
    background and the task reaches 'completed' (all agents contributed)."""
    import time

    from fastapi.testclient import TestClient
    from studio import web

    with TestClient(web.app) as client:
        created = client.post('/api/agents', json={
            'name': 'AutoWorker A', 'role': 'QA'})
        agent_a = created.json()['id']
        created = client.post('/api/agents', json={
            'name': 'AutoWorker B', 'role': 'QA'})
        agent_b = created.json()['id']
        try:
            response = client.post('/api/room/team-tasks', json={
                'title': 'API auto work', 'objective': 'Prove collaboration',
                'agent_ids': [agent_a, agent_b], 'auto_work': True})
            assert response.status_code == 201, response.text
            task_id = response.json()['id']
            # background thread works the task; poll until it finishes
            deadline = time.time() + 15
            task = response.json()
            while time.time() < deadline:
                task = client.get(f'/api/room/team-tasks/{task_id}').json()
                if task['status'] == 'completed':
                    break
                time.sleep(0.3)
            assert task['status'] == 'completed', task['status']
            assert task['progress']['completed'] == 2
            assert all(a['contribution'] for a in task['assignments'])
            # the board reflects it
            board = client.get('/api/room/board').json()
            assert any(t['id'] == task_id for t in board['finished_tasks'])
        finally:
            # the pytest DB is shared across runs: archive the created agents
            # so duplicate active names never accumulate
            for agent_id in (agent_a, agent_b):
                web.store.set_agent_status(agent_id, 'archived')


# --------------------------------------------------------------------------- #
# Digital board
# --------------------------------------------------------------------------- #
def test_board_shows_status_columns_and_history(store, agents):
    board = room_engine.board(store)
    keys = [c['key'] for c in board['columns']]
    assert keys == list(room_engine.ROOM_STATUSES)
    assert all(c['label'] for c in board['columns'])
    assert len(board['cards']) == 3
    card = next(c for c in board['cards'] if c['agent_id'] == agents[0])
    for field in ('name', 'role', 'status', 'level', 'memories',
                  'notebook_entries', 'skills_active', 'last_action',
                  'last_active_at', 'current_task'):
        assert field in card
    assert card['skills_active'] == 16
    assert card['current_task'] is None
    assert 'monitor' in board and board['monitor']['agents'] == 3
    assert isinstance(board['recent_done'], list)
    # provisioning history lives in the per-agent audit; the board's
    # recent_done shows non-provisioning activity once agents do things
    room_engine.set_status(store, agents[0], 'working')
    board = room_engine.board(store)
    assert any(e['action'] == 'identity.update' for e in board['recent_done'])
    assert all('ts' in e and 'action' in e for e in board['recent_done'])


def test_board_tracks_team_task_progress(store, agents):
    room_engine.set_status(store, agents[0], 'working')  # human-driven work
    board = room_engine.board(store)
    working = next(c for c in board['cards']
                   if c['agent_id'] == agents[0])
    assert working['status'] == 'working'
    assert working['current_task'] is None  # not part of a team task

    task = teamwork.create_task(store, 'Board task', 'objective',
                                agents[1:], auto_work=False)
    teamwork.set_assignment_status(store, task['id'], agents[1], 'working')
    board = room_engine.board(store)
    card = next(c for c in board['cards'] if c['agent_id'] == agents[1])
    assert card['current_task']['title'] == 'Board task'
    assert card['current_task']['assignment'] == 'working'
    active = next(t for t in board['team_tasks'] if t['id'] == task['id'])
    assert active['progress']['total'] == 2
    # human-driven 'working' agent was NOT touched by the board
    untouched = next(c for c in board['cards']
                     if c['agent_id'] == agents[0])
    assert untouched['status'] == 'working'


# --------------------------------------------------------------------------- #
# Auto-work scheduler
# --------------------------------------------------------------------------- #
def test_scheduler_tick_activates_and_rotates_agents(store, agents):
    worker = scheduler.AutoWorker(store, interval_s=60, max_per_tick=1)
    first = worker.tick()
    assert len(first['worked']) == 1
    winner = first['worked'][0]['agent_id']
    # the agent learned: episodic memory + audit + log row
    from studio import memory_engine
    episodic = memory_engine.list_memories(store, winner, kind='episodic')
    assert episodic and 'Learning cycle' in episodic[0]['content']
    with store.connection() as db:
        actions = {r['action'] for r in db.execute(
            "SELECT action FROM agent_audit WHERE agent_id=?", (winner,))}
        log_rows = db.execute(
            'SELECT COUNT(*) FROM auto_work_log').fetchone()[0]
    assert 'auto.work' in actions
    assert log_rows == 1
    # back to idle after work
    assert room_engine.get_room(store, winner)['room_status'] == 'idle'
    # fair rotation: next tick picks a different agent
    second = worker.tick()
    assert len(second['worked']) == 1
    assert second['worked'][0]['agent_id'] != winner
    status = worker.status()
    assert status['tick_count'] == 2
    assert status['worked_total'] == 2
    assert status['mode'] == 'local_deterministic'


def test_scheduler_never_touches_busy_agents(store, agents):
    room_engine.set_status(store, agents[0], 'working')   # human-driven
    room_engine.set_status(store, agents[1], 'learning')  # human-driven
    worker = scheduler.AutoWorker(store, max_per_tick=5)
    result = worker.tick()
    # only the third (idle) agent is picked
    assert [w['agent_id'] for w in result['worked']] == [agents[2]]
    assert room_engine.get_room(store, agents[0])['room_status'] == 'working'
    assert room_engine.get_room(store, agents[1])['room_status'] == 'learning'


def test_scheduler_recovers_stale_state(store, agents):
    import uuid
    with store.connection() as db:
        db.execute("UPDATE agent_rooms SET room_status='working' "
                   "WHERE agent_id=?", (agents[0],))
        db.execute(
            """INSERT INTO team_tasks
               (id,title,objective,status,created_by,auto_work,
                created_at,updated_at)
               VALUES (?,'stale','o','in_progress','human',1,?,?)""",
            (str(uuid.uuid4()), '2026-01-01T00:00:00+00:00',
             '2026-01-01T00:00:00+00:00'))
        task_id = db.execute(
            "SELECT id FROM team_tasks WHERE title='stale'").fetchone()[0]
        db.execute(
            """INSERT INTO team_task_assignments
               (id,task_id,agent_id,status,updated_at)
               VALUES (?,?,?,'working',?)""",
            (str(uuid.uuid4()), task_id, agents[1], '2026-01-01T00:00:00+00:00'))
    worker = scheduler.AutoWorker(store)
    recovered = worker._recover_stale_state()
    assert recovered['rooms'] == 1
    assert recovered['assignments'] == 1
    assert room_engine.get_room(store, agents[0])['room_status'] == 'idle'
    with store.connection() as db:
        status = db.execute(
            'SELECT status FROM team_task_assignments WHERE task_id=?',
            (task_id,)).fetchone()[0]
    assert status == 'accepted'  # resumable, not lost


def test_scheduler_start_stop_toggle(store, agents):
    worker = scheduler.AutoWorker(store, interval_s=3600)
    try:
        status = worker.start()
        assert status['running'] is True
        off = worker.set_enabled(False)
        assert off['enabled'] is False
        on = worker.set_enabled(True)
        assert on['enabled'] is True
    finally:
        stopped = worker.stop()
    assert stopped['running'] is False
    # env kill-switch
    import os
    os.environ['STUDIO_AUTO_WORK'] = '0'
    try:
        disabled = scheduler.AutoWorker(store, interval_s=3600)
        assert disabled.start()['enabled'] is False
        disabled.stop()
    finally:
        del os.environ['STUDIO_AUTO_WORK']


def test_scheduler_records_skips_without_stalling(store, agents):
    # A RoomError inside one agent's work must rotate past, not stall.
    from studio import learning_engine
    original = learning_engine.run_cycle

    def exploding(*args, **kwargs):
        raise RoomError('limit_reached', 'Memory namespace is full')

    learning_engine.run_cycle = exploding
    try:
        worker = scheduler.AutoWorker(store, max_per_tick=3)
        result = worker.tick()
    finally:
        learning_engine.run_cycle = original
    assert len(result['skipped']) >= 1
    assert 'full' in result['skipped'][0]['reason']
    # the failed agent went back to idle and a skip row was recorded
    assert room_engine.get_room(store, result['skipped'][0]['agent_id'])[
        'room_status'] == 'idle'
    with store.connection() as db:
        skips = db.execute(
            "SELECT COUNT(*) FROM auto_work_log WHERE kind='skip'"
        ).fetchone()[0]
    assert skips >= 1
