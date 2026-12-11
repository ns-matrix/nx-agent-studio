"""Unit tests for the typed form schema: validation, conditions, receipt, fixture."""
import re

import pytest

from studio.benchmark import default_benchmark
from studio.form_schema import build_fixture_html, condition_met, receipt_token, validate_answers
from studio.models import FormField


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


def test_default_benchmark_validates():
    schema = default_benchmark()
    assert len(schema.fields) >= 16
    assert len(schema.sections) >= 3
    report = validate_answers(schema, VALID_ANSWERS)
    assert report.valid, [e.message for e in report.errors]
    assert report.required_missing == []
    assert report.required_coverage == 1.0


def test_missing_required_fields_are_reported():
    schema = default_benchmark()
    report = validate_answers(schema, {'q_name': 'Alex'})
    assert not report.valid
    assert 'q_email' in report.required_missing
    assert report.required_coverage < 1.0


def test_invalid_values_are_rejected_with_field_ids():
    schema = default_benchmark()
    bad = dict(VALID_ANSWERS, q_track='Not A Track', q_email='not-an-email')
    report = validate_answers(schema, bad)
    assert not report.valid
    fields = {e.field_id for e in report.errors}
    assert 'q_track' in fields
    assert 'q_email' in fields
    for err in report.errors:
        assert err.message and err.code


def test_condition_met_gates_conditional_fields():
    schema = default_benchmark()
    cond = [f for f in schema.fields if f.conditional][0]
    spec = cond.conditional
    assert spec.get('field') and spec.get('value') is not None
    met = {spec['field']: spec['value']}
    other_value = 'definitely-not-the-expected-value'
    assert condition_met(cond, met) is True
    assert condition_met(cond, {spec['field']: other_value}) is False
    # a field without a condition is always visible
    plain = [f for f in schema.fields if not f.conditional][0]
    assert condition_met(plain, {}) is True


def test_receipt_token_is_deterministic_and_prefixed():
    schema = default_benchmark()
    token = receipt_token(schema)
    assert token == receipt_token(schema)
    assert re.fullmatch(r'RECEIPT-[0-9A-F]{8,}', token), token
    other = default_benchmark()
    other.title = 'A different form title'
    assert receipt_token(other) != token
    renamed = default_benchmark()
    renamed.fields[0].id = 'q_renamed'
    assert receipt_token(renamed) != token


def test_fixture_html_contains_fields_and_sections():
    schema = default_benchmark()
    html = build_fixture_html(schema)
    assert len(html) > 4000
    for field in schema.fields:
        if field.supported:
            assert field.id in html, f'fixture missing {field.id}'
    for section in schema.sections:
        assert section.id in html
    assert receipt_token(schema) in html


def test_grid_and_scale_fields_have_validators():
    schema = default_benchmark()
    bad = dict(VALID_ANSWERS, q_satisfaction=99, q_skills='not-a-grid')
    report = validate_answers(schema, bad)
    assert not report.valid
    fields = {e.field_id for e in report.errors}
    assert 'q_satisfaction' in fields
    assert 'q_skills' in fields


def test_unsupported_field_type_is_tolerated():
    field = FormField(id='q_odd', type='unsupported', text='Odd', required=False)
    schema = default_benchmark()
    schema.fields.append(field)
    report = validate_answers(schema, VALID_ANSWERS)
    assert report.valid, [e.message for e in report.errors]
