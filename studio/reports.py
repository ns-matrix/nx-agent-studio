"""Execution report generation in JSON, CSV and HTML.

Reports distinguish measured values from estimates, include the actual
execution mode, and never claim success without a verified completion.
"""
from __future__ import annotations

import csv
import html as html_lib
import io
import json
import logging
import uuid
from pathlib import Path

from .models import timestamp

log = logging.getLogger('NX.reports')

REPORT_DIR = Path('data/reports')


def build_report(store, benchmarks, run_id: str) -> dict | None:
    """Assemble the full report payload for a benchmark run."""
    detail = benchmarks.get_run(run_id)
    if not detail:
        return None
    comparison = benchmarks.comparison(run_id)
    events = benchmarks.events_for(run_id)
    spec = benchmarks.get_spec(detail['benchmark_id']) or {}
    agent_rows = {}
    for row in detail['agents']:
        agent = store.get_agent(row['agent_id']) or {}
        agent_rows[row['agent_id']] = {
            'passport': {k: agent.get(k) for k in (
                'id', 'name', 'role', 'occupation', 'age', 'interests',
                'description', 'knowledge', 'system_instructions',
                'llm_model', 'created_at', 'updated_at')},
            'result': {k: row.get(k) for k in (
                'status', 'verified', 'answers', 'validation',
                'sections_completed', 'sections_total', 'actions',
                'failed_actions', 'recoveries', 'duration_ms', 'llm_ms',
                'tokens', 'error', 'error_class', 'report')},
        }
    screenshots = [e['screenshot'] for e in events if e.get('screenshot')]
    return {
        'report_id': str(uuid.uuid4()),
        'generated_at': timestamp(),
        'execution_mode': detail['mode'],
        'mode_label': 'Isolated agent behaviour benchmark (Mode B)',
        'verified_completion': all(a['result']['verified']
                                   for a in agent_rows.values()) and bool(agent_rows),
        'benchmark': {'id': detail['benchmark_id'], 'name': detail['benchmark']['name'],
                      'description': spec.get('description', ''),
                      'instructions': spec.get('instructions', ''),
                      'schema': spec.get('schema', {})},
        'run': {'id': run_id, 'status': detail['status'],
                'created_at': detail['created_at'],
                'started_at': detail['started_at'],
                'completed_at': detail['completed_at'],
                'config': detail['config']},
        'agents': agent_rows,
        'comparison': comparison,
        'action_sequence': [
            {'ts': e['ts'], 'agent_id': e['agent_id'], 'action': e['action'],
             'target': e['target'], 'status': e['status'],
             'duration_ms': e['duration_ms'], 'error_class': e['error_class'],
             'summary': e['summary']}
            for e in events],
        'screenshots': screenshots,
        'measurement_note': ('All durations, action counts and token values are '
                             'measured at runtime; percentages are computed from '
                             'stored results, not estimates.'),
        'research_integrity': ('Synthetic benchmark answers are fictional QA data. '
                               'They are never submitted to live research forms.'),
    }


def to_json(report: dict) -> str:
    return json.dumps(report, indent=2, ensure_ascii=False)


