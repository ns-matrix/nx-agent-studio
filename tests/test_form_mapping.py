import json
import pytest
from fastapi.testclient import TestClient
from studio import web

def test_mapping_preserves_supplied_values(monkeypatch):
    monkeypatch.setattr(web, 'check_skills', lambda *args: None)
    monkeypatch.setattr(web, 'inspect_form', lambda url: {'fields':[
        {'id':'q_1','type':'radio','options':['Yes','No'],'required':True},
        {'id':'q_2','type':'short_text','required':True},
        {'id':'q_3','type':'short_text','required':True}]})
    monkeypatch.setattr(web.orchestrator.client, 'complete', lambda *args: json.dumps({'q_1':'Yes','q_2':'Invented','q_3':'Supplied'}))
    with TestClient(web.app) as client:
        response = client.post('/api/agents/test/form-map',json={'url':'https://forms.gle/example','supplied_answers':{'first':'Yes','third':'Supplied'}})
        assert response.status_code == 200
        assert response.json()['answers'] == {'q_1':'Yes','q_3':'Supplied'}
        assert response.json()['missing_required'] == ['q_2']

@pytest.mark.browser
def test_local_browser_receipt():
    from studio.form_qa import run_form_qa
    result = run_form_qa('playwright')
    assert result['verified'] is True
    assert result['scope'] == 'local_fixture'
