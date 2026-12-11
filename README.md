# NX Agent Studio V7

A self-hosted workbench for building, evaluating and operating **typed AI agents** — with an
explicit three-mode operating contract so that what the platform reports is always honest
about what it actually did. Each agent also lives in a persistent **Agent Room**: its own
identity, memory namespace, notebook, skill registry, permission profile and learning
lifecycle, plus an **Arena** for role-based form filling against explicitly authorized
external forms. V7 adds the **iterative tool-enabled agent runtime**: agents plan, call
browser/form/memory tools, observe real page state, and are only ever marked `Completed`
after their objective is verified against observed evidence.

> **The rule this platform is built around:** *isolated synthetic benchmark results are never
> presented as live form completions, and nothing is ever submitted to a form you do not
> control.* Mode B runs in an isolated browser context against a local sandbox; Mode C
> (genuine respondent assistance) stops at a human approval gate; external submission is
> only ever attempted for URLs an administrator has explicitly placed in the Arena
> authorized-form registry — every other URL returns `501`.

---

## Quick start (Windows)

```bat
setup.bat      :: checks Python 3.12+, installs deps + Playwright Chromium, seeds .env
start.bat      :: starts the studio at http://127.0.0.1:8769 (installs deps if missing)
stop.bat       :: stops the running studio and frees the port (port-aware, safe to re-run)
test.bat       :: runs the full staged test suite (unit/api/e2e + browser), JUnit XML in reports\
update.bat     :: backs up the DB, refreshes deps + Chromium, import-checks (migrations run on next start)
```

`start.bat` and `stop.bat` resolve the port the same way `app.py` does
(real env `STUDIO_PORT` → `.env` → `8769`), so they always target the right
instance. `start.bat` refuses to launch a second copy on a port already in use.

Manual equivalent (uses the `python` on your PATH — Python 3.12+):

```bat
python -m pip install -r requirements.txt
python -m playwright install chromium
python app.py            :: starts on 127.0.0.1:8769
```

Copy `.env.example` to `.env` to pre-seed configuration (the app loads `.env`
automatically; existing environment variables always win). Never commit `.env`.

### Requirements

- Python **3.12+** (the `studio` package uses modern typing; 3.13 is what CI runs on)
- Playwright **Chromium** (primary browser engine) — installed by `setup.bat` /
  `playwright install chromium`
- Selenium + a local Chrome/Edge driver (fallback engine; not exercised in CI — see
  *Known limitations*)

---

## The three operating modes

| Mode | Name | What it touches | What it may submit |
|------|------|-----------------|--------------------|
| **A** | Read-only inspection | The target URL, in a dedicated browser context | **Nothing.** `GET`-only navigation; submission controls are never used. |
| **B** | Isolated synthetic benchmark | A **local synthetic form sandbox** in an isolated per-agent browser context | Only the sandbox. Results are benchmark scores, never live completions. |
| **C** | Genuine respondent assistance | Your real form (via the mapping you approve) | **Nothing external by default** — the pipeline stops at `verified` and external submission returns `501` for any URL outside the authorized registry. |
| **Arena** | Authorized external action | A Google Form URL an administrator has explicitly authorized, after an approval decision and with the agent's `EXTERNAL` (L3) scope | Only registry-authorized URLs, single attempt, honest verified/unverified receipt — uncertain submissions are never auto-retried. |

Modes are never conflated: every report, event and API response carries an explicit
`mode` field, and benchmark runs record `sandbox: true`. Arena drafts are labeled
`mode: arena`, `source: llm_role_synthetic` — synthetic persona answers, never
presented as genuine respondent data.

---

## Agent Room

Every agent gets a persistent room (migration v2, additive + auto-backup):

- **Identity** — name, role, personality, objective, LLM config, memory namespace,
  status (`idle/working/learning/blocked`), configuration version. Persists across
  restarts and model changes.
- **Memory** — 7 kinds (`short_term`, `long_term`, `episodic`, `semantic`,
  `procedural`, `reflective`, `shared`) with timestamps, source, confidence, version
  history, and flagging for outdated/conflicting entries. Secrets live in a separate
  Fernet-encrypted store and are never returned by any API.
- **Notebook** — 10 fixed sections (notes, observations, learning journal, mistake
  log, ideas, experiments, reflections, skill development, todo, references).
- **Skills** — 16 default callable tools with schemas/permissions/timeouts, plus a
  `proposed → validated → active` lifecycle for self-developed skills (versioned,
  reversible, never able to bypass permissions).
