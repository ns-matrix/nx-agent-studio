# NX Agent Studio V7 — API Reference

Base URL: `http://127.0.0.1:8769` (bind via `HOST`/`PORT` env vars).

All responses are JSON unless noted. Errors are structured with a machine-readable kind
and an HTTP status derived from it:

```json
{"detail": "human readable message", "kind": "machine_kind"}
```

- Typed domain errors (`GenuineError`, `LLMError`, `RoomError`) → `{"detail", "kind"}` as above.
- FastAPI validation/HTTP errors → `{"detail": ...}` (Pydantic `422` lists per-field errors).
- `kind` values map to status codes, e.g. `external_submission_blocked` → `501`,
  `self_elevation`/`forbidden` → `403`, `not_found` → `404`, `conflict` → `409`,
  `skill_timeout` → `504`, `session_required` → `409`,
  `skill_execution_unavailable` → `501`.

Status codes used: `400` bad input, `401` provider rejected credentials, `403` permission
denied, `404` not found, `409` conflict (e.g. duplicate queued run, active run when changing
workers), `410` retired endpoint, `413` payload too large, `422` Pydantic validation failure,
`429` rate-limited/circuit-open, `500` unexpected, `501` deliberately not available yet,
`502` upstream bad response, `503` provider unavailable, `504` upstream timeout / skill timeout.

## System

| Method | Path | Notes |
|--------|------|-------|
| GET | `/` | dashboard (single-page app) |
| GET | `/api/status` | agents/runs/benchmarks counts, model, runtime, LLM status |

## Agents (typed passports)

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/agents` | active agents; `?archived=1` lists archived |
| POST | `/api/agents` | create (201) |
| GET | `/api/agents/{id}` | agent + history + skills + permissions |
| PUT | `/api/agents/{id}` | **partial update** — only fields present in the body change (`exclude_unset`) |
| POST | `/api/agents/{id}/archive` | soft archive (409 if the agent has an active benchmark run) |
| POST | `/api/agents/{id}/restore` | restore from archive |
| POST | `/api/personas/register` | idempotent registration of the 5 fictional QA personas (201) |
| POST | `/api/agents/seed-demo` | **410** — bulk demo seeding retired |
| POST | `/api/agents/from-models` | agent factory: detect models from the configured provider (`GET /v1/models`) and create one agent per model, each bound via `llm_model` (201). Body: `{models?: [id], name_prefix?, role?}` — omit `models` for all detected; an explicit empty list → **400**; models bound to *active* agents are skipped (idempotent — archiving an agent releases its model for recreation); discovery failure → **502**. Rename via `PUT /api/agents/{id}`. Keys are never returned |

## Skills & permissions

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/agents/{id}/permissions` | granted skills + available skill registry |
| PUT | `/api/agents/{id}/permissions` | update allowlist (server-enforced, 400 on unknown skill) |
| POST | `/api/agents/{id}/browser-qa` | exercise local QA skills (local fixture only) |
| POST | `/api/agents/{id}/form-qa?engine=auto\|playwright\|selenium` | local form QA; **never submits externally** |
| POST | `/api/agents/{id}/form-map` | Mode C: map supplied genuine answers onto an inspected form (draft only) |

## Task runs

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/runs` | list task runs |
| GET | `/api/runs/{id}` | run detail with per-agent jobs |
| POST | `/api/runs` | **202** `{id}` — queued on the orchestrator (400 on bad input) |

## LLM provider settings (secrets never exposed)

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/settings/provider` | endpoint/model/has_key/timeout/retries — **no key material** |
| PUT | `/api/settings/provider` | save; key is Fernet-encrypted at rest (409 while tasks are active) |
| POST | `/api/settings/provider/test` | live round-trip with the submitted settings (400 on failure) |
| GET | `/api/settings/provider/models` | list models from the endpoint |
| GET | `/api/llm/check` | current connection status + latency |

Endpoint rules: `http` only allowed for `localhost`/`127.0.0.1`/`::1`; remote providers must
use HTTPS; no credentials in the URL.

