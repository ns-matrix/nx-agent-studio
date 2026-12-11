# NX Agent Studio V7 — Compatibility Assessment

Prepared before implementation, per §16 of the V7 master prompt. Repo state
inspected at commit `dc44424` + uncommitted wave-2 (teamwork/board/scheduler)
work on `feat/agent-studio-mvp`.

## 1. What the V7 requirement needs vs. what V6 has

| V7 requirement | V6 state | Verdict |
| --- | --- | --- |
| Iterative agent runtime (plan→tool→observe→verify) | Single LLM request per task (`Orchestrator` → `LLMClient.complete`); no loop, no tool selection | **Missing — build** (`studio/agent_runtime.py`) |
| Playwright browser tools exposed to agents | `browser_engine.BrowserSession` exists (open/read/extract/click/type/select/scroll/screenshot/wait/verify) but is only reachable from benchmark/genuine-assist code paths, never from an agent task | **Reuse** — wrap as tools in `studio/tool_registry.py` |
| Navigation gating | `NavigationPolicy` already enforces HTTPS + host allow-list, offline-by-default contexts, no CAPTCHA/auth bypass | **Reuse as-is** — runtime derives allow-list from the user-supplied URL |
| Form Intelligence Engine → structured JSON | `form_inspector.inspect_form()` (Google Forms, Mode A) + `models.FormSchema` exist; no generic page→schema extraction, no shared distribution | **Reuse + extend** (`studio/form_intelligence.py`) |
| Extract once → shared context for N agents | Nothing; every V6 run is independent | **Missing — build** (`shared_context` table + `extract_once`) |
| Objective-based statuses (13 states) | Runs/jobs use `queued/running/completed/failed`; "Completed" meant "LLM responded" | **Missing — build** (execution statuses; Completed only after verification) |
| OpenAI-compatible tool calling + structured fallback | `llm_provider` has chat/JSON helpers but no `tools` payload, no tool_calls parsing, no capability detection | **Extend** (`chat_messages()` + `ProviderToolClient`) |
| Backend-enforced permissions | `permission_engine` (L0–L5 scopes, `require_scope`, admin-only `set_scopes`, no self-elevation) already exists and is enforced on room APIs | **Reuse** — every tool call passes `require_scope` |
| Agent Room (passport/memory/notebook/skills/permissions/audit) | Complete since V6 (migration v2): 7 memory kinds + versions, 10 notebook sections, skill registry with propose/validate/activate/retire, scopes, secrets, audit | **Preserve** — runtime writes through these engines |
| Budgets, retries, cancellation, bounded concurrency | `RuntimeSettings` has timeout/workers/max_actions/max_retries; benchmark runs support cancel | **Extend** — per-execution iterations/tokens/duration + cancel flag |
| Audit of tool calls/observations/durations | `execution_events` (benchmark) and `agent_audit` (room) exist; no per-tool-step audit | **Missing — build** (`execution_steps` table) |
| Skill registry: core + learned, versioning, rollback | `agent_skill_registry` with versions/status lifecycle exists; defaults provisioned per agent | **Preserve** — V7 core skills are declared as tools + registered defaults |
| MCP server, vision/screenshot analysis, WebSocket/SSE, vector memory | Not present (SSE exists only for benchmark streams) | **Not implemented in V7** — documented as deferred |
| Six agents/passports/history preserved | Stored in SQLite (`agents` + room tables); migrations are additive with automatic backup | **Preserve** — migration v4 only adds tables |

## 2. Reuse map (V6 → V7)

- `browser_engine.py` — `BrowserSession` + `BrowserSessionManager` + `NavigationPolicy` become the execution backend for every `browser.*` tool. One isolated context per agent per execution; closed at the end of the run.
- `permission_engine.py` — `require_scope()` is the single permission gate inside tool invocation; `get_scopes()` also filters which tools are offered to the model (defense in depth).
- `form_inspector.py` + `models.FormSchema` — Google Forms path of the Form Intelligence Engine; generic DOM path added for any authorized page.
- `memory_engine.py` / `notebook_engine.py` / `audit_engine.py` — tools write through the same engines, so ownership, version history, limits and audit rules apply unchanged.
- `llm_provider.py` — retries/backoff/classification/key-redaction reused; only a message-list entry point is added.
- `teamwork.py` / `room_engine.board()` / `scheduler.py` — wave-2 collaboration and auto-work remain; V7 executions appear on the board and in the monitor.
- `genuine.py` `submit_external()` — stays the 501 gate; the `form.submit` tool routes through it, so external submission remains disabled by default.

## 3. Gaps that must be built (no V6 equivalent)

1. `studio/migrations.py` v4: `agent_executions`, `execution_steps`, `shared_context`.
2. `studio/tool_registry.py`: declarative tools with JSON schemas, scope gates, OpenAI tool payloads, redacted audit args.
3. `studio/agent_runtime.py`: the loop (budgets, statuses, verification gate, learning step, cancellation), `ProviderToolClient` with native tool calling + structured-action fallback.
4. `studio/form_intelligence.py`: generic page → structured form schema, `extract_once` shared-context distribution.
5. API: `POST/GET /api/executions`, `POST /api/executions/{id}/cancel`, `GET /api/tools`, `POST/GET /api/forms/intel`, `GET /api/shared-context`.
6. UI: execution panel + step inspector on the Tasks page; Board (status columns/team tasks/scheduler) page.
7. Tests: scripted-LLM runtime suite (tool loop, permission block, unverified-never-completed, budgets/cancel, form schema, context reuse).

## 4. Risks / decisions

- **Tool-calling capability is discovered at run time**: the first tool request is sent with `tools`; an HTTP 400 from the gateway flips the client to the structured-action JSON protocol permanently for that run (and it is recorded in the execution row).
- **Completion honesty**: `Completed` is written only when every verification check passes. Missing permission/capability → `blocked`; some checks pass → `partially_completed`; errors → `failed`; user stop → `cancelled`.
- **External submission** stays behind EXTERNAL scope + approval + authorized-form registry (501 otherwise).
- **Data safety**: migration v4 is additive and auto-backs up `data/studio.sqlite3`; tests run on their own DB (conftest).

## 5. Deferred to V8+ (explicitly Not implemented in V7)

MCP protocol server, vision-based screenshot analysis (screenshots are captured
and listed, not interpreted), WebSocket/SSE live streaming for executions
(polling), semantic/vector memory, file & terminal tools.
