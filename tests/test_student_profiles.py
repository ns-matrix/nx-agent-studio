import json
from pathlib import Path

def test_student_qa_profiles():
    profiles = json.loads((Path(__file__).parent / 'fixtures' / 'student_qa_profiles.json').read_text(encoding='utf-8'))
    assert len(profiles) == 5
    assert len({p['name'] for p in profiles}) == 5
    for profile in profiles:
        assert profile['role'] == 'Student QA persona'
        assert 'Synthetic local QA only' in profile['description']
        assert profile['occupation'].startswith('Fictional')
