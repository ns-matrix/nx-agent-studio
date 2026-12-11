"""FastAPI local UI and API endpoints. Uses localhost-only defaults.

Routes are thin: business logic lives in the studio modules (LLM provider,
planning, browser engine, benchmark, genuine-assist, reports, analytics).
Execution modes are explicit on every endpoint:
  Mode A  inspection        POST /api/forms/inspect
  Mode B  agent benchmark   POST /api/benchmarks ...
  Mode C  genuine assist    POST /api/agents/{id}/form-map, /api/approvals ...
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .runtime import (store, orchestrator, provider, settings, events, browsers,
                      benchmark_manager, llm_status, refresh_llm_status,
                      agent_runtime)
from .agent_runtime import EXECUTION_STATUSES
from .core import LLMClient  # noqa: F401  (backward-compatible re-export)
from .single_agent import bootstrap_one  # noqa: F401  (backward-compatible re-export)
from .form_inspector import inspect_form, allowed  # noqa: F401
from .browser_engine import BrowserError
from .skill_permissions import (initialize, get_permissions, save_permissions,
                                require_permissions, SKILLS)
from .form_qa import run_form_qa
from .browser_skills import exercise_skills
from .llm_provider import LLMError
from .genuine import (GenuineError, map_answers, create_approval, get_approval,
                      decide_approval, run_autofill, submit_external)
from .benchmark import REQUIRED_SKILLS
from .personas import register_personas
from .models import ProviderSettings, RuntimeSettings, timestamp
from . import analytics as analytics_engine
from . import reports as reports_engine
from . import arena as arena_engine
from . import form_pipeline as form_pipeline_engine
from . import audit_engine as audit_engine
from . import collaboration as collab_engine
from . import learning_engine as learning_engine
from . import memory_engine as memory_engine
from . import notebook_engine as notebook_engine
from . import permission_engine as permission_engine
from . import room_engine as room_engine
from . import scheduler as scheduler_engine
from . import secrets_manager as secrets_engine
from . import skill_engine as skill_engine
from . import skill_runtime as skill_runtime
from . import teamwork as teamwork_engine
from . import tool_registry as tool_registry_engine
from . import form_intelligence as form_intelligence_engine
from .room_errors import RoomError, status_for

log = logging.getLogger('NX.api')
ROOT = Path(__file__).resolve().parent.parent
app = FastAPI(title='NX Agent Studio', version='6.0.0')
initialize(store)
QA_SKILLS = SKILLS - {'google_forms_inspection'}


# --------------------------------------------------------------------------- #
# Structured error handlers
# --------------------------------------------------------------------------- #
_GENUINE_STATUS = {
    'not_found': 404, 'approval_required': 403, 'approval_expired': 409,
    'external_submission_blocked': 501, 'mapping_failed': 400,
}
_LLM_STATUS = {
    'auth': 401, 'rate_limit': 429, 'server': 502, 'connection': 502,
    'timeout': 504, 'invalid_json': 502, 'empty': 502, 'http': 502,
    'unavailable': 503,
}


@app.exception_handler(GenuineError)
def _genuine_handler(request, exc: GenuineError):
    status = _GENUINE_STATUS.get(exc.kind, 400)
    log.warning('GENUOUS | %s | %s', exc.kind, str(exc)[:160])
    return JSONResponse(status_code=status,
                        content={'detail': str(exc), 'kind': exc.kind})


@app.exception_handler(LLMError)
def _llm_handler(request, exc: LLMError):
    status = _LLM_STATUS.get(exc.kind, 502)
    log.warning('LLM | ERROR | kind=%s | status=%d', exc.kind, status)
    return JSONResponse(status_code=status,
                        content={'detail': str(exc)[:400], 'kind': exc.kind})


@app.exception_handler(RoomError)
def _room_handler(request, exc: RoomError):
    status = status_for(exc.kind)
    log.warning('ROOM | %s | status=%d | %s', exc.kind, status, str(exc)[:160])
    return JSONResponse(status_code=status,
                        content={'detail': str(exc), 'kind': exc.kind})


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #
def check_skills(agent_id, skills):
    if agent_id not in {a['id'] for a in store.agents()}:
        raise HTTPException(404, 'Agent not found')
    try:
        require_permissions(store, agent_id, skills)
    except PermissionError as exc:
        log.warning('PERMISSION DENIED | agent=%s | %s', agent_id, exc)
        raise HTTPException(403, str(exc)) from exc


class AgentInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    role: str = Field(min_length=1, max_length=100)
    age: int | None = Field(default=None, ge=0, le=120)
    occupation: str = Field(default='', max_length=100)
    hobbies: str = Field(default='', max_length=1000)
    description: str = Field(default='', max_length=3000)
    knowledge: str = Field(default='', max_length=16000)
    interests: str = Field(default='', max_length=2000)
    system_instructions: str = Field(default='', max_length=8000)
    llm_provider: str = Field(default='', max_length=300)
    llm_model: str = Field(default='', max_length=200)


class TaskInput(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    instructions: str = Field(min_length=1, max_length=20000)
    agent_ids: list[str] = Field(min_length=1, max_length=500)


# --------------------------------------------------------------------------- #
# Core app / status
# --------------------------------------------------------------------------- #
@app.get('/')
def index():
    return FileResponse(ROOT / 'static' / 'index.html')


@app.get('/api/status')
def status():
    with store.connection() as db:
        bench = {r['status']: r['n'] for r in db.execute(
            'SELECT status,COUNT(*) AS n FROM benchmark_runs GROUP BY status')}
    runtime = settings.get_runtime()
    return {'agents': len(store.agents()), 'runs': len(store.runs()),
            'workers': orchestrator.max_workers, 'model': provider.model,
            'endpoint': provider.base_url,
            'archived_agents': store.archived_agent_count(),
            'benchmarks': bench,
            'runtime': runtime.model_dump(),
            'llm': dict(llm_status),
            'personas': 5}


# --------------------------------------------------------------------------- #
# Agents (passport CRUD + archive/restore + personas)
# --------------------------------------------------------------------------- #
@app.get('/api/agents')
def agents(archived: bool = False):
    if archived:
        with store.connection() as db:
            return [dict(r) for r in db.execute(
                'SELECT * FROM agents WHERE is_active=0 ORDER BY created_at,id')]
    return store.agents()


@app.post('/api/agents', status_code=201)
def add_agent(payload: AgentInput):
    item = store.add_agent(payload.model_dump())
    room_engine.provision_agent(store, item['id'])  # identity + scopes + 16 skills
    return item


@app.put('/api/agents/{agent_id}')
def update_agent(agent_id: str, payload: AgentInput):
    if agent_id not in {a['id'] for a in store.agents()}:
        raise HTTPException(404, 'Active agent not found')
    # Partial payloads only touch the provided fields (exclude_unset).
    store.update_agent(agent_id, payload.model_dump(exclude_unset=True))
    return store.get_agent(agent_id)


@app.get('/api/agents/{agent_id}')
def agent_detail(agent_id: str):
    agent = store.get_agent(agent_id)
    if not agent:
        raise HTTPException(404, 'Agent not found')
    return {'agent': agent, 'history': store.agent_history(agent_id),
            'skills': store.skill_memory(agent_id),
            'permissions': get_permissions(store, agent_id)}


class StatusInput(BaseModel):
    status: Literal['active', 'archived']


@app.post('/api/agents/{agent_id}/archive')
def archive_agent(agent_id: str):
    return _set_status(agent_id, 'archived')


@app.post('/api/agents/{agent_id}/restore')
def restore_agent(agent_id: str):
    return _set_status(agent_id, 'active')


def _set_status(agent_id: str, status: str):
    if not store.get_agent(agent_id):
        raise HTTPException(404, 'Agent not found')
    with store.connection() as db:
        active = db.execute(
            """SELECT COUNT(*) FROM benchmark_agent_runs bar
               JOIN benchmark_runs r ON r.id=bar.run_id
               WHERE bar.agent_id=? AND r.status IN ('queued','running')""",
            (agent_id,)).fetchone()[0]
    if active and status == 'archived':
        raise HTTPException(409, 'Agent has an active benchmark run')
    store.set_agent_status(agent_id, status)
    log.info('AGENT | %s | agent=%s', status.upper(), agent_id)
    return {'id': agent_id, 'status': status}


@app.post('/api/personas/register', status_code=201)
def personas_register():
    result = register_personas(store)
    # Idempotent room provisioning for every persona (existing or new).
    for agent in store.agents():
        room_engine.provision_agent(store, agent['id'])
    return {'created': result['created'], 'skipped': result['skipped'],
            'total': result['total'],
            'note': 'Fictional QA personas; idempotent registration'}


@app.post('/api/agents/seed-demo')
def seed_demo():
    raise HTTPException(410, 'Bulk demo seeding has been retired. Use Create agent to add agents individually.')


# --------------------------------------------------------------------------- #
# Agent factory — one agent per provider model (auto-detected, idempotent)
# --------------------------------------------------------------------------- #
class FromModelsInput(BaseModel):
    #: Optional subset of detected model ids; None creates one agent per
    #: every model the configured provider reports.
    models: list[str] | None = None
    name_prefix: str = Field(default='', max_length=40)
    role: str = Field(default='Model specialist', max_length=100)


@app.post('/api/agents/from-models', status_code=201)
def agents_from_models(payload: FromModelsInput):
    """Detect models from the configured LLM provider and create one agent
    per model, each bound to its own ``llm_model``.

    Idempotent: models already bound to an ACTIVE agent are skipped; a model
    bound only to archived agents may be recreated (archiving releases it).
    The API key never leaves the encrypted provider settings and is
    never echoed back; agents inherit the shared endpoint/key.
    """
    try:
        detected = provider.list_models()
    except LLMError as exc:
        raise HTTPException(502, f'Model discovery failed ({exc.kind}): '
                                 f'{str(exc)[:200]}') from exc
    # `models: null` -> every detected model; an explicit list (even empty)
    # is honored as given, so `[]` fails fast instead of silently creating
    # agents for everything the provider reports.
    raw = detected if payload.models is None else payload.models
    wanted = [str(m).strip() for m in raw if str(m).strip()]
    if not wanted:
        if payload.models is not None:
            raise HTTPException(400, 'models list is empty')
        raise HTTPException(400, 'provider reported no models')
    with store.connection() as db:
        # Active-only: an archived agent no longer holds its model hostage —
        # the factory may create a fresh agent for it (restore still works
        # independently; llm_model is not a unique constraint by design).
        taken = {r['llm_model'] for r in db.execute(
            "SELECT DISTINCT llm_model FROM agents "
            "WHERE llm_model IS NOT NULL AND llm_model != '' AND is_active=1")}
    created, skipped = [], []
    for model_id in wanted:
        if model_id in taken:
            skipped.append({'model': model_id, 'reason': 'already_assigned'})
            continue
        name = (payload.name_prefix + model_id)[:100]
        item = store.add_agent({
            'name': name, 'role': payload.role, 'llm_model': model_id,
            'description': f'Auto-created for provider model {model_id}. '
                           'Rename it freely in the passport form.'})
        room_engine.provision_agent(store, item['id'])
        created.append({'id': item['id'], 'name': name, 'llm_model': model_id})
        taken.add(model_id)
    log.info('AGENT FACTORY | detected=%d created=%d skipped=%d',
             len(detected), len(created), len(skipped))
    return {'detected': detected, 'created': created, 'skipped': skipped,
            'note': 'Each agent is bound to its model id (llm_model) and uses '
                    'the shared provider endpoint/key; rename any agent via '
                    'PUT /api/agents/{id}. Keys are never returned.'}


# --------------------------------------------------------------------------- #
# Task runs (unchanged behaviour)
# --------------------------------------------------------------------------- #
@app.get('/api/runs')
def runs():
    return store.runs()


@app.get('/api/runs/{run_id}')
def run_detail(run_id: str):
    detail = store.run_detail(run_id)
    if not detail:
        raise HTTPException(404, 'Task run not found')
    return detail


@app.post('/api/runs', status_code=202)
def create_run(payload: TaskInput):
    try:
        run_id = orchestrator.submit(payload.title, payload.instructions, payload.agent_ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {'id': run_id}


# --------------------------------------------------------------------------- #
# Mode A — external form inspection (read-only)
# --------------------------------------------------------------------------- #
class FormInspection(BaseModel):
    url: str = Field(max_length=2048)


@app.post('/api/forms/inspect')
def form_inspection(payload: FormInspection):
    log.info('FORM INSPECT | started (read-only) | mode=inspection')
    try:
        result = inspect_form(payload.url)
        result['mode'] = 'inspection'
        log.info('FORM INSPECT | completed | fields=%d | visible section only',
                 len(result.get('fields', [])))
        return result
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, str(exc)[:500]) from exc


# --------------------------------------------------------------------------- #
# LLM provider settings (never exposes keys)
# --------------------------------------------------------------------------- #
class ProviderInput(BaseModel):
    endpoint: str = Field(max_length=2048)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=4096)
    timeout: float | None = Field(default=None, gt=0, le=600)
    max_retries: int | None = Field(default=None, ge=0, le=6)


def provider_settings_from(payload: ProviderInput) -> tuple[ProviderSettings, str | None]:
    url = urlsplit(payload.endpoint)
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username
            or url.password or url.query or url.fragment):
        raise HTTPException(400, 'Invalid endpoint URL')
    if url.scheme == 'http' and url.hostname not in ('localhost', '127.0.0.1', '::1'):
        raise HTTPException(400, 'Use HTTPS for remote providers')
    current = provider.snapshot()
    if payload.api_key is None:
        # None = keep the existing key when the endpoint is unchanged.
        key = provider.api_key if payload.endpoint.rstrip('/') == current.endpoint else ''
    else:
        key = payload.api_key
    settings_obj = ProviderSettings(
        endpoint=payload.endpoint.rstrip('/'), model=payload.model,
        timeout=payload.timeout or current.timeout,
        max_retries=current.max_retries if payload.max_retries is None
        else payload.max_retries,
        temperature=current.temperature)
    return settings_obj, key


@app.get('/api/settings/provider')
def provider_settings():
    snap = provider.snapshot()
    return {'endpoint': snap.endpoint, 'model': snap.model, 'has_key': snap.has_key,
            'timeout': snap.timeout, 'max_retries': snap.max_retries,
            'temperature': snap.temperature}


@app.post('/api/settings/provider/test')
def provider_test(payload: ProviderInput):
    settings_obj, key = provider_settings_from(payload)
    result = provider.test_with(settings_obj, key)
    refresh_llm_status(result)
    if not result['connected']:
        raise HTTPException(400, f"Provider test failed ({result.get('kind')}): "
                                 f"{result.get('message', '')[:200]}")
    return result


@app.put('/api/settings/provider')
def provider_save(payload: ProviderInput):
    if any(r['status'] in ('queued', 'running') for r in store.runs()):
        raise HTTPException(409, 'Wait for active tasks to finish before changing provider')
    settings_obj, key = provider_settings_from(payload)
    provider.apply(settings_obj, key)
    refresh_llm_status({'connected': None})
    log.info('PROVIDER | applied | endpoint=%s | model=%s', settings_obj.endpoint,
             settings_obj.model)
    return provider_settings()


@app.get('/api/settings/provider/models')
def provider_models():
    try:
        models = provider.list_models()
    except LLMError:
        raise
    return {'models': models, 'endpoint': provider.base_url}


@app.get('/api/llm/check')
def llm_check():
    result = provider.test_connection()
    refresh_llm_status(result)
    return {'connected': result['connected'], 'model': provider.model,
            'endpoint': provider.base_url, 'kind': result.get('kind'),
            'latency_ms': result.get('latency_ms')}


# --------------------------------------------------------------------------- #
# Runtime settings (browser, workers, limits, logging)
# --------------------------------------------------------------------------- #
class RuntimeInput(BaseModel):
    browser_engine: Literal['auto', 'playwright', 'selenium'] | None = None
    headless: bool | None = None
    workers: int | None = Field(default=None, ge=1, le=10)
    execution_timeout_s: int | None = Field(default=None, ge=10, le=3600)
    max_actions: int | None = Field(default=None, ge=1, le=500)
    max_retries: int | None = Field(default=None, ge=0, le=5)
    log_level: Literal['debug', 'info', 'warning', 'error'] | None = None
    log_sensitive: bool | None = None


@app.get('/api/settings/runtime')
def runtime_get():
    return settings.get_runtime().model_dump()


@app.put('/api/settings/runtime')
def runtime_put(payload: RuntimeInput):
    current = settings.get_runtime()
    data = current.model_dump()
    for key, value in payload.model_dump(exclude_none=True).items():
        data[key] = value
    new = RuntimeSettings.model_validate(data)
    active = (any(r['status'] in ('queued', 'running') for r in store.runs())
              or any(r['status'] in ('queued', 'running')
                     for r in benchmark_manager.list_runs()))
    if new.workers != current.workers and active:
        raise HTTPException(409, 'Wait for active runs before changing worker count')
    settings.set_runtime(new)
    browsers.update_settings(new)
    if new.workers != current.workers:
        orchestrator.set_workers(new.workers)
    import logging as _logging
    _logging.getLogger('NX').setLevel(
        getattr(_logging, new.log_level.upper()))
    log.info('RUNTIME | updated | engine=%s | headless=%s | workers=%d',
             new.browser_engine, new.headless, new.workers)
    return new.model_dump()


# --------------------------------------------------------------------------- #
# Skill permissions + local skill QA (unchanged behaviour)
# --------------------------------------------------------------------------- #
class SkillInput(BaseModel):
    skills: list[str] = Field(max_length=30)


@app.get('/api/agents/{agent_id}/permissions')
def permissions(agent_id: str):
    check_skills(agent_id, [])
    return {'skills': get_permissions(store, agent_id), 'available': sorted(SKILLS)}


@app.put('/api/agents/{agent_id}/permissions')
def permissions_save(agent_id: str, payload: SkillInput):
    check_skills(agent_id, [])
    try:
        return {'skills': save_permissions(store, agent_id, payload.skills)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post('/api/agents/{agent_id}/browser-qa')
def browser_qa(agent_id: str):
    if not store.get_agent(agent_id):
        raise HTTPException(404, 'Agent not found')
    check_skills(agent_id, QA_SKILLS)

    def record(event):
        store.record_skill(agent_id, event['skill'], event['status'] == 'completed',
                           str(event))
    try:
        return {'events': exercise_skills(agent_id, record)}
    except Exception as exc:
        raise HTTPException(400, str(exc)[:500]) from exc


@app.post('/api/agents/{agent_id}/form-qa')
def form_qa(agent_id: str, engine: Literal['auto', 'playwright', 'selenium'] = 'auto'):
    log.info('EXECUTION | agent=%s | engine=%s | mode=skill_qa | scope=local_fixture',
             agent_id, engine)
    started = time.monotonic()
    check_skills(agent_id, {'local_browser_qa', 'open_url', 'type_text',
                            'select_option', 'fill_form', 'click', 'verify_action'})
    try:
        result = run_form_qa(engine)
        log.info('EXECUTION | completed | verified=%s | elapsed=%.2fs | no external submission',
                 result.get('verified'), time.monotonic() - started)
        store.record_skill(agent_id, 'fill_form', True, str(result))
        return {**result, 'mode': 'skill_qa'}
    except Exception as exc:
        log.error('EXECUTION | failed | %s', type(exc).__name__)
        store.record_skill(agent_id, 'fill_form', False, type(exc).__name__)
        raise HTTPException(400, 'Local form QA failed: ' + type(exc).__name__) from exc


# --------------------------------------------------------------------------- #
# Mode C — genuine respondent answer mapping
# --------------------------------------------------------------------------- #
class AnswerMapping(BaseModel):
    url: str = Field(max_length=2048)
    supplied_answers: dict[str, str | list[str]] = Field(max_length=200)


@app.post('/api/agents/{agent_id}/form-map')
def form_map(agent_id: str, payload: AnswerMapping):
    check_skills(agent_id, {'google_forms_inspection'})
    if not payload.supplied_answers:
        raise HTTPException(400, 'Supply genuine answers before mapping.')
    schema = inspect_form(payload.url)
    fields = schema.get('fields', [])
    if not fields:
        raise HTTPException(400, 'No supported fields detected.')
    log.info('ANSWER MAPPING | agent=%s | mode=genuine_assist | fields=%d',
             agent_id, len(fields))
    result = map_answers(orchestrator.client, schema, payload.supplied_answers)
    log.info('ANSWER MAPPING | completed | mapped=%d | draft only',
             len(result['answers']))
    return result


# --------------------------------------------------------------------------- #
# Mode B — isolated agent benchmark
# --------------------------------------------------------------------------- #
class BenchmarkStart(BaseModel):
    benchmark_id: str | None = None
    agent_ids: list[str] = Field(min_length=1, max_length=5)
    engine: Literal['auto', 'playwright', 'selenium'] | None = None


class BenchmarkDefinition(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=2000)
    instructions: str = Field(default='', max_length=4000)
    schema_data: dict = Field(default_factory=dict, alias='schema')


@app.post('/api/benchmarks/definitions', status_code=201)
def benchmark_create(payload: BenchmarkDefinition):
    try:
        spec = benchmark_manager.create_spec(
            payload.name, payload.schema_data, payload.description, payload.instructions)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, f'Invalid benchmark schema: {exc}') from exc
    return spec


@app.get('/api/benchmarks/definitions')
def benchmark_definitions():
    return benchmark_manager.list_specs()


@app.post('/api/benchmarks', status_code=202)
def benchmark_start(payload: BenchmarkStart):
    ids = list(dict.fromkeys(payload.agent_ids))
    for agent_id in ids:
        check_skills(agent_id, set(REQUIRED_SKILLS))
    spec_id = payload.benchmark_id or 'builtin-default'
    try:
        run_id = benchmark_manager.start(spec_id, ids, payload.engine)
    except KeyError as exc:
        raise HTTPException(404, f'Benchmark definition not found: {spec_id}') from exc
    except FileExistsError as exc:
        raise HTTPException(409, f'Identical benchmark run already active: {exc.args[0]}'
                         ) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    log.info('BENCHMARK | queued | run=%s | agents=%d | mode=isolated',
             run_id, len(ids))
    return {'run_id': run_id, 'status': 'queued', 'mode': 'isolated'}


@app.get('/api/benchmarks')
def benchmark_list():
    return {'definitions': benchmark_manager.list_specs(),
            'runs': benchmark_manager.list_runs()}


@app.get('/api/benchmarks/{run_id}')
def benchmark_detail(run_id: str):
    detail = benchmark_manager.get_run(run_id)
    if not detail:
        raise HTTPException(404, 'Benchmark run not found')
    return detail


@app.post('/api/benchmarks/{run_id}/cancel')
def benchmark_cancel(run_id: str):
    try:
        cancelled = benchmark_manager.cancel(run_id)
    except KeyError as exc:
        raise HTTPException(404, 'Benchmark run not found') from exc
    return {'run_id': run_id, 'cancelled': cancelled,
            'status': 'cancelled' if cancelled else 'already_finished'}


@app.get('/api/benchmarks/{run_id}/events')
def benchmark_events(run_id: str, after: int = 0):
    if not benchmark_manager.get_run(run_id):
        raise HTTPException(404, 'Benchmark run not found')
    rows = benchmark_manager.events_for(run_id, after=after)
    return {'events': rows, 'last_id': rows[-1]['id'] if rows else after}


@app.get('/api/benchmarks/{run_id}/comparison')
def benchmark_comparison(run_id: str):
    result = benchmark_manager.comparison(run_id)
    if result is None:
        raise HTTPException(404, 'Benchmark run not found')
    return result


@app.get('/api/benchmarks/{run_id}/report')
def benchmark_report(run_id: str, format: str = 'json'):
    if format not in ('json', 'csv', 'html'):
        raise HTTPException(400, 'Format must be json, csv or html')
    try:
        saved = reports_engine.save_report(store, benchmark_manager, run_id, format)
    except KeyError as exc:
        raise HTTPException(404, 'Benchmark run not found') from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    media = {'json': 'application/json', 'csv': 'text/csv',
             'html': 'text/html'}[format]
    return Response(content=saved['content'], media_type=f'{media}; charset=utf-8',
                    headers={'Content-Disposition':
                             f'attachment; filename="benchmark-report-{run_id}.{format}"'})


@app.get('/api/benchmarks/{run_id}/stream')
def benchmark_stream(run_id: str):
    """SSE stream of structured execution events for live monitoring."""
    if not benchmark_manager.get_run(run_id):
        raise HTTPException(404, 'Benchmark run not found')

    def generate():
        last_id = 0
        deadline = time.monotonic() + 600
        yield f'data: {json.dumps({"type": "open", "run_id": run_id})}\n\n'
        while time.monotonic() < deadline:
            rows = benchmark_manager.events_for(run_id, after=last_id)
            for row in rows:
                last_id = max(last_id, row['id'])
                yield f'data: {json.dumps({"type": "event", "event": row})}\n\n'
            detail = benchmark_manager.get_run(run_id)
            if detail and detail['status'] in (
                    'completed', 'partial', 'failed', 'cancelled'):
                yield f'data: {json.dumps({"type": "end", "status": detail["status"]})}\n\n'
                return
            time.sleep(0.5)
        yield f'data: {json.dumps({"type": "timeout"})}\n\n'

    return StreamingResponse(generate(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache',
                                      'X-Accel-Buffering': 'no'})


# --------------------------------------------------------------------------- #
# Mode C — approvals, authorized autofill, blocked external submission
# --------------------------------------------------------------------------- #
class ApprovalInput(BaseModel):
    agent_id: str
    payload: dict = Field(default_factory=dict)


class DecisionInput(BaseModel):
    approve: bool


@app.post('/api/approvals', status_code=201)
def approval_create(payload: ApprovalInput):
    check_skills(payload.agent_id, set(REQUIRED_SKILLS))
    data = payload.payload
    if not data.get('schema') or not data.get('answers'):
        raise HTTPException(400, 'payload must contain schema and answers')
    from .form_schema import validate_answers
    from .models import FormSchema
    try:
        schema = FormSchema.model_validate(data['schema'])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f'Invalid schema: {exc}') from exc
    report = validate_answers(schema, data['answers'])
    if not report.valid:
        raise HTTPException(400, 'Draft fails validation: '
                           + '; '.join(e.message for e in report.errors[:3]))
    item = create_approval(store, payload.agent_id,
                           {**data, 'mode': 'genuine_assist'})
    return {'approval_id': item['id'], 'status': item['status'],
            'mode': 'genuine_assist'}


@app.get('/api/approvals/{approval_id}')
def approval_get(approval_id: str):
    item = get_approval(store, approval_id)
    if not item:
        raise HTTPException(404, 'Approval not found')
    item.pop('payload', None)  # keep payload out of list responses
    return item


@app.post('/api/approvals/{approval_id}/decision')
def approval_decision(approval_id: str, payload: DecisionInput):
    try:
        item = decide_approval(store, approval_id, payload.approve)
    except GenuineError:
        raise
    return {'approval_id': item['id'], 'status': item['status']}


@app.post('/api/approvals/{approval_id}/autofill')
def approval_autofill(approval_id: str,
                      engine: Literal['auto', 'playwright', 'selenium'] = 'auto'):
    try:
        return run_autofill(store, browsers, events, approval_id, engine)
    except GenuineError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.error('AUTOFILL | failed | %s', type(exc).__name__)
        raise HTTPException(400, f'Autofill failed: {type(exc).__name__}') from exc


@app.post('/api/approvals/{approval_id}/submit-external')
def approval_submit_external(approval_id: str, url: str = ''):
    """Registry-gated external submission. Unauthorized URLs keep returning
    501 external_submission_blocked; authorized URLs proceed through the
    arena execution path (approval + EXTERNAL scope re-checked there)."""
    try:
        return submit_external(url, approval_id, store)
    except GenuineError:
        raise


# --------------------------------------------------------------------------- #
# Agent Room — identity, memory, notebook, skills, permissions, learning
# --------------------------------------------------------------------------- #
class IdentityInput(BaseModel):
    personality: str | None = Field(default=None, max_length=4000)
    objective: str | None = Field(default=None, max_length=4000)
    status: Literal['idle', 'working', 'learning', 'blocked'] | None = None


class MemoryInput(BaseModel):
    kind: Literal['short_term', 'long_term', 'episodic', 'semantic',
                  'procedural', 'reflective', 'shared']
    content: str = Field(min_length=1, max_length=8000)
    source: str = Field(default='', max_length=300)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class MemoryUpdate(BaseModel):
    content: str | None = Field(default=None, max_length=8000)
    source: str | None = Field(default=None, max_length=300)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    change_note: str = Field(default='', max_length=300)


class FlagInput(BaseModel):
    reason: str = Field(default='', max_length=300)


class NotebookInput(BaseModel):
    section: Literal['notes', 'observations', 'learning_journal',
                     'mistake_log', 'ideas', 'experiments', 'reflections',
                     'skill_development', 'todo', 'references']
    title: str = Field(default='', max_length=200)
    body: str = Field(default='', max_length=8000)
    visibility: Literal['private', 'shared'] = 'private'


class NotebookUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, max_length=8000)
    section: str | None = Field(default=None, max_length=50)


class SkillProposalInput(BaseModel):
    skill_key: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)
    steps: list[str] = Field(min_length=1, max_length=50)
    required_permissions: list[str] = Field(default_factory=lambda: ['READ'],
                                            max_length=10)
    input_schema: dict = Field(default_factory=dict)
    output_schema: dict = Field(default_factory=dict)
    timeout_s: int = Field(default=60, ge=1, le=600)


class ScopesInput(BaseModel):
    """Administrator scope grant. ``admin_confirm`` must be explicitly true:
    there is no agent-callable path that can omit it (no self-elevation)."""
    scopes: dict[str, bool]
    admin_confirm: bool = False


class SkillInvokeInput(BaseModel):
    payload: dict = Field(default_factory=dict)


class LearnInput(BaseModel):
    objective: str = Field(min_length=1, max_length=4000)
    required_scopes: list[str] = Field(default_factory=lambda: ['READ', 'WRITE'],
                                       max_length=6)
    propose: dict | None = None
    auto_activate: bool = False


class KnowledgeInput(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=8000)
    kind: Literal['finding', 'procedure', 'report', 'reference'] = 'finding'


class KnowledgeDecision(BaseModel):
    approve: bool
    decided_by: str = Field(default='admin', max_length=100)


class MessageInput(BaseModel):
    to_agent_id: str
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=8000)
    kind: Literal['message', 'delegation'] = 'message'


class MessageStatusInput(BaseModel):
    status: Literal['pending', 'accepted', 'declined', 'completed']


class SecretInput(BaseModel):
    secret_key: str = Field(min_length=1, max_length=100)
    value: str = Field(max_length=8000)


def _require_agent(agent_id: str):
    if not store.get_agent(agent_id):
        raise HTTPException(404, 'Agent not found')


@app.get('/api/room')
def room_dashboard():
    """Central Agent Room dashboard: all rooms at a glance."""
    return room_engine.dashboard(store)


@app.get('/api/room/agents/{agent_id}')
def room_detail(agent_id: str):
    _require_agent(agent_id)
    return room_engine.room_overview(store, agent_id)


@app.put('/api/room/agents/{agent_id}/identity')
def room_identity(agent_id: str, payload: IdentityInput):
    _require_agent(agent_id)
    return room_engine.update_identity(
        store, agent_id, personality=payload.personality,
        objective=payload.objective, status=payload.status)


# -- memory ---------------------------------------------------------------- #
@app.get('/api/room/agents/{agent_id}/memories')
def room_memories(agent_id: str, kind: str | None = None, q: str = '',
                  include_flagged: bool = True, limit: int = 100):
    _require_agent(agent_id)
    return {'memories': memory_engine.list_memories(
        store, agent_id, kind=kind, query=q, include_flagged=include_flagged,
        limit=limit),
        'summary': memory_engine.memory_summary(store, agent_id),
        'kinds': list(memory_engine.MEMORY_KINDS)}


@app.post('/api/room/agents/{agent_id}/memories', status_code=201)
def room_memory_add(agent_id: str, payload: MemoryInput):
    _require_agent(agent_id)
    return memory_engine.add_memory(
        store, agent_id, payload.kind, payload.content,
        source=payload.source, confidence=payload.confidence)


@app.put('/api/room/memories/{memory_id}')
def room_memory_update(memory_id: str, payload: MemoryUpdate):
    return memory_engine.update_memory(
        store, memory_id, content=payload.content, source=payload.source,
        confidence=payload.confidence, change_note=payload.change_note)


@app.post('/api/room/memories/{memory_id}/flag')
def room_memory_flag(memory_id: str, payload: FlagInput):
    return memory_engine.flag_memory(store, memory_id, payload.reason)


@app.post('/api/room/memories/{memory_id}/unflag')
def room_memory_unflag(memory_id: str):
    return memory_engine.unflag_memory(store, memory_id)


@app.get('/api/room/memories/{memory_id}/history')
def room_memory_history(memory_id: str):
    return {'history': memory_engine.memory_history(store, memory_id)}


@app.get('/api/room/shared-memories')
def room_shared_memories():
    return {'memories': memory_engine.shared_memories(store)}


# -- notebook -------------------------------------------------------------- #
@app.get('/api/room/notebook/sections')
def room_notebook_sections():
    return {'sections': [{'key': k, 'label': notebook_engine.SECTION_LABELS[k]}
                         for k in notebook_engine.NOTEBOOK_SECTIONS]}


@app.get('/api/room/agents/{agent_id}/notebook')
def room_notebook(agent_id: str, section: str | None = None, q: str = ''):
    _require_agent(agent_id)
    return {'entries': notebook_engine.list_entries(store, agent_id,
                                                    section=section, query=q),
            'summary': notebook_engine.notebook_summary(store, agent_id),
            'sections': list(notebook_engine.NOTEBOOK_SECTIONS)}


@app.post('/api/room/agents/{agent_id}/notebook', status_code=201)
def room_notebook_add(agent_id: str, payload: NotebookInput):
    _require_agent(agent_id)
    return notebook_engine.add_entry(
        store, agent_id, payload.section, payload.title, payload.body,
        visibility=payload.visibility)


@app.put('/api/room/notebook/{entry_id}')
def room_notebook_update(entry_id: str, payload: NotebookUpdate):
    return notebook_engine.update_entry(
        store, entry_id, title=payload.title, body=payload.body,
        section=payload.section)


@app.delete('/api/room/notebook/{entry_id}', status_code=204)
def room_notebook_delete(entry_id: str):
    notebook_engine.delete_entry(store, entry_id)
    return Response(status_code=204)


# -- skills ---------------------------------------------------------------- #
@app.get('/api/room/agents/{agent_id}/skills')
def room_skills(agent_id: str, status: str | None = None):
    _require_agent(agent_id)
    profile = skill_engine.skill_profile(store, agent_id)
    if status:
        profile['skills'] = [s for s in profile['skills']
                             if s['status'] == status]
    return profile


@app.post('/api/room/agents/{agent_id}/skills/propose', status_code=201)
def room_skill_propose(agent_id: str, payload: SkillProposalInput):
    _require_agent(agent_id)
    return skill_engine.propose_skill(store, agent_id, payload.model_dump())


@app.post('/api/room/agents/{agent_id}/skills/{skill_id}/validate')
def room_skill_validate(agent_id: str, skill_id: str):
    _require_agent(agent_id)
    return skill_engine.validate_skill(store, agent_id, skill_id)


@app.post('/api/room/agents/{agent_id}/skills/{skill_id}/activate')
def room_skill_activate(agent_id: str, skill_id: str):
    _require_agent(agent_id)
    return skill_engine.activate_skill(store, agent_id, skill_id)


@app.post('/api/room/agents/{agent_id}/skills/{skill_id}/retire')
def room_skill_retire(agent_id: str, skill_id: str):
    _require_agent(agent_id)
    return skill_engine.retire_skill(store, agent_id, skill_id)


@app.post('/api/room/agents/{agent_id}/skills/{skill_id}/reject')
def room_skill_reject(agent_id: str, skill_id: str, reason: str = ''):
    _require_agent(agent_id)
    return skill_engine.reject_skill(store, agent_id, skill_id, reason)


@app.post('/api/room/agents/{agent_id}/skills/{skill_key}/invoke')
def room_skill_invoke(agent_id: str, skill_key: str,
                      payload: SkillInvokeInput):
    _require_agent(agent_id)
    return skill_runtime.invoke(store, agent_id, skill_key, payload.payload,
                                browsers=browsers)


# -- permissions (administrator only) -------------------------------------- #
@app.get('/api/room/agents/{agent_id}/scopes')
def room_scopes(agent_id: str):
    _require_agent(agent_id)
    scopes = permission_engine.get_scopes(store, agent_id)
    return {'scopes': scopes,
            'level': permission_engine.level_of(scopes),
            'hierarchy': [{'level': l, 'scope': s}
                          for s, l in permission_engine.SCOPE_LEVEL.items()],
            'defaults': sorted(permission_engine.DEFAULT_GRANTS),
            'all_scopes': list(permission_engine.SCOPES)}


@app.put('/api/room/agents/{agent_id}/scopes')
def room_scopes_save(agent_id: str, payload: ScopesInput):
    """ADMINISTRATOR-ONLY. The explicit ``admin_confirm`` flag is mandatory:
    agents have no route that can grant scopes (no self-elevation)."""
    _require_agent(agent_id)
    if not payload.admin_confirm:
        raise HTTPException(
            403, 'Scope changes require administrator confirmation '
                 '(admin_confirm=true). Agents cannot modify their own '
                 'permissions.')
    before = permission_engine.get_scopes(store, agent_id)
    after = permission_engine.set_scopes(store, agent_id, payload.scopes,
                                         actor='admin')
    changed = {s: {'from': before[s], 'to': after[s]}
               for s in permission_engine.SCOPES if before[s] != after[s]}
    audit_engine.record(store, agent_id, 'permissions.scopes_updated',
                        actor='admin', status='ok', detail=str(changed))
    return {'scopes': after, 'level': permission_engine.level_of(after),
            'changed': changed}


# -- learning lifecycle ---------------------------------------------------- #
@app.post('/api/room/agents/{agent_id}/learn', status_code=201)
def room_learn(agent_id: str, payload: LearnInput):
    _require_agent(agent_id)
    return learning_engine.run_cycle(
        store, agent_id, payload.objective,
        required_scopes=payload.required_scopes, propose=payload.propose,
        auto_activate=payload.auto_activate)


# -- collaboration --------------------------------------------------------- #
@app.get('/api/room/knowledge')
def room_knowledge(status: str | None = 'approved', kind: str | None = None):
    return {'entries': collab_engine.list_knowledge(store, status=status,
                                                    kind=kind),
            'kinds': list(collab_engine.KNOWLEDGE_KINDS)}


@app.post('/api/room/agents/{agent_id}/knowledge', status_code=201)
def room_knowledge_propose(agent_id: str, payload: KnowledgeInput):
    _require_agent(agent_id)
    return collab_engine.propose_knowledge(
        store, agent_id, payload.title, payload.content, payload.kind)


@app.post('/api/room/knowledge/{entry_id}/decision')
def room_knowledge_decide(entry_id: str, payload: KnowledgeDecision):
    # decided_by is forced to a non-author actor by the engine: an agent can
    # never approve its own publication into the shared layer.
    return collab_engine.decide_knowledge(store, entry_id, payload.approve,
                                          decided_by=payload.decided_by)


@app.get('/api/room/agents/{agent_id}/messages')
def room_messages(agent_id: str, direction: str = 'inbox',
                  status: str | None = None):
    _require_agent(agent_id)
    return {'messages': collab_engine.list_messages(store, agent_id,
                                                    direction=direction,
                                                    status=status)}


@app.post('/api/room/agents/{agent_id}/messages', status_code=201)
def room_message_send(agent_id: str, payload: MessageInput):
    _require_agent(agent_id)
    if payload.to_agent_id == agent_id:
        raise HTTPException(400, 'An agent cannot message itself')
    return collab_engine.send_message(
        store, agent_id, payload.to_agent_id, payload.subject, payload.body,
        kind=payload.kind)


@app.post('/api/room/messages/{message_id}/status')
def room_message_status(message_id: str, payload: MessageStatusInput):
    return collab_engine.update_message_status(store, message_id,
                                               payload.status)


# -- secrets (values never returned) --------------------------------------- #
@app.get('/api/room/agents/{agent_id}/secrets')
def room_secrets(agent_id: str):
    _require_agent(agent_id)
    return {'secrets': secrets_engine.list_secrets(store, agent_id),
            'note': 'Values are encrypted and never returned by any API'}


@app.post('/api/room/agents/{agent_id}/secrets', status_code=201)
def room_secret_set(agent_id: str, payload: SecretInput):
    _require_agent(agent_id)
    return secrets_engine.set_secret(store, agent_id, payload.secret_key,
                                     payload.value)


@app.delete('/api/room/agents/{agent_id}/secrets/{secret_key}',
            status_code=204)
def room_secret_delete(agent_id: str, secret_key: str):
    secrets_engine.delete_secret(store, agent_id, secret_key)
    return Response(status_code=204)


# -- activity / audit ------------------------------------------------------ #
@app.get('/api/room/agents/{agent_id}/activity')
def room_activity(agent_id: str, limit: int = 100):
    _require_agent(agent_id)
    return {'activity': audit_engine.list_audit(store, agent_id, limit=limit)}


# -- digital board (live monitoring) --------------------------------------- #
@app.get('/api/room/board')
def room_board():
    """Digital board: status columns, current work, recent activity, tasks."""
    return room_engine.board(store)


# -- team tasks (agents work together) ------------------------------------- #
class TeamTaskInput(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    objective: str = Field(min_length=1, max_length=4000)
    agent_ids: list[str] = Field(min_length=1, max_length=8)
    auto_work: bool = True


class AssignmentCompleteInput(BaseModel):
    contribution: str = Field(min_length=1, max_length=8000)
    source: str = Field(default='local_deterministic', max_length=100)


@app.post('/api/room/team-tasks', status_code=201)
def room_team_task_create(payload: TeamTaskInput):
    """Create a team task; assigned agents start collaborating immediately
    (background, local deterministic contributions) when auto_work is true."""
    return teamwork_engine.create_task(
        store, payload.title, payload.objective, payload.agent_ids,
        auto_work=payload.auto_work)


@app.get('/api/room/team-tasks')
def room_team_tasks(status: str | None = None, limit: int = 50):
    return {'tasks': teamwork_engine.list_tasks(store, status=status,
                                                limit=limit),
            'statuses': list(teamwork_engine.TASK_STATUSES)}


@app.get('/api/room/team-tasks/{task_id}')
def room_team_task_detail(task_id: str):
    return teamwork_engine.get_task(store, task_id)


@app.post('/api/room/team-tasks/{task_id}/work')
def room_team_task_work(task_id: str):
    """(Re)start background collaboration for open assignments."""
    task = teamwork_engine.get_task(store, task_id)
    if task['status'] in ('completed', 'cancelled'):
        raise HTTPException(409, f"Task is {task['status']}")
    teamwork_engine.start_work(store, task_id)
    return teamwork_engine.get_task(store, task_id)


@app.post('/api/room/team-tasks/{task_id}/cancel')
def room_team_task_cancel(task_id: str):
    return teamwork_engine.cancel_task(store, task_id, actor='human')


@app.post('/api/room/team-tasks/{task_id}/assignments/{agent_id}/complete')
def room_team_task_complete(task_id: str, agent_id: str,
                            payload: AssignmentCompleteInput):
    """An agent submits its own result for one assignment."""
    _require_agent(agent_id)
    return teamwork_engine.complete_assignment(
        store, task_id, agent_id, payload.contribution, source=payload.source)


# -- auto-work scheduler (agents active from program start) ---------------- #
class SchedulerToggleInput(BaseModel):
    enabled: bool


@app.get('/api/room/scheduler')
def room_scheduler_status():
    return scheduler_engine.get_worker(store).status()


@app.post('/api/room/scheduler/toggle')
def room_scheduler_toggle(payload: SchedulerToggleInput):
    return scheduler_engine.get_worker(store).set_enabled(payload.enabled)


# --------------------------------------------------------------------------- #
# V7 — iterative agent executions (tool loop) + tool registry + form intel
# --------------------------------------------------------------------------- #
class ExecutionInput(BaseModel):
    objective: str = Field(min_length=1, max_length=8000)
    agent_ids: list[str] = Field(min_length=1, max_length=6)
    title: str = Field(default='', max_length=200)
    url: str = Field(default='', max_length=2048)
    share_context: bool = True
    max_iterations: int | None = Field(default=None, ge=1, le=50)
    max_tokens: int | None = Field(default=None, ge=1000, le=2_000_000)
    timeout_s: int | None = Field(default=None, ge=10, le=3600)
    verification: dict | None = None


@app.post('/api/executions', status_code=202)
def executions_create(payload: ExecutionInput):
    """Start tool-enabled executions (one per agent) in background threads.

    The shared source is extracted once and distributed to every selected
    agent (share_context, default on). Statuses follow the V7 objective
    table; 'completed' is only ever written after verification.
    """
    kwargs = {k: v for k, v in {
        'title': payload.title, 'url': payload.url,
        'share_context': payload.share_context,
        'max_iterations': payload.max_iterations,
        'max_tokens': payload.max_tokens, 'timeout_s': payload.timeout_s,
        'verification': payload.verification}.items() if v is not None}
    rows = agent_runtime.create_many(payload.agent_ids, payload.objective,
                                     **kwargs)
    for row in rows:
        agent_runtime.start(row['id'])
    log.info('EXECUTIONS | started | count=%d | agents=%s', len(rows),
             ','.join(a[:8] for a in payload.agent_ids))
    return {'executions': [agent_runtime.get(r['id'], with_steps=False)
                           for r in rows],
            'statuses': list(EXECUTION_STATUSES)}


@app.get('/api/executions')
def executions_list(agent_id: str | None = None, status: str | None = None,
                    limit: int = 50):
    return {'executions': agent_runtime.list(agent_id=agent_id, status=status,
                                             limit=limit),
            'statuses': list(EXECUTION_STATUSES)}


@app.get('/api/executions/{execution_id}')
def execution_detail(execution_id: str):
    """Execution Inspector: objective, status, evidence and every step."""
    return agent_runtime.get(execution_id)


@app.post('/api/executions/{execution_id}/cancel')
def execution_cancel(execution_id: str):
    return agent_runtime.cancel(execution_id)


@app.get('/api/tools')
def tool_registry_list(agent_id: str | None = None):
    """Tool registry: every executable tool, its schema, scope and (when an
    agent is supplied) whether that agent's backend profile grants it."""
    scopes = permission_engine.get_scopes(store, agent_id) if agent_id else None
    tools = []
    for tool in tool_registry_engine.list_tools():
        item = {'name': tool.name, 'description': tool.description,
                'scope': tool.scope, 'kind': tool.kind,
                'parameters': tool.parameters}
        if scopes is not None:
            item['granted'] = scopes.get(tool.scope, False)
        tools.append(item)
    return {'tools': tools,
            'scopes': list(permission_engine.SCOPES),
            'levels': permission_engine.SCOPE_LEVEL}