- **Permissions** — granular scopes (`READ/WRITE/BROWSER/EXTERNAL/SYSTEM/ADMIN`)
  mapped to L0–L5. New agents default to `READ/WRITE/BROWSER`. **Agents can never
  self-elevate** — scope changes require an explicit administrator confirmation.
- **Learning lifecycle** — retrieve → plan → validate permissions → execute →
  evaluate → record → propose skill → validate → persist (10 steps, permission check
  before execution).
- **Collaboration** — shared knowledge with approval workflow (an author can never
  approve their own publication) and agent-to-agent messages/delegation.
- **Dashboard + audit** — central room overview in the UI and an append-only audit
  log of every sensitive action.

---

## V7 — iterative tool-enabled agent runtime

V6 agents produced LLM text but could not open a URL, observe a site or extract a
form — and tasks were marked *Completed* when only the model responded. V7 fixes
both problems:

- **Tool loop** (`agent_runtime.py`) — `queued → planning → running ⇄
  (tool_execution → observing) → verifying → learning → completed |
  partially_completed | blocked | failed | cancelled | awaiting_approval`.
  Budgets (max iterations, tokens, duration) and a cancellation flag are checked
  every iteration.
- **18 tools** (`tool_registry.py`) — browser open/read/extract/screenshot/click/
  type/select/scroll/wait/verify, `form.extract`, `context.read`, memory and
  notebook read/write, `learning.record`, `form.submit`. Every tool carries a JSON
  schema (OpenAI-compatible tool calling) and a **backend-enforced scope**; agents
  have no self-elevation path.
- **Form Intelligence Engine** (`form_intelligence.py`) — any authorized page or
  Google Form becomes a structured JSON schema (sections, questions, options,
  required flags, constraints); `submission_enabled` is always `false`.
- **Extract once → share** — the common source is extracted a single time and
  distributed to every selected agent as a `shared_context` (≈83% fewer extractions
  for a 6-agent team).
- **Honest statuses** — `Completed` is written only when every verification check
  (`url_opened`, `observed`, `content_contains`, `form_extracted`,
  `answer_produced`, `tool_used`) passes against tool observations. Unknown check
  types never pass, so success can never be faked.
- **Protocol detection** — native OpenAI-compatible tool calling at
  `http://127.0.0.1:31415/v1` when the gateway supports it (HTTP 400 flips the run
  to a validated structured-action JSON fallback; the detected protocol is recorded
  on the execution row).
- **Execution Inspector** — every tool call, redacted arguments, observation,
  duration and error is persisted in `execution_steps` and visible in the UI
  (Tasks page) and via `GET /api/executions/{id}`.
- **Digital board + team tasks + auto-work scheduler** (wave 2) — status columns
  per agent, team tasks where all selected agents collaborate (auto-work in the
  background), and a scheduler so agents activate on program start.

---

## One-shot Google Form automation + model-bound agents

- **One-shot pipeline** (`form_pipeline.py`, UI panel **ONE-SHOT**) — paste a
  Google Form link and the agent runs three separately observable stages:
  1. **Inspect & draft** (`POST /api/arena/one-shot`) — read-only Mode A
     inspection, `FormSchema` validation, then a persona draft generated from the
     agent's own role/memory (always labeled `llm_role_synthetic`) staged as a
     **pending** approval, with honest readiness blockers (URL not authorized,
     missing `EXTERNAL` scope, no answers). Nothing is filled or submitted.
  2. **Approve** (`POST /api/approvals/{id}/decision`) — an explicit human
     decision; no silent defaults.
  3. **Submit** (`POST /api/arena/one-shot/{id}/submit`) — registry-gated live
     fill + submit. All gates are re-checked server-side: unauthorized URL →
     `501 external_submission_blocked`, pending approval → `403`, missing
     `EXTERNAL` scope → `403`, unknown approval → `404`. One submit attempt only,
     with an honest verified/unverified receipt.
- **Fill strategies ported from the working Selenium samples**
  (`Google_Form_Automation*.py` → `arena.py`): normalized exact-then-substring
  option matching (`18-25` matches `18–25`), question containers by inspector
  index with a question-text fallback, Google's custom dropdown handled by
  opening the listbox and picking a visible page-level option, grid/Likert rows
  addressed per `<tr>` then row-major, a `span["Submit"]` fallback chain, and the
  "Submit another response" confirmation check. Verified offline in real Chromium
  against a Google-DOM-like fixture (`tests/test_google_fill.py`).