## Runtime settings

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/settings/runtime` | engine, headless, workers, timeouts, action/retry caps, logging |
| PUT | `/api/settings/runtime` | partial update; **409** if workers changed while any run is active |

## Mode A — read-only inspection

| Method | Path | Notes |
|--------|------|-------|
| POST | `/api/forms/inspect` | `{url}` → typed field schema; guarded GET-only navigation, **never submits** |

## Mode B — isolated benchmark (async)

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/benchmarks/definitions` | configurable section definitions |
| POST | `/api/benchmarks/definitions` | create a definition (201; 400 on invalid schema) |
| POST | `/api/benchmarks` | **202** `{run_id, status, mode}` — `409` if an identical run is queued/running, `404` unknown definition |
| GET | `/api/benchmarks` | definitions + runs |
| GET | `/api/benchmarks/{id}` | run detail + per-agent results |
| GET | `/api/benchmarks/{id}/events?after=N` | polling: incremental structured events (`{events, last_id}`) |
| GET | `/api/benchmarks/{id}/stream` | **SSE** (`text/event-stream`): `open` → `event`* → `end`/`timeout` (10 min cap) |
| GET | `/api/benchmarks/{id}/comparison` | typed multi-agent comparison |
| GET | `/api/benchmarks/{id}/report?format=json\|csv\|html` | report as a download (`Content-Disposition`); also written under `data/reports/` |
| POST | `/api/benchmarks/{id}/cancel` | cooperative cancellation |

Benchmark completion is **verified** (actual step outcomes) and clearly separated from
estimated metrics; reports label each field and carry `mode: isolated`.

## Mode C — genuine respondent workflow

| Method | Path | Notes |
|--------|------|-------|
| POST | `/api/approvals` | create approval request from `{agent_id, payload:{schema, answers}}` (201; draft must pass validation) |
| GET | `/api/approvals/{id}` | approval status (payload stripped from response) |
| POST | `/api/approvals/{id}/decision` | `{approve: bool}` → approve/reject gate |
| POST | `/api/approvals/{id}/autofill?engine=auto\|playwright\|selenium` | verified autofill in an isolated browser context |
| POST | `/api/approvals/{id}/submit-external?url=` | registry-gated: **501** `external_submission_blocked` for any URL not in the authorized-form registry; authorized URLs proceed through the Arena path (approval + EXTERNAL scope re-checked before any navigation) |

## Agent Room — identity, memory, notebook, skills, permissions, learning

