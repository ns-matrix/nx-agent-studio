import pytest

from studio.browser_skills import exercise_skills

@pytest.mark.browser
def test_browser_skills():
    trace=exercise_skills('qa-agent')
    assert len(trace)==9
    assert all(e['status']=='completed' and e['agent_id']=='qa-agent' for e in trace)
    assert {e['skill'] for e in trace}=={'open_url','read_page','type_text','select_option','fill_form','click','scroll','verify_action','screenshot'}
