import json
import pytest
from fastapi.testclient import TestClient
from studio import web
from studio.agent_evaluation import evaluate_agent

class MockClient:
    def complete(self, system, prompt):
        return json.dumps({"q1":"Robotics","q2":"I prefer building robots."})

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

def test_comparison_api(monkeypatch):
    monkeypatch.setattr(web.store, "agents", lambda: [{"id":"a","name":"A"},{"id":"b","name":"B"}])
    monkeypatch.setattr(web, "check_skills", lambda *args: None)
    monkeypatch.setattr(web.orchestrator, "client", MockClient())
    with TestClient(web.app) as client:
        response = client.post("/api/benchmarks",json={"agent_ids":["a","b","a"]})
        assert response.status_code == 200
        assert response.json()["passed"] == 2
        assert response.json()["total"] == 2