class FormIntelInput(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    share: bool = False
    agent_id: str = Field(default='', max_length=100)


@app.post('/api/forms/intel')
def form_intelligence_extract(payload: FormIntelInput):
    """Form Intelligence Engine: read-only extraction into structured JSON.

    share=true stores a shared context (extract once → distribute) instead
    of running a throwaway extraction.
    """
    try:
        if payload.share:
            result = form_intelligence_engine.extract_once(
                store, payload.url, kind='form', browsers=browsers,
                agent_id=payload.agent_id or 'admin')
        else:
            agent_id = payload.agent_id or 'admin'
            try:
                schema = form_intelligence_engine.extract(
                    payload.url, browsers=browsers, agent_id=agent_id)
            finally:
                browsers.close(agent_id)
            result = {'payload': schema, 'reused': False}
        return {'context': result, 'schema': result.get('payload') or {},
                'submission_enabled': False}
    except HTTPException:
        raise
    except BrowserError as exc:
        status = {'blocked_navigation': 403, 'browser_missing': 501,
                  'launch_failed': 501, 'navigation_timeout': 504}.get(
                      exc.kind, 400)
        raise HTTPException(status, f'{exc.kind}: {str(exc)[:400]}') from exc
    except Exception as exc:
        raise HTTPException(400, str(exc)[:500]) from exc


@app.get('/api/forms/intel/{context_id}')
def form_intelligence_context(context_id: str):
    item = form_intelligence_engine.get_shared_context(store, context_id)
    if not item:
        raise HTTPException(404, 'Shared context not found')
    return item


@app.get('/api/shared-context')
def shared_context_list(limit: int = 50):
    return {'contexts': form_intelligence_engine.list_shared_context(store,
                                                                     limit=limit)}


# --------------------------------------------------------------------------- #
# Agent Arena — authorized external form fill/submit + role-based answers
# --------------------------------------------------------------------------- #
class ArenaFormInput(BaseModel):
    url: str = Field(max_length=2048)
    label: str = Field(default='', max_length=200)
    notes: str = Field(default='', max_length=500)
    admin_confirm: bool = False


class ArenaAnswersInput(BaseModel):
    schema_data: dict = Field(default_factory=dict, alias='schema')


@app.get('/api/arena/forms')
def arena_forms():
    return {'authorized': arena_engine.list_authorized_forms(store),
            'note': 'Submission is only ever attempted for URLs in this '
                    'registry; everything else stays blocked (501).'}


@app.post('/api/arena/forms', status_code=201)
def arena_form_authorize(payload: ArenaFormInput):
    if not payload.admin_confirm:
        raise HTTPException(403, 'Authorizing an external form requires '
                                 'administrator confirmation '
                                 '(admin_confirm=true)')
    try:
        return arena_engine.authorize_form(store, payload.url, payload.label,
                                           payload.notes, actor='admin')
    except RoomError:
        raise


@app.delete('/api/arena/forms')
def arena_form_revoke(url: str):
    try:
        return arena_engine.revoke_form(store, url, actor='admin')
    except RoomError:
        raise


@app.post('/api/arena/agents/{agent_id}/answers')
def arena_generate_answers(agent_id: str, payload: ArenaAnswersInput):
    """Role + memory based draft (mode=arena, source=llm_role_synthetic)."""
    _require_agent(agent_id)
    if not payload.schema_data:
        raise HTTPException(400, 'schema is required')
    log.info('ARENA | role answers | agent=%s | mode=arena', agent_id)
    # Accept raw Mode A inspection results too (sections as id strings).
    try:
        schema = form_intelligence_engine.ensure_form_schema(payload.schema_data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)[:300]) from exc
    return arena_engine.generate_answers(store, orchestrator.client, agent_id,
                                         schema)