Every agent gets a persistent room (identity + memory namespace + notebook + skill
registry + scope profile) created idempotently on agent creation or on first dashboard
access. Rooms persist across restarts and model changes (schema v2 tables).

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/room` | central dashboard: all rooms at a glance + totals + pending knowledge + recent audit |
| GET | `/api/room/agents/{id}` | full room overview (identity, memory/notebook/skill summaries, scopes, level, collaboration, activity, history) |
| PUT | `/api/room/agents/{id}/identity` | update personality/objective/status (`idle\|working\|learning\|blocked`); bumps configuration version |
| GET | `/api/room/agents/{id}/memories` | 7 memory kinds (`short_term\|long_term\|episodic\|semantic\|procedural\|reflective\|shared`); `?kind=&q=&include_flagged=&limit=` |
| POST | `/api/room/agents/{id}/memories` | add memory (201; source, confidence 0–1, versioned) |
| PUT | `/api/room/memories/{memory_id}` | update content/source/confidence; bumps version + version-history row |
| POST | `/api/room/memories/{memory_id}/flag` | mark outdated/conflicting (excluded from default search) |
| POST | `/api/room/memories/{memory_id}/unflag` | resolve a flag |
| GET | `/api/room/memories/{memory_id}/history` | full version history |
| GET | `/api/room/shared-memories` | approved shared knowledge memories (read-only view) |
| GET | `/api/room/notebook/sections` | the 10 fixed notebook sections |
| GET | `/api/room/agents/{id}/notebook` | entries; `?section=&q=` |
| POST | `/api/room/agents/{id}/notebook` | add entry (201; `visibility: private\|shared`) |
| PUT | `/api/room/notebook/{entry_id}` | update entry |
| DELETE | `/api/room/notebook/{entry_id}` | delete entry (204) |
| GET | `/api/room/agents/{id}/skills` | skill registry: 16 defaults + learned; `?status=` filter; counts |
| POST | `/api/room/agents/{id}/skills/propose` | agent proposes a learned skill (201; `proposed` status) |
| POST | `/api/room/agents/{id}/skills/{skill_id}/validate` | validation report: schema/scopes/steps; learned skills may never require `ADMIN` |
| POST | `/api/room/agents/{id}/skills/{skill_id}/activate` | `validated → active` only (409 otherwise) |
| POST | `/api/room/agents/{id}/skills/{skill_id}/retire` | reversible; row kept as history |
| POST | `/api/room/agents/{id}/skills/{skill_id}/reject` | reject a proposal |
| POST | `/api/room/agents/{id}/skills/{skill_key}/invoke` | invoke a skill: active-status gate → live scope re-check → timeout-bounded execution (`504 skill_timeout`, `409 session_required`, `501 skill_execution_unavailable`) |
| GET | `/api/room/agents/{id}/scopes` | scope profile + L0–L5 hierarchy + defaults |
| PUT | `/api/room/agents/{id}/scopes` | **administrator only** — requires `admin_confirm: true` in the body (403 otherwise; agents have no self-elevation path) |
| POST | `/api/room/agents/{id}/learn` | run the 10-step learning lifecycle (201; optional skill proposal, `auto_activate`) |
| GET | `/api/room/knowledge` | shared knowledge repository; `?status=pending\|approved\|rejected\|&kind=` (default: approved only) |
| POST | `/api/room/agents/{id}/knowledge` | propose an entry (201; `pending` until approved) |
| POST | `/api/room/knowledge/{entry_id}/decision` | approve/reject — **the author can never decide their own entry** (403) |
| GET | `/api/room/agents/{id}/messages` | agent-to-agent messages; `?direction=inbox\|outbox\|both&status=` |
| POST | `/api/room/agents/{id}/messages` | send message/delegation (201; self-messaging → 400) |
| POST | `/api/room/messages/{message_id}/status` | `pending → accepted\|declined\|completed` |
| GET | `/api/room/agents/{id}/secrets` | secret **metadata only** (key names + timestamps; values are Fernet-encrypted and never returned) |
| POST | `/api/room/agents/{id}/secrets` | store/replace an encrypted secret (201; value never echoed) |
| DELETE | `/api/room/agents/{id}/secrets/{secret_key}` | delete (204) |
| GET | `/api/room/agents/{id}/activity` | append-only audit log (actor, action, target, status, detail) |

Scope vocabulary: `READ` (L0), `WRITE` (L1), `BROWSER` (L2), `EXTERNAL` (L3),
`SYSTEM` (L4), `ADMIN` (L5). New agents default to `READ/WRITE/BROWSER` only;
`EXTERNAL`, `SYSTEM` and `ADMIN` require an administrator grant. Agents can never
modify their own scopes (`403 self_elevation`), and learned skills can never grant
themselves scopes — invocation always re-checks the live profile.

## Arena — authorized external form fill (role-based)

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/arena/forms` | authorized-form registry (submission is only ever attempted for these URLs) |
| POST | `/api/arena/forms` | authorize a Google Forms URL (201; **requires `admin_confirm: true`**, non-Google hosts → 400) |
| DELETE | `/api/arena/forms?url=` | revoke authorization |
| POST | `/api/arena/agents/{id}/answers` | role + memory based draft from `{schema}` — labeled `mode: arena`, `source: llm_role_synthetic` (never presented as genuine respondent data) |
| POST | `/api/arena/one-shot` | **one-shot pipeline, stage 1/3** — `{url, agent_id}` → 201: read-only Mode A inspection + persona draft (`llm_role_synthetic`, generated with the agent's bound `llm_model`) + **pending** approval + honest readiness (`blockers`, `can_submit`). Nothing is filled or submitted here. Non-Google URL / unknown agent / no fillable fields → **400/404** |
| POST | `/api/arena/one-shot/{approval_id}/submit` | **stage 3/3** (after `POST /api/approvals/{id}/decision {approve:true}`) — registry-gated live fill + submit: unauthorized URL → **501** `external_submission_blocked`, pending approval → **403**, missing `EXTERNAL` scope → **403**, unknown approval → **404**. Single submit attempt; outcome reported honestly (verified receipt vs. unverified, never auto-retried) |

The Arena submit path is reached via `POST /api/approvals/{id}/submit-external?url=`
after: URL in registry → approval `approved` → agent holds `EXTERNAL` scope. Fill uses
the inspected form's locator metadata in an online, isolated, host-restricted browser
context; a single submit attempt is made and the outcome is reported honestly
(`verified` receipt vs. `unverified` — uncertain results are never auto-retried).

## Digital board, team tasks & auto-work scheduler (wave 2)

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/room/board` | digital board: status columns (one card per agent with latest audited action + current assignment), recent audit, team tasks with progress, finished tasks, monitor totals |
| POST | `/api/room/team-tasks` | create a team task (201) `{title, objective, agent_ids, auto_work}` — with `auto_work` the assigned agents start collaborating immediately in the background (local deterministic contributions, labeled `local_deterministic`) |
| GET | `/api/room/team-tasks` | list tasks; `?status=&limit=` — each row includes assignments, contributions and progress |
| GET | `/api/room/team-tasks/{task_id}` | task detail: assignments (insertion order), contributions, progress |
| POST | `/api/room/team-tasks/{task_id}/work` | (re)start background collaboration for open assignments (409 when completed/cancelled) |
| POST | `/api/room/team-tasks/{task_id}/cancel` | cancel: pending assignments → `declined`; a completed task cannot be cancelled (409) |
| POST | `/api/room/team-tasks/{task_id}/assignments/{agent_id}/complete` | an agent submits its own contribution `{contribution, source}` (400 on empty contribution) |
| GET | `/api/room/scheduler` | auto-worker status: `enabled, running, interval_s, tick_count, worked_total, last_tick_at, mode:"local_deterministic"` |
| POST | `/api/room/scheduler/toggle` | `{enabled}` human toggle — agents activate on program start, learn on a fair rotation and never interfere with human-driven work |

## V7 — iterative tool-loop executions

The V7 runtime plans → calls a tool → observes → verifies → learns. `completed`
is written **only** when every verification check passes against observed
evidence; denied permissions or missing capabilities end as `blocked`.

Statuses: `queued, planning, running, observing, tool_execution, learning,
verifying, awaiting_approval, blocked, partially_completed, failed, completed,
cancelled`.

| Method | Path | Notes |
|--------|------|-------|
| POST | `/api/executions` | **202** start one execution per agent `{objective, agent_ids, title?, url?, share_context?, max_iterations?, max_tokens?, timeout_s?, verification?}` — the source URL is extracted once and distributed to every selected agent; **409** if an agent already has an active execution |
| GET | `/api/executions` | list; `?agent_id=&status=&limit=` |
| GET | `/api/executions/{id}` | Execution Inspector: objective, status, budgets, iterations, tokens, duration, protocol (`native` tool calling or `structured` fallback), verification checks, evidence and every step (phase, tool, **redacted** args, observation, duration, error) |
| POST | `/api/executions/{id}/cancel` | cooperative cancellation (409 when already terminal) |
| GET | `/api/tools` | tool registry: every executable tool with its JSON schema, required scope and — with `?agent_id=` — whether that agent's backend profile grants it |
| POST | `/api/forms/intel` | Form Intelligence Engine: read-only extraction into structured JSON (`{url, share?, agent_id?}`); `share:true` → extract once and store a shared context; `submission_enabled` is always `false` |
| GET | `/api/forms/intel/{context_id}` | one shared context (payload, `extraction_count`, source URL) |
| GET | `/api/shared-context` | list shared contexts (`?limit=`) |

Tool scopes are enforced backend-side on every call (`permission_engine`);
agents have no self-elevation path. `form.submit` stays `501
external_submission_blocked` unless the URL is in the authorized-form registry.

## Analytics

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/overview` | dashboard overview payload |
| GET | `/api/analytics` | aggregates + job status counts + recent errors + overview |

## Examples

```bash
# Register the five fictional QA personas (idempotent)
curl -X POST localhost:8769/api/personas/register

# Start an isolated benchmark → 202
curl -X POST localhost:8769/api/benchmarks \
  -H "Content-Type: application/json" \
  -d "{\"agent_ids\":[\"nx-primary\"],\"benchmark_id\":null}"

# Poll live events (SSE alternative)
curl "localhost:8769/api/benchmarks/<run_id>/events?after=0"

# Report as CSV
curl "localhost:8769/api/benchmarks/<run_id>/report?format=csv" -o report.csv

# External submission to a URL outside the authorized registry is always blocked
curl -X POST "localhost:8769/api/approvals/<id>/submit-external?url=https://forms.gle/x"
# → 501 {"detail": "...", "kind": "external_submission_blocked"}

# Agent Room: dashboard, memory, learning cycle
curl localhost:8769/api/room
curl -X POST localhost:8769/api/room/agents/<agent_id>/memories \
  -H "Content-Type: application/json" \
  -d "{\"kind\":\"episodic\",\"content\":\"Role selectors beat DOM ids\",\"source\":\"task:1\"}"
curl -X POST localhost:8769/api/room/agents/<agent_id>/learn \
  -H "Content-Type: application/json" \
  -d "{\"objective\":\"Fill authorized QA forms reliably\"}"

# Arena: authorize a test form (admin), then generate a role-based draft
curl -X POST localhost:8769/api/arena/forms \
  -H "Content-Type: application/json" \
  -d "{\"url\":\"https://forms.gle/<your-test-form>\",\"admin_confirm\":true}"
curl -X POST localhost:8769/api/arena/agents/<agent_id>/answers \
  -H "Content-Type: application/json" \
  -d "{\"schema\":{...inspection result...}}"

# One-shot Google Form automation: inspect + draft, decide, submit
curl -X POST localhost:8769/api/arena/one-shot \
  -H "Content-Type: application/json" \
  -d "{\"url\":\"https://forms.gle/<your-form>\",\"agent_id\":\"<agent_id>\"}"
# → 201 {approval_id, draft, readiness:{blockers, can_submit}}  (nothing submitted)
curl -X POST localhost:8769/api/approvals/<approval_id>/decision \
  -H "Content-Type: application/json" -d "{\"approve\":true}"
curl -X POST localhost:8769/api/arena/one-shot/<approval_id>/submit
# → registry/approval/scope gates enforced: 501 / 403 / 403 as applicable

# Agent factory: create one agent per provider model (idempotent)
curl -X POST localhost:8769/api/agents/from-models \
  -H "Content-Type: application/json" -d "{}"
# → 201 {detected:[…], created:[…], skipped:[…]}   (keys never returned)

# V7: run the iterative tool loop for one agent, then inspect every step
curl -X POST localhost:8769/api/executions \
  -H "Content-Type: application/json" \
  -d "{\"objective\":\"Open the source and extract every question\",\"agent_ids\":[\"<agent_id>\"],\"url\":\"https://…\",\"share_context\":true}"
curl localhost:8769/api/executions/<exec_id>
curl -X POST localhost:8769/api/executions/<exec_id>/cancel

# Tool registry with per-agent grants (granted: true/false per scope)
curl "localhost:8769/api/tools?agent_id=<agent_id>"

# Form Intelligence: extract once, distribute to the team
curl -X POST localhost:8769/api/forms/intel \
  -H "Content-Type: application/json" \
  -d "{\"url\":\"https://…\",\"share\":true}"

# Digital board + team task + scheduler toggle
curl localhost:8769/api/room/board
curl -X POST localhost:8769/api/room/team-tasks \
  -H "Content-Type: application/json" \
  -d "{\"title\":\"Team review\",\"objective\":\"…\",\"agent_ids\":[\"a\",\"b\"],\"auto_work\":true}"
curl -X POST localhost:8769/api/room/scheduler/toggle \
  -H "Content-Type: application/json" -d "{\"enabled\":true}"
```