- **Model-bound agents** — `POST /api/agents/from-models` asks the configured
  provider for its model list and creates one agent per model, each bound via
  `llm_model` (idempotent: models bound to active agents are skipped — archiving
  an agent releases its model; rename any agent
  through the existing `PUT /api/agents/{id}`). The binding is **genuinely
  wired into execution**: every provider call made for that agent carries its
  model (`ProviderToolClient` / `_loop`), while agents without a bound model keep
  the provider default. The API key never leaves the encrypted provider settings
  and is never returned by any endpoint.

---

## Architecture (one paragraph)

`app.py` is a thin entry point (dotenv loader + server start). All business logic lives in
typed modules under `studio/`: Pydantic **models** (`models.py`), non-destructive
**migrations** (`migrations.py`, schema versioned, with pre-migration backups), encrypted
**provider credentials** (`config.py`, Fernet key in `<dbdir>/studio.key`), an **LLM
provider manager** (`llm_provider.py`, bounded retries + circuit breaker), a **typed action
schema + allowlisted tool registry** (`planning.py`, enforced permissions, max steps,
timeouts, cancellation), a **browser engine** with Playwright primary / Selenium fallback
(`browser_engine.py`), a **form schema mapper** (`form_schema.py`), a **benchmark
orchestrator** running asynchronously over SSE (`benchmark.py`, `events.py`), a **genuine
respondent workflow** with approval gates (`genuine.py`), **report generators** in
JSON/CSV/HTML (`reports.py`), **analytics** (`analytics.py`), and a **runtime/permission
layer** (`runtime.py`). The Agent Room is implemented as focused engines —
`room_engine.py` (identity/dashboard), `memory_engine.py`, `notebook_engine.py`,
`skill_engine.py` + `skill_runtime.py` (16 defaults, lifecycle, invocation gates),
`permission_engine.py` (scopes + L0–L5), `learning_engine.py` (10-step cycle),
`collaboration.py` (knowledge approval + messages), `secrets_manager.py` (encrypted,
never returned), `audit_engine.py`, and `arena.py` (authorized-form registry +
role-based fill/submit). V7 adds the **iterative runtime** — `agent_runtime.py`
(loop, verification gate, protocol detection, budgets), `tool_registry.py` (19
scoped tools + OpenAI schemas + audit redaction), `form_intelligence.py` (page →
structured schema, shared context) — plus wave-2 `teamwork.py`, `scheduler.py` and
the digital board in `room_engine.py`. The web layer (`studio/web.py`) is a
route-only adapter with Pydantic request/response contracts and correct HTTP status
codes.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/API.md`](docs/API.md) and
[`docs/MIGRATIONS.md`](docs/MIGRATIONS.md).

---

## Testing

```bat
test.bat                                :: everything, staged
python -m pytest -q -m "not browser and not e2e"   :: stage 1 (fast)
python -m pytest -q -m "browser or e2e"            :: stage 2 (Playwright)
python tests/smoke_real_llm.py          :: real-LLM smoke (SKIPPED without LLM_API_KEY)
python tests/smoke_v7_execution.py      :: live V7 tool-loop smoke (server + LLM key required)
```

- **Unit + API tests** run against a temp database (`STUDIO_DB` isolation in
  `tests/conftest.py`) — your real `data/studio.sqlite3` is never touched by pytest.
- **Browser/E2E tests** drive Chromium with a **mocked LLM** (`BenchmarkMockClient`), so CI
  never depends on an external model gateway.
- **V7 runtime tests** (`tests/test_agent_runtime.py`) cover the tool loop, backend
  permission blocks, the verification gate (unverified objectives are never
  `completed`), budgets/cancellation, shared-context distribution, the Form
  Intelligence schema and the API surface — plus three real-Chromium tests against
  an offline `data:` fixture (extraction, end-to-end open→extract→verify,
  foreign-host navigation blocked by the backend policy).
- **One-shot + model factory tests** (`tests/test_form_pipeline.py`,
  `tests/test_model_factory.py`) cover the pipeline stages, the full gate chain
  (501/403/403/404), agent-model binding reaching the provider, and factory
  idempotency; `tests/test_google_fill.py` exercises the ported Google fill
  strategies in real Chromium against an offline Google-like fixture.
  Suite total: **124 tests** (stage 1 = 113, stage 2 = 11).
- The **real-LLM smoke test** is *opt-in*: it prints `SKIPPED` (exit 0) when no key is
  configured, and only ever claims `PASS` after a live round-trip. It is **not** run in CI.

CI (`.github/workflows/ci.yml`) runs lint → unit → browser/E2E, uploads JUnit XML,
coverage-style JSON reports and failure screenshots as artifacts, and guards against `.env`
commits. The real-LLM smoke job runs only on manual dispatch.

---

## Security & privacy

- **API keys are never stored in plaintext**: values are Fernet-encrypted with a local key
  file (`<dbdir>/studio.key`) and are never returned by any API endpoint or written to logs.
- **Structured errors**: `{"error": {"code", "message", "detail", "request_id"}}` with
  correct HTTP status codes (`400/401/403/404/409/413/422/429/500/501/502/503/504`).
- **Bounded retries only** for recoverable operations (network/5xx), with exponential
  backoff and a circuit breaker — never for permission or validation failures.
- **Per-agent isolated browser contexts**; navigation is guarded (scheme/host allowlist,
  no CAPTCHA/auth bypass, no submission on non-allowlisted hosts).
- **No sensitive answers in logs**: benchmark events and logs redact answer values.
- **Backend permission enforcement**: agent tool permissions, runtime step/time budgets and
  approval gates are enforced server-side, not in the UI. Agent Room scopes
  (`READ/WRITE/BROWSER/EXTERNAL/SYSTEM/ADMIN`, L0–L5) are re-checked on every skill
  invocation; agents have no route that can grant themselves a scope.
- **Agent secrets are separate from memory**: Fernet-encrypted in their own table, and
  no API endpoint ever returns a secret value — only key names and timestamps.

---

## Status labels

Every feature in [`docs/IMPLEMENTATION_CHECKLIST.md`](docs/IMPLEMENTATION_CHECKLIST.md) is
marked:

- **Implemented and tested** — covered by automated tests that pass locally and in CI
- **Implemented but unverified** — code exists and imports/works, but not covered by an
  automated test or real environment (e.g. live external form inspection, real-LLM calls)
- **Blocked** — deliberately refuses to run until an external prerequisite exists (e.g.
  external submission without an authorized test form → `501`)
- **Not implemented** — explicitly out of scope for V7 (deferred: MCP server,
  vision/screenshot interpretation, WebSocket/SSE execution streaming, semantic/vector
  memory, file & terminal tools)

---

## Known limitations (honest list)

- **Live Google Forms fill/submit is implemented but unverified.** The Arena path
  (registry → approval → `EXTERNAL` scope → guarded fill → single submit attempt) is
  wired and unit-tested up to the browser boundary, and the fill strategies are
  verified in real Chromium against a Google-DOM-like offline fixture — but no live
  Google Form has been inspected or submitted from this environment yet (a form
  link is pending). Any URL outside the authorized registry still returns
  `501 external_submission_blocked` — by design.
- **Real-LLM calls are unverified in CI.** The gateway (`http://127.0.0.1:31415/v1`)
  is configured with an encrypted key and answers live (V7 executions verified with
  `protocol: native`); CI and the pytest suite use scripted clients, and Arena/one-shot
  persona drafts are covered that way. Run `python tests/smoke_real_llm.py` for an
  opt-in live round-trip.