# -- one-shot pipeline: inspect -> draft -> approve -> submit ---------------- #
class OneShotInput(BaseModel):
    url: str = Field(max_length=2048)
    agent_id: str = Field(min_length=1, max_length=64)


@app.post('/api/arena/one-shot', status_code=201)
def arena_one_shot(payload: OneShotInput):
    """One-shot Google Form automation, stage 1 of 3.

    Inspects the form read-only (Mode A), drafts answers from the agent's own
    persona (llm_role_synthetic) and stages a PENDING approval. Nothing is
    filled or submitted at this stage; decide via
    ``POST /api/approvals/{id}/decision`` and submit via
    ``POST /api/arena/one-shot/{id}/submit``.
    """
    _require_agent(payload.agent_id)
    check_skills(payload.agent_id, set(REQUIRED_SKILLS))
    log.info('ONE_SHOT | pipeline start | agent=%s', payload.agent_id)
    try:
        return form_pipeline_engine.run_one_shot(
            store, orchestrator.client, payload.agent_id, payload.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)[:500]) from exc
    except (HTTPException, LLMError, GenuineError, RoomError):
        raise
    except Exception as exc:  # noqa: BLE001 - honest classification, no traceback
        raise HTTPException(400,
                            f'One-shot inspection failed: '
                            f'{type(exc).__name__}: {str(exc)[:300]}') from exc


