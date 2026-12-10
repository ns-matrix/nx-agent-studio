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


def test_registry_seed_and_tasks(tmp_path):
    db = Store(tmp_path/'test.sqlite3')
    db.seed_demo()
    assert len(db.agents()) == 55
    db.seed_demo()
    assert len(db.agents()) == 55
    students = [a for a in db.agents() if a['role']=='Student']
    assert len(students) == 25
    mgr = Orchestrator(db, client=FakeClient(), max_workers=5)
    run_id = mgr.submit('Shared research', 'Task: summarize local work.', [a['id'] for a in students[:5]])
    for _ in range(150):
        data = db.run_detail(run_id)
        if data['run']['status'] in ('completed','partial','failed'):
            break
        time.sleep(.03)
    assert data['run']['status']=='completed'
    assert len(data['jobs'])==5
    assert all(j['status']=='completed' and j['output'] for j in data['jobs'])
    assert all(len(j['events'])>=4 for j in data['jobs'])
    assert len(db.agent_history(students[0]['id']))==1


def test_reject_unknown_agent(tmp_path):
    db=Store(tmp_path/'test.sqlite3')
    mgr=Orchestrator(db,client=FakeClient())
    try:
        mgr.submit('Title','Task', ['missing'])
        assert False, 'Should reject unknown IDs'
    except ValueError as exc:
        assert 'Invalid agent ID' in str(exc)
