# NX Agent Studio V7 - Architecture

```
app.py                      entry point: .env loader → uvicorn("studio.web:app")
static/index.html           single-page dashboard (8 pages, no build step)
studio/
  web.py                    route-only adapter: Pydantic contracts, status codes, no logic
  models.py                 Pydantic types shared between all components
  migrations.py             versioned schema migrations + pre-migration backups
  config.py                 Fernet-encrypted provider credentials, settings store
  llm_provider.py           provider manager: chat/chat_messages(+tools), retries, circuit breaker
  planning.py               typed action schema, tool registry, orchestrator
  browser_engine.py         Playwright primary / Selenium fallback, isolated contexts, JS evaluate
  form_schema.py            typed form field schema + mapping to agent actions
  form_inspector.py         Mode A: read-only Google Forms inspection
  form_intelligence.py      V7: page → structured JSON schema, extract once → shared context
  tool_registry.py          V7: 18 scoped tools, OpenAI JSON schemas, audit redaction
  agent_runtime.py          V7: iterative tool loop, verification gate, budgets, statuses
                            (per-agent llm_model binding passed to every provider call)
  benchmark.py              run + agent executors, async orchestration
  events.py                 in-memory event bus (SSE + polling consumers)
  genuine.py                Mode C: map → verify → approve → autofill → (blocked) submit
  reports.py                JSON / CSV / HTML report generators
  analytics.py              aggregate metrics for the dashboard
  runtime.py                app singletons (store, provider, browsers, runtimes)
  personas.py               idempotent registration of the 5 fictional QA personas
  room_engine.py            Agent Room identity/dashboard + digital board
  memory_engine.py          7 memory kinds, versions, flagging, ownership
  notebook_engine.py        10-section personal notebook
  skill_engine.py           skill registry: 16 defaults + learned lifecycle
  skill_runtime.py          skill invocation gates (status → scope → timeout)
  permission_engine.py      scopes READ/WRITE/BROWSER/EXTERNAL/SYSTEM/ADMIN (L0–L5)
  learning_engine.py        10-step learning lifecycle
  collaboration.py          shared knowledge approval + agent messages
  secrets_manager.py        per-agent Fernet-encrypted secrets (never returned)
  audit_engine.py           append-only audit log
  teamwork.py               wave 2: team tasks, assignments, contributions
  scheduler.py              wave 2: auto-work scheduler (agents active on start)
  arena.py                  authorized-form registry + role-based fill/submit
                            (locator strategies ported from the Selenium samples:
                            normalized option matching, listbox open-then-pick,
                            per-row/row-major grids, span["Submit"] fallback)
  form_pipeline.py          one-shot: inspect → persona draft → pending approval
                            → registry-gated submit (gates re-checked in arena)
data/
  studio.sqlite3            primary store (agents, runs, events, settings, approvals)
  studio.key                Fernet key for credential encryption (never committed)
  backups/                  pre-migration and pre-update database backups
  reports/                  generated reports
tests/
  conftest.py               STUDIO_DB isolation (pytest never touches the real DB)
  test_unit_*.py            pure-logic unit tests
  test_api_*.py             route/contract tests via TestClient
  test_agent_room.py        Agent Room + Arena tests
  test_teamwork.py          wave 2: team tasks, board, scheduler
  test_agent_runtime.py     V7: tool loop, permissions, verification, browser tests
  test_form_pipeline.py     one-shot pipeline: stages, gate chain, API flow
  test_model_factory.py     agent factory + model binding reaches the provider
  test_google_fill.py       browser: Google-like fill strategies (offline fixture)
  test_e2e_mocked_llm.py    full journey with a mocked LLM
  test_v2.py                browser tests (Playwright)
  smoke_real_llm.py         opt-in real-LLM smoke (never collected by pytest)
```

## Layering rules

1. **`web.py` has no business logic.** It validates with Pydantic, calls a module, and
   maps the result to an HTTP status. Anything reusable lives in `studio/` modules.
2. **Typed interfaces everywhere.** Components exchange Pydantic models (`models.py`),
   not raw dicts. Internal dictionaries are converted at the boundary.
3. **Permissions are enforced server-side.** Tool allowlists, runtime budgets and
   approval gates are checked in `runtime.py` / `genuine.py`, never trusted from the UI.
4. **State is explicit.** Runs are `queued → running → finished`; agents are
   `active | archived`; provider credentials are encrypted at rest.

## Request flow (Mode B benchmark)

```
POST /api/benchmarks            → 202 {run_id, status: queued}
      runtime schedules run      → events: run.started
      per agent, per step        → events: step.started / tool.call / step.finished
      completion                 → events: agent.finished → run.finished
GET  /api/benchmarks/{id}/stream → SSE stream (or /events?after=N polling fallback)
GET  /api/benchmarks/{id}/comparison → typed comparison across agents
GET  /api/benchmarks/{id}/report?format=json|csv|html → artifact download
```

The run executor and the per-agent executor are separate: cancellation and step/time
budgets are enforced at both levels, and a failing agent never aborts the whole run.

## Browser isolation

Each agent gets its own browser context (fresh cookies/storage), a guarded navigation
layer (scheme/host allowlist, no CAPTCHA or auth bypass) and never shares state with
another agent. Mode B always targets the local synthetic sandbox (`sandbox: true`); Mode A
is strictly read-only; Mode C works on the mapped genuine form but stops before any
external submission.

## Event & log hygiene

Events carry structural data (`tool`, `status`, `duration_ms`) — never answer values.
`benchmark` events are redacted before they reach logs. Reports include only what the
report contract defines, and every artifact states its `mode` and whether completion was
*measured* or *estimated*.
