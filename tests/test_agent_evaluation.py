import json
import pytest
from fastapi.testclient import TestClient
from studio import web
from studio.agent_evaluation import evaluate_agent

class MockClient:
    def complete(self, system, prompt):
        return json.dumps({"q1":"Robotics","q2":"I prefer building robots."})


class BenchmarkMockClient:
    """Deterministic client returning a fully valid answer set for the
    built-in default benchmark schema (no LLM required)."""

    ANSWERS = {
        'q_name': 'Alex', 'q_email': 'alex@example.com', 'q_age': 21,
        'q_track': 'Robotics', 'q_hours': 12, 'q_tools': ['Python', 'Docker'],
        'q_satisfaction': 4, 'q_rating': 5, 'q_comments': 'Synthetic note.',
        'q_platform': 'Linux', 'q_date': '2027-01-15', 'q_time': '09:30',
        'q_ros': 'ROS 2',
        'q_skills': {'Theory': 'Intermediate', 'Practice': 'Advanced'},
        'q_availability': {'Weekdays': ['Morning'], 'Weekends': ['Evening']},
        'q_other': 'BSD',
    }

    def complete(self, system, prompt):
        return json.dumps({'answers': self.ANSWERS})

@pytest.mark.browser
def test_benchmark_browser():
    result = evaluate_agent(MockClient(), {"name":"QA"})
    assert result["verified"]
    assert result["sections"] == 2
    assert result["events"][-1]["action"] == "verify_receipt"

def test_invalid_answer():
    class Invalid:
        def complete(self, *args):
            return '{"q1":"Invalid","q2":"test"}'
    with pytest.raises(ValueError):
        evaluate_agent(Invalid(), {})

@pytest.mark.browser
def test_comparison_api(monkeypatch):
    """Async benchmark contract: 202 + run_id, poll to completion, then comparison."""
    import time
    from studio.benchmark import REQUIRED_SKILLS
    from studio.skill_permissions import save_permissions

    monkeypatch.setattr(web.orchestrator, "client", BenchmarkMockClient())
    store = web.store
    ids = []
    try:
        for name in ("Bench Alpha", "Bench Beta"):
            agent = store.add_agent({"name": name, "role": "QA persona"})
            save_permissions(store, agent["id"], set(REQUIRED_SKILLS))
            ids.append(agent["id"])
        with TestClient(web.app) as client:
            response = client.post("/api/benchmarks",
                                   json={"agent_ids": ids + [ids[0]]})
            assert response.status_code == 202, response.text
            body = response.json()
            run_id = body["run_id"]
            assert body["status"] == "queued"
            assert body["mode"] == "isolated"

            # An identical run started while this one is active is rejected.
            dup = client.post("/api/benchmarks", json={"agent_ids": ids})
            assert dup.status_code == 409, dup.text

            detail = None
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                detail = client.get(f"/api/benchmarks/{run_id}").json()
                if detail["status"] in ("completed", "partial", "failed",
                                        "cancelled"):
                    break
                time.sleep(0.25)
            assert detail["status"] in ("completed", "partial"), detail

            comparison = client.get(f"/api/benchmarks/{run_id}/comparison").json()
            assert len(comparison["rows"]) == 2
            assert comparison["aggregate"]["verified"] == 2
            assert comparison["aggregate"]["pass_rate"] == 1.0
            assert all(r["completed"] and r["verified"]
                       for r in comparison["rows"])

            events = client.get(f"/api/benchmarks/{run_id}/events").json()
            assert events["events"], "run must record structured events"
    finally:
        for agent_id in ids:
            try:
                store.set_agent_status(agent_id, "archived")
            except KeyError:
                pass
