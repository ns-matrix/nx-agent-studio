"""Unit tests: genuine respondent workflow — traceability, approvals, block."""
import json

import pytest

from studio.benchmark import default_benchmark
from studio.core import Store
from studio.genuine import (GenuineError, create_approval, decide_approval,
                            get_approval, map_answers, submit_external)


class MapClient:
    def __init__(self, payload):
        self.payload = payload

    def complete(self, system, user):
        return json.dumps(self.payload)


def test_mapping_only_accepts_traceable_values():
    schema = default_benchmark().model_dump()
    supplied = {'first': 'Alex', 'track': 'Robotics'}
    mapped = {'q_name': 'Alex', 'q_track': 'Robotics', 'q_email': 'intruder@evil.test'}
    result = map_answers(MapClient(mapped), schema, supplied)
    assert result['answers']['q_name'] == 'Alex'
    assert result['answers']['q_track'] == 'Robotics'
    assert 'q_email' not in result['answers'], 'invented value must be rejected'
    assert any(r['field'] == 'q_email' and
               r['reason'] == 'not_traceable_to_supplied_answers'
               for r in result['rejected'])
    assert 'q_email' in result['missing_required']
    assert result['scope'].startswith('Review draft only')
    assert result['mode'] == 'genuine_assist'


def test_mapping_never_invents_values_for_lists():
    schema = default_benchmark().model_dump()
    supplied = {'tools': ['Python']}
    mapped = {'q_tools': ['Python', 'Rust']}
    result = map_answers(MapClient(mapped), schema, supplied)
    assert 'q_tools' not in result['answers'], 'partly invented list must be dropped'


def test_mapping_failure_is_classified():
    class Boom:
        def complete(self, *args):
            raise RuntimeError('upstream exploded')
    with pytest.raises(GenuineError) as exc:
        map_answers(Boom(), default_benchmark().model_dump(), {'a': 'b'})
    assert exc.value.kind == 'mapping_failed'


def test_approval_lifecycle_and_single_decision(tmp_path):
    store = Store(tmp_path / 'appr.sqlite3')
    item = create_approval(store, 'agent-1', {'schema': {'x': 1}, 'answers': {}})
    assert item['status'] == 'pending'
    assert get_approval(store, item['id'])['payload']['schema'] == {'x': 1}
    decided = decide_approval(store, item['id'], True)
    assert decided['status'] == 'approved'
    assert decided['decided_at']
    with pytest.raises(GenuineError) as exc:
        decide_approval(store, item['id'], False)
    assert exc.value.kind == 'approval_expired'
    with pytest.raises(GenuineError) as exc:
        decide_approval(store, 'missing-id', True)
    assert exc.value.kind == 'not_found'


def test_external_submission_is_always_blocked():
    with pytest.raises(GenuineError) as exc:
        submit_external('https://forms.gle/abc', 'approval-1')
    assert exc.value.kind == 'external_submission_blocked'
    assert 'authorized test form' in str(exc.value)