- **Selenium fallback is implemented but unverified** (no CI driver); Playwright/Chromium is
  the tested primary path.
- **Live Mode A inspection of an external site is unverified** — the pipeline is covered by
  the synthetic sandbox and mocked-LLM E2E tests only.
- **V7 deferrals (Not implemented)**: MCP protocol server, vision-based screenshot
  interpretation (screenshots are captured for the audit trail, not read), WebSocket/SSE
  live streaming for executions (the dashboard polls), semantic/vector memory, and
  file/terminal tools.
- **Generic DOM form extraction requires Playwright.** The Selenium fallback returns an
  honest error for `form.extract` instead of guessing; Google Forms extraction (Mode A
  inspector) works engine-independently.
- **Real-LLM tool calling is verified manually, not in CI** — `python
  tests/smoke_v7_execution.py` (server + provider key required) ran twice against the
  configured gateway: native tool calling, verified `completed` both times, second run
  reusing the shared context. CI runs the same loop with scripted clients.
- V5-era records are preserved (nothing is deleted); stray pre-isolation test agents were
  **archived**, not removed. Migration v2 (Agent Room tables), v3 (wave 2) and v4 (V7
  executions/steps/shared context) are additive and auto-back up the database before
  applying.

---

## License

Private / internal use. See repository policy.
