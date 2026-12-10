"""Core tests: no real LLM endpoint needed."""
import time
from studio.core import Store, Orchestrator


class FakeClient:
    model = 'test-model'
    base_url = 'mock://local'
    def complete(self, system, user):
        assert 'fictional AI agent' in system
        assert 'Task' in user
        return 'Generated output for '+system.splitlines()[0]


def test_single_agent_bootstrap_and_tasks(tmp_path):
    db = Store(tmp_path/'test.sqlite3')
    db.seed_demo()
    assert len(db.agents()) == 1
    primary = db.agents()[0]
    assert primary['role'] == 'General AI Assistant'
    db.seed_demo()
    assert len(db.agents()) == 1
    mgr = Orchestrator(db, client=FakeClient(), max_workers=1)
    run_id = mgr.submit('Shared research', 'Task: summarize local work.', [primary['id']])
    for _ in range(150):
        data = db.run_detail(run_id)
        if data['run']['status'] in ('completed','partial','failed'):
            break
        time.sleep(.03)
    assert data['run']['status'] == 'completed'
    assert len(data['jobs']) == 1
    assert data['jobs'][0]['status'] == 'completed'
    assert len(data['jobs'][0]['events']) >= 4
    assert len(db.agent_history(primary['id'])) == 1


def test_existing_agents_archived_without_losing_history(tmp_path):
    from studio.single_agent import bootstrap_one
    db = Store(tmp_path/'historical.sqlite3')
    a = db.add_agent({'name':'Old Agent A','role':'Student'})
    b = db.add_agent({'name':'Old Agent B','role':'Student'})
    mgr = Orchestrator(db, client=FakeClient(), max_workers=1)
    run_id = mgr.submit('Historic run', 'Task: generate sample summary.', [a['id']])
    for _ in range(150):
        detail = db.run_detail(run_id)
        if detail['run']['status'] in ('completed','partial','failed'):
            break
        time.sleep(.03)
    assert detail['run']['status']=='completed'

    result = bootstrap_one(db)
    assert result['archived'] == 2
    assert len(db.agents()) == 1
    assert db.agents()[0]['name'] == 'NX Primary Agent'
    assert db.get_agent(a['id'])['name'] == 'Old Agent A'
    assert db.get_agent(b['id'])['name'] == 'Old Agent B'
    assert db.run_detail(run_id)['jobs'][0]['agent_name'] == 'Old Agent A'
    assert len(db.agent_history(a['id'])) == 1
    try:
        mgr.submit('New run', 'Task: not allowed', [a['id']])
        assert False, 'Archived agent must not receive new jobs'
    except ValueError as exc:
        assert 'Invalid agent ID' in str(exc)

    new_agent = db.add_agent({'name':'Another Agent','role':'Assistant'})
    assert len(db.agents()) == 2
    bootstrap_one(db)  # restart must not archive manually created agents
    assert len(db.agents()) == 2
    assert any(x['id'] == new_agent['id'] for x in db.agents())


def test_reject_unknown_agent(tmp_path):
    db=Store(tmp_path/'test.sqlite3')
    mgr=Orchestrator(db,client=FakeClient())
    try:
        mgr.submit('Title','Task', ['missing'])
        assert False, 'Should reject unknown IDs'
    except ValueError as exc:
        assert 'Invalid agent ID' in str(exc)