@app.post('/api/arena/one-shot/{approval_id}/submit')
def arena_one_shot_submit(approval_id: str):
    """One-shot Google Form automation, stage 3 of 3 (after the decision).

    Registry-gated live fill + submit. Unauthorized URLs keep returning 501
    ``external_submission_blocked``; pending approvals 403; missing EXTERNAL
    scope 403 — all re-checked inside the arena execution path.
    """
    log.info('ONE_SHOT | submit request | approval=%s', approval_id[:8])
    return form_pipeline_engine.submit_one_shot(store, approval_id)


# --------------------------------------------------------------------------- #
# Analytics / overview
# --------------------------------------------------------------------------- #
@app.get('/api/overview')
def overview():
    return analytics_engine.overview(store, dict(llm_status))


@app.get('/api/analytics')
def analytics():
    with store.connection() as db:
        counts = {r['status']: r['n'] for r in db.execute(
            'SELECT status,COUNT(*) AS n FROM jobs GROUP BY status')}
        errors = [dict(r) for r in db.execute("""SELECT a.name,j.error,j.completed_at,r.title
            FROM jobs j JOIN agents a ON a.id=j.agent_id JOIN runs r ON r.id=j.run_id
            WHERE j.status='failed' ORDER BY j.completed_at DESC LIMIT 20""")]
    data = analytics_engine.analytics(store)
    data.update({'counts': counts, 'errors': errors,
                 'overview': analytics_engine.overview(store, dict(llm_status))})
    return data
