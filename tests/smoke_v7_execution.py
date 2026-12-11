"""Opt-in live V7 smoke: run one real tool-loop execution end to end.

Not collected by pytest (no ``test_`` prefix). Requires:
  - the studio server running (start.bat → http://127.0.0.1:8769)
  - a configured LLM provider key (Settings → AI provider)

Honest reporting rules:
  - PASS is only printed after the execution reaches a terminal status AND is
    verified (status ``completed`` with ``verified: true``).
  - Anything else prints FAIL with the full step trail — never a false PASS.

Usage:
  python tests/smoke_v7_execution.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote

BASE = os.environ.get('STUDIO_URL', 'http://127.0.0.1:8769')
DEADLINE_S = 420

FIXTURE = """<!doctype html><html><head><title>Live V7 Smoke Form</title></head>
<body><h1>Live V7 Smoke Form</h1>
<form><fieldset><legend>Basics</legend>
<label for="q1">Which track?</label>
<select id="q1" name="track" required><option>Robotics</option><option>Cloud</option></select>
<label><input type="radio" name="hours" value="5" required> 5 hours</label>
<label><input type="radio" name="hours" value="10"> 10 hours</label>
</fieldset>
<label for="q2">Comments</label><textarea id="q2" name="comments" maxlength="300"></textarea>
</form></body></html>"""

TERMINAL = {'blocked', 'partially_completed', 'failed', 'completed', 'cancelled',
            'awaiting_approval'}


def call(path: str, payload: dict | None = None, method: str | None = None) -> dict:
    url = BASE + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method or ('POST' if data else 'GET'),
        headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode() or '{}')


def main() -> int:
    print(f'V7 live smoke against {BASE}')
    try:
        agents = call('/api/agents')
    except (urllib.error.URLError, OSError) as exc:
        print(f'FAIL: server unreachable ({exc}). Start it with start.bat.')
        return 1
    if not agents:
        print('FAIL: no active agents.')
        return 1
    agent = agents[0]
    url = 'data:text/html;charset=utf-8,' + quote(FIXTURE)
    print(f'agent: {agent["name"]} ({agent["id"][:8]})')

    started = call('/api/executions', {
        'objective': ('Open the source URL, extract every question of the form '
                      'with form.extract, then summarize the question types you '
                      'actually observed.'),
        'agent_ids': [agent['id']],
        'title': 'V7 live smoke',
        'url': url,
        'share_context': True,
        'max_iterations': 6,
        'timeout_s': 300,
    }, method='POST')
    execution = started['executions'][0]
    exec_id = execution['id']
    print(f'started: {exec_id} (status={execution["status"]})')

    detail = execution
    deadline = time.time() + DEADLINE_S
    while time.time() < deadline:
        detail = call(f'/api/executions/{exec_id}')
        if detail['status'] in TERMINAL:
            break
        time.sleep(2.0)

    steps = detail.get('steps', [])
    print(f'final status: {detail["status"]} | verified: {detail.get("verified")}'
          f' | protocol: {detail.get("protocol") or "unknown"}'
          f' | iterations: {detail.get("iterations")}'
          f' | tokens: {detail.get("tokens")}'
          f' | duration: {detail.get("duration_ms")}ms')
    for step in steps:
        print(f'  [{step["seq"]}] {step["phase"]:9} {step.get("tool") or "-":16} '
              f'{step["status"]:9} {step["duration_ms"]}ms '
              f'{(step.get("error") or "")[:90]}')
    ver = detail.get('verification') or {}
    print(f'verification: {ver.get("passed")}/{ver.get("total")} checks passed')
    print(f'result: {(detail.get("result") or "")[:600]}')

    if detail['status'] not in TERMINAL:
        print('FAIL: execution did not reach a terminal status in time.')
        return 1
    if detail['status'] == 'completed' and detail.get('verified'):
        print('PASS: objective completed and verified by tool observations.')
        return 0
    print(f'FAIL: terminal status "{detail["status"]}" is not a verified '
          'completion (this is the honest outcome of this run).')
    return 1


if __name__ == '__main__':
    sys.exit(main())
