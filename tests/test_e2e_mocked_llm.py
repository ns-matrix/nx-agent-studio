"""Full end-to-end journey with a mocked LLM and a real Chromium browser.

Covers the three execution modes without any network LLM:
  Mode B  async benchmark start -> live events -> verified completion ->
          comparison -> SSE stream -> JSON/CSV/HTML reports
  Mode C  answer mapping with traceability -> approval -> explicit decision ->
          authorized isolated autofill (verified receipt) ->
          external submission blocked by design
Sensitive answers are asserted absent from event logs.
"""
import json
import time

import pytest
from fastapi.testclient import TestClient

from studio import web
from studio.benchmark import REQUIRED_SKILLS, default_benchmark
from studio.skill_permissions import save_permissions

pytestmark = [pytest.mark.e2e, pytest.mark.browser]

VALID_ANSWERS = {
    'q_name': 'Alex', 'q_email': 'alex@example.com', 'q_age': 21,
    'q_track': 'Robotics', 'q_hours': 12, 'q_tools': ['Python', 'Docker'],
    'q_satisfaction': 4, 'q_rating': 5, 'q_comments': 'Synthetic note.',
    'q_platform': 'Linux', 'q_date': '2027-01-15', 'q_time': '09:30',
    'q_ros': 'ROS 2',
    'q_skills': {'Theory': 'Intermediate', 'Practice': 'Advanced'},
    'q_availability': {'Weekdays': ['Morning'], 'Weekends': ['Evening']},
    'q_other': 'BSD',
}


class JourneyClient:
    """Mocked LLM that answers both benchmark generation and Mode C mapping."""

    def __init__(self):
        self.mapping_payload = {
            'q_name': 'Alex', 'q_track': 'Robotics',
            'q_email': 'invented-by-the-model@evil.test',
        }

    def complete(self, system, prompt):
        if 'Map the supplied respondent answers' in system:
            return json.dumps(self.mapping_payload)
        return json.dumps({'answers': VALID_ANSWERS})


def _wait_terminal(client, run_id, timeout=120.0):
    deadline = time.monotonic() + timeout
    detail = None
    while time.monotonic() < deadline:
        detail = client.get(f'/api/benchmarks/{run_id}').json()
        if detail.get('status') in ('completed', 'partial', 'failed', 'cancelled'):
            return detail
        time.sleep(0.3)
    raise AssertionError(f'benchmark run {run_id} did not finish: {detail}')


def test_full_journey_with_mocked_llm(monkeypatch):
    monkeypatch.setattr(web.orchestrator, 'client', JourneyClient())
    # Mode C mapping inspects a supplied URL; keep the test offline.
    monkeypatch.setattr(web, 'inspect_form',
                        lambda url: default_benchmark().model_dump())
    store = web.store
    agent = store.add_agent({'name': 'E2E Journey Agent', 'role': 'QA persona'})
    save_permissions(store, agent['id'],
                     set(REQUIRED_SKILLS) | {'google_forms_inspection'})
    try:
        with TestClient(web.app) as client:
            # ---------------- Mode B: isolated benchmark ----------------
            start = client.post('/api/benchmarks',
                                json={'agent_ids': [agent['id']]})
            assert start.status_code == 202, start.text
            run_id = start.json()['run_id']
            detail = _wait_terminal(client, run_id)
            assert detail['status'] == 'completed', json.dumps(detail)[:800]
            assert detail['agents'][0]['verified'] is True

            comp = client.get(f'/api/benchmarks/{run_id}/comparison').json()
            assert comp['aggregate']['verified'] == 1
            assert comp['aggregate']['pass_rate'] == 1.0
            assert comp['rows'][0]['completed'] is True
            assert comp['rows'][0]['sections_completed'] >= 3

            # Structured events exist and never contain answer values.
            events = client.get(f'/api/benchmarks/{run_id}/events').json()
            blob = json.dumps(events['events'])
            assert 'alex@example.com' not in blob, 'answers leaked into events'
            actions = {e['action'] for e in events['events']}
            assert {'STARTED', 'VALIDATION', 'RECEIPT', 'AGENT_RESULT',
                    'FINISHED'} <= actions

            # SSE stream of a finished run completes with an end frame.
            sse = client.get(f'/api/benchmarks/{run_id}/stream')
            assert '"type": "open"' in sse.text
            assert '"type": "end"' in sse.text

            # Reports: JSON / CSV / HTML, all labelled measured-not-estimated.
            for fmt, needle in (('json', 'measurement_note'),
                                ('csv', 'agent_id'),
                                ('html', '<html')):
                rep = client.get(f'/api/benchmarks/{run_id}/report?format={fmt}')
                assert rep.status_code == 200, rep.text[:200]
                assert 'attachment' in rep.headers.get('content-disposition', '')
                assert needle in rep.text
            report = json.loads(
                client.get(f'/api/benchmarks/{run_id}/report?format=json').text)
            assert report['verified_completion'] is True
            assert report['execution_mode'] == 'isolated'
            assert 'measured at runtime' in report['measurement_note']
            assert report['research_integrity']

            # ---------------- Mode C: genuine respondent assist -----------
            mapped = client.post(f'/api/agents/{agent["id"]}/form-map', json={
                'url': 'https://forms.gle/e2e-test',
                'supplied_answers': {'first': 'Alex', 'track': 'Robotics'}})
            assert mapped.status_code == 200, mapped.text
            draft = mapped.json()
            assert draft['answers']['q_name'] == 'Alex'
            assert 'q_email' not in draft['answers'], 'invented value rejected'
            assert 'q_email' in draft['missing_required']

            approval = client.post('/api/approvals', json={
                'agent_id': agent['id'],
                'payload': {'schema': default_benchmark().model_dump(),
                            'answers': VALID_ANSWERS,
                            'url': 'https://forms.gle/e2e-test'}})
            assert approval.status_code == 201, approval.text
            approval_id = approval.json()['approval_id']

            # autofill before an explicit decision must be refused
            early = client.post(f'/api/approvals/{approval_id}/autofill')
            assert early.status_code == 403
            assert early.json()['kind'] == 'approval_required'

            decided = client.post(f'/api/approvals/{approval_id}/decision',
                                  json={'approve': True})
            assert decided.json()['status'] == 'approved'

            autofill = client.post(
                f'/api/approvals/{approval_id}/autofill?engine=playwright')
            assert autofill.status_code == 200, autofill.text
            body = autofill.json()
            assert body['verified'] is True, body
            assert body['mode'] == 'genuine_assist'
            assert body['scope'] == 'isolated_autofill'
            assert body['receipt'].startswith('RECEIPT-')

            # External submission stays blocked — documented limitation.
            blocked = client.post(
                f'/api/approvals/{approval_id}/submit-external',
                params={'url': 'https://forms.gle/e2e-test'})
            assert blocked.status_code == 501
            assert blocked.json()['kind'] == 'external_submission_blocked'
    finally:
        try:
            store.set_agent_status(agent['id'], 'archived')
        except KeyError:
            pass
