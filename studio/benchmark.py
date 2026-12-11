"""Configurable, isolated multi-section agent behaviour benchmark (Mode B).

Lifecycle: create/import a benchmark schema -> start an asynchronous run for
1-5 agents -> each agent independently generates synthetic answers through its
LLM, validates them (with one bounded recovery attempt), executes permitted
browser actions against a local fixture built from the schema, navigates
sections, submits and verifies a deterministic receipt -> results, events and
comparison metrics are persisted.
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import threading
import time
import uuid
from typing import Any

from .browser_engine import BrowserSessionManager, NavigationPolicy
from .config import SettingsManager
from .events import EventRecorder
from .form_schema import build_fixture_html, receipt_token, validate_answers
from .llm_provider import extract_json
from .models import (FormField, FormSection, FormSchema, timestamp)
from .planning import AgentLoop, CancelToken, FormFillPolicy

log = logging.getLogger('NX.benchmark')

#: Skills an agent must hold to run the browser benchmark (backend-enforced).
REQUIRED_SKILLS = frozenset({
    'open_url', 'read_page', 'click', 'type_text', 'select_option', 'verify_action',
})


def default_benchmark() -> FormSchema:
    """Built-in multi-section questionnaire covering the supported field types,
    including a conditional question and grid questions."""
    fields = [
        # -- section 1 ------------------------------------------------------
        FormField(id='q_name', section_id='section_1', type='short_text', required=True,
                  text='Choose a fictional first name for this QA run',
                  constraints={'max_length': 40},
                  locator={'qa': 'q_name'}),
        FormField(id='q_email', section_id='section_1', type='email', required=True,
                  text='Fictional contact email (example.com only)',
                  locator={'qa': 'q_email'}),
        FormField(id='q_age', section_id='section_1', type='number', required=True,
                  text='Fictional age', constraints={'min': 0, 'max': 120},
                  locator={'qa': 'q_age'}),
        FormField(id='q_track', section_id='section_1', type='radio', required=True,
                  text='Which fictional study track fits this persona?',
                  options=['AI and Data Science', 'Cybersecurity', 'Cloud Engineering',
                           'FinTech', 'Robotics'],
                  locator={'qa': 'q_track'}),
        # -- section 2 ------------------------------------------------------
        FormField(id='q_hours', section_id='section_2', type='number', required=False,
                  text='Hours per week on fictional projects',
                  constraints={'min': 0, 'max': 80}, locator={'qa': 'q_hours'}),
        FormField(id='q_tools', section_id='section_2', type='checkbox', required=False,
                  text='Tools used (fictional experience)',
                  options=['Python', 'Docker', 'Git', 'AWS', 'Kubernetes', 'Terraform'],
                  locator={'qa': 'q_tools'}),
        FormField(id='q_satisfaction', section_id='section_2', type='linear_scale',
                  required=True, text='Overall satisfaction (1 = low, 5 = high)',
                  constraints={'min': 1, 'max': 5}, locator={'qa': 'q_satisfaction'}),
        FormField(id='q_rating', section_id='section_2', type='rating', required=False,
                  text='Rate the fictional course material',
                  constraints={'min': 1, 'max': 5}, locator={'qa': 'q_rating'}),
        FormField(id='q_comments', section_id='section_2', type='paragraph', required=False,
                  text='Anything to add? (synthetic answer only)',
                  constraints={'max_length': 500}, locator={'qa': 'q_comments'}),
        # -- section 3 ------------------------------------------------------
        FormField(id='q_platform', section_id='section_3', type='dropdown', required=True,
                  text='Primary platform',
                  options=['Windows', 'Linux', 'macOS'], locator={'qa': 'q_platform'}),
        FormField(id='q_date', section_id='section_3', type='date', required=False,
                  text='Preferred fictional check-in date', locator={'qa': 'q_date'}),
        FormField(id='q_time', section_id='section_3', type='time', required=False,
                  text='Preferred fictional check-in time', locator={'qa': 'q_time'}),
        FormField(id='q_ros', section_id='section_3', type='dropdown', required=True,
                  text='Robotics toolkit (answer only if the Robotics track was chosen)',
                  options=['ROS 2', 'ROS 1', 'Other framework'],
                  conditional={'field': 'q_track', 'op': 'equals', 'value': 'Robotics'},
                  locator={'qa': 'q_ros'}),
        FormField(id='q_skills', section_id='section_3', type='grid_choice', required=True,
                  text='Skill self-rating',
                  row_options=['Theory', 'Practice'],
                  options=['Beginner', 'Intermediate', 'Advanced'],
                  locator={'qa': 'q_skills'}),
        FormField(id='q_availability', section_id='section_3', type='grid_checkbox',
                  required=False, text='Availability windows',
                  row_options=['Weekdays', 'Weekends'],
                  options=['Morning', 'Afternoon', 'Evening'],
                  locator={'qa': 'q_availability'}),
        FormField(id='q_other', section_id='section_3', type='other', required=False,
                  text='Other platform (specify)', options=['ChromeOS', 'BSD'],
                  locator={'qa': 'q_other'}),
    ]
    sections = [
        FormSection(id='section_1', title='About the fictional persona', index=0),
        FormSection(id='section_2', title='Experience and opinions', index=1),
        FormSection(id='section_3', title='Follow-up preferences', index=2),
    ]
    return FormSchema(title='NX Agent Benchmark (isolated)', sections=sections, fields=fields,
                      scope='Isolated synthetic benchmark; never sent to live research forms')


class BenchmarkManager:
    """Owns benchmark definitions, asynchronous runs, cancellation and metrics."""

    def __init__(self, store, get_client, settings: SettingsManager,
                 browsers: BrowserSessionManager, events: EventRecorder | None = None):
        self.store = store
        self.get_client = get_client
        self.settings = settings
        self.browsers = browsers
        self.events = events or EventRecorder(store)
        self._tokens: dict[str, CancelToken] = {}
        self._lock = threading.Lock()
        # Separate pools so nested submission (run -> per-agent tasks) can never
        # deadlock when several runs start at once.
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix='bench')
        self._agent_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=5, thread_name_prefix='bench-agent')
        self.ensure_builtins()

    # -- definitions -------------------------------------------------------
    def ensure_builtins(self) -> None:
        spec = default_benchmark()
        with self.store.connection() as db:
            db.execute(
                """INSERT INTO benchmark_schemas
                   (id,name,description,instructions,schema_json,builtin,created_at)
                   VALUES (?,?,?,?,?,1,?)
                   ON CONFLICT(id) DO NOTHING""",
                ('builtin-default', spec.title,
                 'Built-in isolated multi-section QA questionnaire.',
                'Answer as the fictional persona of your passport. Every answer must be '
                'labelled synthetic; never claim to be a real respondent.',
                 spec.model_dump_json(), timestamp()))

    def create_spec(self, name: str, schema: dict, description: str = '',
                    instructions: str = '') -> dict:
        validated = FormSchema.model_validate({**schema, 'title': name})
        if not validated.fields:
            raise ValueError('Benchmark schema contains no fields')
        spec_id = str(uuid.uuid4())
        with self.store.connection() as db:
            db.execute(
                """INSERT INTO benchmark_schemas
                   (id,name,description,instructions,schema_json,builtin,created_at)
                   VALUES (?,?,?,?,?,0,?)""",
                (spec_id, name, description, instructions,
                 validated.model_dump_json(), timestamp()))
        return self.get_spec(spec_id)

    def list_specs(self) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT id,name,description,builtin,created_at FROM benchmark_schemas "
                "ORDER BY builtin DESC,created_at").fetchall()
        return [dict(r) for r in rows]

    def get_spec(self, spec_id: str) -> dict | None:
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM benchmark_schemas WHERE id=?',
                             (spec_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item['schema'] = json.loads(item.pop('schema_json'))
        return item

    # -- runs --------------------------------------------------------------
    def start(self, spec_id: str, agent_ids: list[str], engine: str | None = None) -> str:
        spec = self.get_spec(spec_id)
        if not spec:
            raise KeyError(spec_id)
        ids = list(dict.fromkeys(agent_ids))
        if not ids or len(ids) > 5:
            raise ValueError('Select between one and five agents')
        active = {a['id']: a for a in self.store.agents()}
        missing = [i for i in ids if i not in active]
        if missing:
            raise ValueError(f'Invalid agent ID: {missing[0]}')
        with self.store.connection() as db:
            dup = db.execute(
                """SELECT id FROM benchmark_runs WHERE benchmark_id=?
                   AND status IN ('queued','running') AND config_json=?""",
                (spec_id, json.dumps(sorted(ids)))).fetchone()
            if dup:
                raise FileExistsError(dup['id'])  # duplicate execution request
            run_id = str(uuid.uuid4())
            db.execute(
                """INSERT INTO benchmark_runs
                   (id,benchmark_id,mode,status,config_json,created_at)
                   VALUES (?,?,?,'queued',?,?)""",
                (run_id, spec_id, 'isolated', json.dumps(sorted(ids)), timestamp()))
            for agent_id in ids:
                db.execute(
                    """INSERT INTO benchmark_agent_runs
                       (id,run_id,agent_id,status) VALUES (?,?,?,'queued')""",
                    (str(uuid.uuid4()), run_id, agent_id))
        token = CancelToken()
        with self._lock:
            self._tokens[run_id] = token
        self.events.record(run_id, 'STARTED', mode='benchmark',
                           summary=f'benchmark={spec["name"]} agents={len(ids)}',
                           target=spec['name'])
        self._executor.submit(self._execute_run, run_id, token, engine)
        return run_id

    def cancel(self, run_id: str) -> bool:
        with self.store.connection() as db:
            row = db.execute('SELECT status FROM benchmark_runs WHERE id=?',
                             (run_id,)).fetchone()
            if not row:
                raise KeyError(run_id)
            if row['status'] not in ('queued', 'running'):
                return False
            db.execute("UPDATE benchmark_runs SET status='cancelled',completed_at=? "
                       "WHERE id=?", (timestamp(), run_id))
        with self._lock:
            token = self._tokens.get(run_id)
        if token:
            token.cancel()
        self.events.record(run_id, 'CANCELLED', mode='benchmark',
                           summary='cancellation requested')
        return True

    def get_run(self, run_id: str) -> dict | None:
        with self.store.connection() as db:
            run = db.execute('SELECT * FROM benchmark_runs WHERE id=?',
                             (run_id,)).fetchone()
            if not run:
                return None
            agents = [dict(r) for r in db.execute(
                """SELECT bar.*,a.name AS agent_name,a.role AS agent_role
                   FROM benchmark_agent_runs bar
                   LEFT JOIN agents a ON a.id=bar.agent_id
                   WHERE bar.run_id=? ORDER BY a.name""", (run_id,))]
        spec = self.get_spec(run['benchmark_id'])
        out = dict(run)
        out['config'] = json.loads(out.pop('config_json') or '{}')
        for row in agents:
            row['answers'] = json.loads(row.pop('answers_json') or '{}')
            row['validation'] = json.loads(row.pop('validation_json') or '{}')
            row['report'] = json.loads(row.pop('report_json') or '{}')
            row['verified'] = bool(row['verified'])
        out['agents'] = agents
        out['benchmark'] = {'id': run['benchmark_id'],
                            'name': spec['name'] if spec else 'unknown'}
        return out

    def list_runs(self, limit: int = 30) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute(
                """SELECT r.id,r.benchmark_id,r.mode,r.status,r.created_at,r.completed_at,
                   b.name AS benchmark_name,
                   (SELECT COUNT(*) FROM benchmark_agent_runs WHERE run_id=r.id) AS total,
                   (SELECT COUNT(*) FROM benchmark_agent_runs
                    WHERE run_id=r.id AND verified=1) AS verified
                   FROM benchmark_runs r
                   LEFT JOIN benchmark_schemas b ON b.id=r.benchmark_id
                   ORDER BY r.created_at DESC LIMIT ?""", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def events_for(self, run_id: str, after: int = 0) -> list[dict]:
        return self.events.for_run(run_id, after=after)

    # -- comparison --------------------------------------------------------
    def comparison(self, run_id: str) -> dict | None:
        detail = self.get_run(run_id)
        if not detail:
            return None
        rows = []
        for row in detail['agents']:
            validation = row['validation'] or {}
            total = validation.get('total') or 0
            errors = validation.get('errors') or []
            valid_pct = (round(100.0 * (total - len(errors)) / total, 1)
                         if total else 0.0)
            rows.append({
                'agent_id': row['agent_id'], 'name': row['agent_name'] or 'unknown',
                'status': row['status'], 'completed': row['status'] == 'completed',
                'verified': row['verified'],
                'valid_answer_pct': valid_pct,
                'required_coverage': validation.get('required_coverage', 0.0),
                'sections_completed': row['sections_completed'],
                'sections_total': row['sections_total'],
                'actions': row['actions'], 'failed_actions': row['failed_actions'],
                'recoveries': row['recoveries'],
                'duration_ms': row['duration_ms'], 'llm_ms': row['llm_ms'],
                'tokens': row['tokens'], 'error': row['error'],
            })
        done = [r for r in rows if r['completed']]
        verified = [r for r in rows if r['verified']]
        durations = [r['duration_ms'] for r in done if r['duration_ms']]
        return {
            'run_id': run_id, 'status': detail['status'],
            'mode': detail['mode'], 'benchmark': detail['benchmark'],
            'rows': rows,
            'aggregate': {
                'agents': len(rows),
                'completed': len(done),
                'verified': len(verified),
                'pass_rate': round(len(verified) / len(rows), 3) if rows else 0.0,
                'avg_duration_ms': round(sum(durations) / len(durations)) if durations else 0,
                'total_actions': sum(r['actions'] for r in rows),
                'total_failed_actions': sum(r['failed_actions'] for r in rows),
                'total_recoveries': sum(r['recoveries'] for r in rows),
            },
        }

    # -- execution ---------------------------------------------------------
    def _execute_run(self, run_id: str, token: CancelToken, engine: str | None) -> None:
        detail = self.get_run(run_id)
        if not detail or token.cancelled:
            return
        with self.store.connection() as db:
            db.execute("UPDATE benchmark_runs SET status='running',started_at=? "
                       "WHERE id=? AND status='queued'", (timestamp(), run_id))
        spec = self.get_spec(detail['benchmark_id'])
        config = detail['config']
        futures = [self._agent_executor.submit(self._execute_agent, run_id, spec, row,
                                               config, token, engine)
                   for row in detail['agents']]
        for future in concurrent.futures.as_completed(futures):
            try:
                future.result()
            except Exception:  # noqa: BLE001 - agent failures are recorded individually
                log.exception('BENCHMARK | agent task crashed')
        with self.store.connection() as db:
            statuses = [r['status'] for r in db.execute(
                "SELECT status FROM benchmark_agent_runs WHERE run_id=?", (run_id,))]
            verified = db.execute(
                "SELECT COUNT(*) FROM benchmark_agent_runs WHERE run_id=? "
                "AND verified=1", (run_id,)).fetchone()[0]
        if token.cancelled or 'cancelled' in statuses:
            final = 'cancelled'
        elif verified == len(statuses) and statuses:
            final = 'completed'
        elif any(s == 'completed' for s in statuses):
            final = 'partial'
        else:
            final = 'failed'
        with self.store.connection() as db:
            db.execute("UPDATE benchmark_runs SET status=?,completed_at=? WHERE id=?",
                       (final, timestamp(), run_id))
        self.events.record(run_id, 'FINISHED', mode='benchmark', status=final,
                           summary=f'verified={verified}/{len(statuses)}')
        with self._lock:
            self._tokens.pop(run_id, None)

    def _execute_agent(self, run_id: str, spec: dict, agent_row: dict,
                       agent_ids: list[str], token: CancelToken,
                       engine: str | None) -> None:
        agent_id = agent_row['agent_id']
        agent = self.store.get_agent(agent_id)
        started = time.monotonic()
        llm_ms = 0
        tokens_used: int | None = None
        recoveries = 0
        answers: dict[str, Any] = {}
        validation: dict = {}
        report: dict = {}
        error: str | None = None
        error_class: str | None = None
        status = 'running'
        sections_total = len(spec['schema'].get('sections') or [])
        sections_completed = 0
        actions = failed_actions = 0
        session = None
        self._set_agent_status(agent_id, run_id, 'running', started_at=timestamp())
        ev = lambda action, **kw: self.events.record(  # noqa: E731
            run_id, action, agent_id=agent_id, mode='benchmark', **kw)
        ev('STARTED', summary=f'persona={agent["name"] if agent else "?"}')
        try:
            if token.cancelled:
                raise _Cancelled()
            schema = FormSchema.model_validate(spec['schema'])
            sections_total = max(sections_total, len(schema.sections))
            # 1) permission enforcement (backend, not UI) -------------------
            from .skill_permissions import get_permissions
            granted = set(get_permissions(self.store, agent_id))
            missing = REQUIRED_SKILLS - granted
            if missing:
                raise PermissionError('Missing skills: ' + ', '.join(sorted(missing)))
            ev('PERMISSIONS_CHECKED', summary=f'granted={len(granted)}')
            # 2) synthetic answer generation through the agent's LLM --------
            client = self.get_client()
            answers, llm_ms, tokens_used, recoveries = self._generate_answers(
                client, agent or {}, schema, ev)
            # 3) validation (+ one bounded recovery already applied) ---------
            report_v = validate_answers(schema, answers)
            validation = report_v.model_dump()
            validation['coverage'] = report_v.coverage
            validation['required_coverage'] = report_v.required_coverage
            if not report_v.valid:
                ev('VALIDATION', status='failed', error_class='validation_failed',
                   summary=f'missing={report_v.required_missing} '
                           f'errors={len(report_v.errors)}')
                raise ValueError('Generated answers failed validation: ' +
                                 '; '.join(e.message for e in report_v.errors[:3]))
            ev('VALIDATION', status='passed',
               summary=f'fields={report_v.total} required_ok={report_v.required_total}')
            if token.cancelled:
                raise _Cancelled()
            # 4) browser execution against the isolated fixture -------------
            session = self.browsers.create(agent_id, engine=engine,
                                           policy=NavigationPolicy())
            session.set_html(build_fixture_html(schema))
            ev('BROWSER', summary='isolated context opened; fixture loaded')

            def emit(result, action):
                nonlocal actions, failed_actions
                actions += 1
                if result.status == 'failed':
                    failed_actions += 1
                shot = None
                if result.status == 'failed':
                    shot = session.screenshot(f'fail-{action.action}') or None
                ev(action.action, status=result.status, target=action.target,
                   duration_ms=result.duration_ms, error_class=result.error_class,
                   screenshot=shot, summary=(action.reason or result.detail)[:200])

            runtime = self.settings.get_runtime()
            loop = AgentLoop(session, granted, emit=emit,
                             max_steps=runtime.max_actions,
                             timeout_s=runtime.execution_timeout_s, cancel=token,
                             run_id=run_id, agent_id=agent_id, mode='benchmark')
            loop_report = loop.run(FormFillPolicy(schema, answers))
            actions = max(actions, len(loop_report['actions']))
            failed_actions = max(failed_actions, loop_report['failed_actions'])
            receipt = session.receipt_text()
            expected = receipt_token(schema)
            verified = bool(loop_report['completed'] and receipt == expected)
            report = {'actions': loop_report['actions'],
                      'completed': loop_report['completed'],
                      'receipt': receipt, 'expected_receipt': expected,
                      'error': loop_report.get('error'),
                      'error_kind': loop_report.get('error_kind')}
            if receipt and receipt != expected:
                ev('RECEIPT', status='failed', error_class='receipt_mismatch',
                   summary='receipt token did not match schema')
            if not verified:
                raise RuntimeError(loop_report.get('error') or
                                   'Completion not verified (no valid receipt)')
            ev('RECEIPT', status='passed', target='isolated',
               summary=f'verified={receipt} scope=isolated')
            sections_completed = len(schema.sections)
            status = 'completed'
        except _Cancelled:
            status, error, error_class = 'cancelled', 'Execution cancelled', 'cancelled'
            ev('CANCELLED', status='cancelled', summary='run cancelled')
        except PermissionError as exc:
            status, error, error_class = 'failed', str(exc), 'permission_denied'
            ev('PERMISSIONS', status='failed', error_class='permission_denied',
               summary=str(exc)[:200])
        except Exception as exc:  # noqa: BLE001 - classified into the result row
            status = 'failed'
            error = f'{type(exc).__name__}: {exc}'[:800]
            error_class = _classify(exc)
            ev('FAILED', status='failed', error_class=error_class,
               summary=error[:200])
        finally:
            if session is not None:
                self.browsers.close(agent_id)
        duration_ms = round((time.monotonic() - started) * 1000)
        verified_final = status == 'completed'
        self._save_agent_result(
            run_id, agent_id, status=status, answers=answers, validation=validation,
            verified=verified_final, sections_completed=sections_completed,
            sections_total=sections_total, actions=actions,
            failed_actions=failed_actions, recoveries=recoveries,
            duration_ms=duration_ms, llm_ms=llm_ms, tokens=tokens_used,
            error=error, error_class=error_class, report=report,
            completed_at=timestamp())
        if agent:
            self.store.record_skill(agent_id, 'benchmark_execution',
                                    verified_final,
                                    f'status={status} actions={actions}')
        ev('AGENT_RESULT', status=status,
           summary=f'verified={verified_final} actions={actions} '
                   f'failed={failed_actions} {duration_ms}ms')

    # -- answer generation --------------------------------------------------
    def _generate_answers(self, client, agent: dict, schema: FormSchema, ev,
                          max_recovery: int = 1) -> tuple[dict, int, int | None, int]:
        field_spec = [f.model_dump(exclude={'locator'}) for f in schema.fields]
        system = (
            f"You are {agent.get('name', 'a fictional QA agent')}, a fictional persona "
            f"({agent.get('role', 'QA persona')}); occupation: "
            f"{agent.get('occupation', '')}. Knowledge: {agent.get('knowledge', '')[:600]}\n"
            "This is an ISOLATED synthetic benchmark. Generate synthetic answers as this "
            "persona. Never claim to be a real person or a real survey respondent.\n"
            "Return ONLY a JSON object {\"answers\": {field_id: value}}.\n"
            "Rules: use only the listed options; respect show_if conditions (omit fields "
            "whose condition is unmet); satisfy required fields; use correct types "
            "(text/email/number string|number/list of options/scale integer/"
            "grid objects); every answer must be plausible for the persona.")
        instructions = (schema.title or '') + \
            '\nAdditional benchmark instructions: Answer every required field.'
        messages = f"Schema:\n{json.dumps(field_spec, ensure_ascii=False)}\n{instructions}"
        llm_ms = 0
        tokens: int | None = None
        recoveries = 0
        errors_feedback = ''
        for attempt in range(max_recovery + 1):
            if attempt:
                recoveries += 1
                ev('LLM', status='retry', retry=attempt,
                   summary=f'invalid answers; recovery attempt {attempt}')
            prompt = messages + errors_feedback
            started = time.monotonic()
            if hasattr(client, 'chat_json_result'):
                data, result = client.chat_json_result(system, prompt)
                llm_ms += result.latency_ms or round(
                    (time.monotonic() - started) * 1000)
                if result.tokens:
                    tokens = (tokens or 0) + result.tokens
            else:  # minimal/mocked clients
                data = extract_json(client.complete(system, prompt))
                llm_ms += round((time.monotonic() - started) * 1000)
            raw = data.get('answers') if isinstance(data.get('answers'), dict) else data
            answers = {k: v for k, v in raw.items() if k in set(schema.field_ids())}
            ev('LLM', summary=f'answers_generated fields={len(answers)} '
                              f'attempt={attempt + 1}')
            report = validate_answers(schema, answers)
            if report.valid:
                return answers, llm_ms, tokens, recoveries
            errors_feedback = (
                '\nYour previous answers were rejected. Fix ONLY these problems and '
                'return the full JSON again:\n' +
                json.dumps([{'field': e.field_id, 'error': e.message}
                            for e in report.errors[:10]], ensure_ascii=False))
        return answers, llm_ms, tokens, recoveries  # caller re-validates & fails

    # -- persistence helpers ------------------------------------------------
    def _set_agent_status(self, agent_id: str, run_id: str, status: str,
                          started_at: str | None = None) -> None:
        with self.store.connection() as db:
            db.execute(
                "UPDATE benchmark_agent_runs SET status=?,started_at=COALESCE(?,"
                "started_at) WHERE run_id=? AND agent_id=?",
                (status, started_at, run_id, agent_id))

    def _save_agent_result(self, run_id: str, agent_id: str, **kw) -> None:
        mapping = {
            'status': kw['status'],
            'answers_json': json.dumps(kw['answers'], ensure_ascii=False),
            'validation_json': json.dumps(kw['validation'], ensure_ascii=False),
            'verified': int(kw['verified']),
            'sections_completed': kw['sections_completed'],
            'sections_total': kw['sections_total'],
            'actions': kw['actions'], 'failed_actions': kw['failed_actions'],
            'recoveries': kw['recoveries'], 'duration_ms': kw['duration_ms'],
            'llm_ms': kw['llm_ms'], 'tokens': kw['tokens'],
            'error': kw['error'], 'error_class': kw['error_class'],
            'report_json': json.dumps(kw['report'], ensure_ascii=False),
            'completed_at': kw['completed_at'],
        }
        sets = ', '.join(f'{k}=?' for k in mapping)
        with self.store.connection() as db:
            db.execute(
                f'UPDATE benchmark_agent_runs SET {sets} WHERE run_id=? AND agent_id=?',
                list(mapping.values()) + [run_id, agent_id])


class _Cancelled(Exception):
    pass


def _classify(exc: Exception) -> str:
    from .llm_provider import LLMError
    from .planning import PlanningError
    from .browser_engine import BrowserError
    if isinstance(exc, LLMError):
        return f'llm_{exc.kind}'
    if isinstance(exc, PlanningError):
        return exc.kind
    if isinstance(exc, BrowserError):
        return exc.kind
    if isinstance(exc, PermissionError):
        return 'permission_denied'
    name = type(exc).__name__
    if 'JSON' in str(exc) or 'JSON' in name:
        return 'invalid_json'
    if isinstance(exc, ValueError):
        return 'validation_failed'
    return 'execution_error'