def to_csv(report: dict) -> str:
    """One row per agent with the comparison metrics."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        'agent_id', 'agent_name', 'status', 'verified', 'valid_answer_pct',
        'required_coverage', 'sections_completed', 'sections_total', 'actions',
        'failed_actions', 'recoveries', 'duration_ms', 'llm_ms', 'tokens', 'error'])
    for row in (report.get('comparison') or {}).get('rows', []):
        writer.writerow([
            row['agent_id'], row['name'], row['status'], row['verified'],
            row['valid_answer_pct'], row['required_coverage'],
            row['sections_completed'], row['sections_total'], row['actions'],
            row['failed_actions'], row['recoveries'], row['duration_ms'],
            row['llm_ms'], row['tokens'] if row['tokens'] is not None else '',
            row['error'] or ''])
    return buffer.getvalue()


def to_html(report: dict) -> str:
    esc = lambda s: html_lib.escape(str(s if s is not None else ''))  # noqa: E731
    rows = ''.join(
        '<tr>' + ''.join(f'<td>{esc(v)}</td>' for v in (
            r['name'], r['status'], 'yes' if r['verified'] else 'no',
            r['valid_answer_pct'], r['required_coverage'],
            f"{r['sections_completed']}/{r['sections_total']}",
            r['actions'], r['failed_actions'], r['recoveries'],
            r['duration_ms'], r['llm_ms'], r['tokens'], r['error'] or ''))
        + '</tr>'
        for r in (report.get('comparison') or {}).get('rows', []))
    events = ''.join(
        f"<tr><td>{esc(e['ts'])}</td><td>{esc(e['action'])}</td>"
        f"<td>{esc(e['target'])}</td><td>{esc(e['status'])}</td>"
        f"<td>{esc(e['duration_ms'])}</td><td>{esc(e['summary'])}</td></tr>"
        for e in report.get('action_sequence', []))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>NX Agent Studio report {esc(report['report_id'])}</title>
<style>body{{font:14px/1.5 system-ui;margin:24px;background:#0f1420;color:#e8edf8}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
td,th{{border:1px solid #33415c;padding:7px;text-align:left}}
th{{background:#1a2438}}h1,h2{{letter-spacing:-.3px}}.ok{{color:#4ade80}}.bad{{color:#f87171}}
pre{{background:#141c2e;padding:12px;border-radius:8px;overflow:auto}}</style></head><body>
<h1>NX Agent Studio — Execution Report</h1>
<p>Mode: <b>{esc(report['execution_mode'])}</b> ({esc(report['mode_label'])}) ·
Run <code>{esc(report['run']['id'])}</code> · Status
<span class="{'ok' if report['run']['status']=='completed' else 'bad'}">{esc(report['run']['status'])}</span>
· Verified completion: <b>{'yes' if report['verified_completion'] else 'no'}</b></p>
<p>{esc(report['measurement_note'])}</p>
<p><em>{esc(report['research_integrity'])}</em></p>
<h2>Benchmark: {esc(report['benchmark']['name'])}</h2>
<p>{esc(report['benchmark']['description'])}</p>
<h2>Agent comparison</h2>
<table><thead><tr><th>Agent</th><th>Status</th><th>Verified</th><th>Valid %</th>
<th>Coverage</th><th>Sections</th><th>Actions</th><th>Failed</th><th>Recoveries</th>
<th>Duration ms</th><th>LLM ms</th><th>Tokens</th><th>Error</th></tr></thead>
<tbody>{rows}</tbody></table>
<h2>Action sequence ({len(report.get('action_sequence', []))} events)</h2>
<table><thead><tr><th>Time</th><th>Action</th><th>Target</th><th>Status</th>
<th>ms</th><th>Summary</th></tr></thead><tbody>{events}</tbody></table>
<h2>Generated answers</h2>
<pre>{esc(json.dumps({k: v['result']['answers'] for k, v in report['agents'].items()},
                   indent=2, ensure_ascii=False))}</pre>
</body></html>"""


def save_report(store, benchmarks, run_id: str, fmt: str) -> dict:
    """Generate and persist a report; returns {'path','content','format'}."""
    report = build_report(store, benchmarks, run_id)
    if report is None:
        raise KeyError(run_id)
    fmt = fmt.lower()
    if fmt == 'json':
        content = to_json(report)
    elif fmt == 'csv':
        content = to_csv(report)
    elif fmt == 'html':
        content = to_html(report)
    else:
        raise ValueError('Format must be json, csv or html')
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f'{run_id}-{report["report_id"][:8]}.{fmt}'
    path.write_text(content, encoding='utf-8')
    with store.connection() as db:
        db.execute('INSERT INTO reports (id,run_id,format,path,created_at) VALUES (?,?,?,?,?)',
                   (report['report_id'], run_id, fmt, str(path), timestamp()))
    log.info('REPORT | generated | run=%s | format=%s', run_id, fmt)
    return {'path': str(path), 'content': content, 'format': fmt,
            'report': report}
