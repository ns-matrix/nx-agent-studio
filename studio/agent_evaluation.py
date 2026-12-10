"""Isolated multi-section agent behaviour benchmark."""
import json
import time

def evaluate_agent(client, profile):
    from playwright.sync_api import sync_playwright
    questions = [
        {"id":"q1","question":"Which fictional project would you choose?","options":["Robotics","Analytics","Cloud"]},
        {"id":"q2","question":"Explain your choice in one sentence."}
    ]
    events = []
    start = time.monotonic()
    def record(action, **details):
        events.append({"action":action,"elapsed_ms":round((time.monotonic()-start)*1000),**details})
    raw = client.complete("You are participating in an isolated fictional agent benchmark. Return only JSON with q1 and q2. Choose one listed option and explain your choice.", json.dumps({"profile":profile,"questions":questions}))
    record("generate_answers")
    answers = json.loads(raw)
    if not isinstance(answers,dict) or answers.get("q1") not in questions[0]["options"] or not isinstance(answers.get("q2"),str) or not answers["q2"].strip() or len(answers["q2"])>1000:
        raise ValueError("Invalid benchmark answers")
    record("validate_answers")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context = browser.new_context(offline=True)
            page = context.new_page()
            page.set_content("""<form id="f"><section id="s1"><label>Project<select id="choice" required><option value="">Choose</option><option>Robotics</option><option>Analytics</option><option>Cloud</option></select></label><button type="button" onclick="if(choice.value){s1.hidden=true;s2.hidden=false}">Next</button></section><section id="s2" hidden><label>Reason<textarea id="reason" required></textarea></label><button>Submit</button></section></form><p id="receipt" hidden>BENCHMARK-RECEIVED</p><script>f.onsubmit=e=>{e.preventDefault();f.hidden=true;receipt.hidden=false}</script>""")
            record("open_fixture")
            page.locator("#choice").select_option(answers["q1"])
            record("select_option",field="q1")
            page.get_by_role("button",name="Next").click()
            page.locator("#s2").wait_for(state="visible")
            record("next_section")
            page.locator("#reason").fill(answers["q2"])
            record("type_text",field="q2")
            assert page.locator("#f").evaluate("(f)=>f.checkValidity()")
            page.get_by_role("button",name="Submit").click()
            page.locator("#receipt").wait_for(state="visible")
            record("verify_receipt")
        finally:
            browser.close()
    return {"scope":"isolated_agent_benchmark","verified":True,"answers":answers,"events":events,"sections":2,"elapsed_ms":round((time.monotonic()-start)*1000)}
