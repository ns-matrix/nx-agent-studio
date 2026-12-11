# NX Agent Studio V7 — Implementation Checklist

Audit baseline (Phase 1, completed):
- Repo tree, README, requirements, all Python modules, routes, JS handlers, SQLite schema, tests, CI inspected.
- Regression baseline: `python -m pytest -q` → **13 passed** (Python 3.12.10, Chromium 159 available).
- Key defects found:
  1. `POST /api/agents/{id}/form-qa` and the Forms page "execution" control run a hardcoded local fixture (`form_qa.py`) while the workflow inspects an external URL — execution modes are conflated.
  2. Benchmark (`agent_evaluation.py`) uses a fixed 2-section questionnaire and deterministic actions; no configurable schema, no persistence, no cancellation, no real comparison metrics.
  3. All business logic lives in `web.py`; no typed interfaces between components.
  4. No versioned migrations, no backup, no passports (LLM/model/instructions/status columns missing).
  5. LLM client: no retries, no error classification, no model discovery, no usage/latency tracking, no structured JSON.
  6. No planning loop, no typed action schema, no execution limits/cancellation.
  7. No execution event store, no live monitoring, no report export (JSON/CSV/HTML).
  8. No genuine-answer workflow separation (mapping exists but no validation/approval/autofill lifecycle).
  9. CI only runs a flat pytest; no browser/E2E stages, no artifacts.
  10. Only `start.bat` exists; setup/test/update scripts missing.

## Status legend

- **Implemented and tested** — works and covered by the automated suite (locally green).
- **Implemented but unverified** — code exists and is wired, but the real-world path could not be exercised here (reason given).
- **Blocked** — intentionally disabled by design (reason given).
- **Not implemented** — out of scope for V7 (deferred to V8+).

## Final status

| # | Item | Status | Evidence / note |
|---|------|--------|-----------------|
| Phase 2 | Versioned migrations + pre-migration backup, passport columns, benchmark/event/approval/report tables | **Implemented and tested** | `tests/test_unit_migrations.py` (fresh, legacy-with-backup, idempotent) |
| Phase 2 | Idempotent registration of 5 fictional QA personas; archive/restore (never delete) | **Implemented and tested** | `test_unit_migrations`, `test_api_security::test_personas_registration_is_idempotent`, `::test_agent_crud_partial_update_and_archive` |
| Phase 3 | LLM provider manager: encrypted key at rest, discovery, test, bounded retries, error classes, latency/tokens, structured JSON | **Implemented and tested** | `tests/test_unit_security.py` (encryption, no leakage, classification, `test_with` does not persist) |
| Phase 3 | Live round-trip against the real local gateway (FreeLLMAPI :31415) | **Implemented but unverified** | Gateway answers `401 Invalid API key`; needs a key entered in Settings → AI provider. `tests/smoke_real_llm.py` reports PASS/FAIL/SKIPPED honestly and has **not** been run against a live key. |
| Phase 4 | Typed action schema, observe-plan-act-verify loop with max steps/timeout/cancellation, backend permission enforcement | **Implemented and tested** | E2E journey + `test_api_benchmarks::test_start_requires_active_agent_and_permissions` (403) |
| Phase 5 | Browser session manager: Playwright primary, isolated context per agent, guarded navigation, waits, screenshots, cleanup | **Implemented and tested** | All browser/E2E tests (real Chromium 159) |
| Phase 5 | Selenium fallback engine | **Implemented but unverified** | Code path present; Selenium is not installed in this environment, so the fallback was not exercised. |
| Phase 6 | Reusable form schema (16 field types, sections, conditional) + validation engine + deterministic receipt + fixture builder | **Implemented and tested** | `tests/test_unit_form_schema.py` |
| Phase 6 | Configurable benchmark engine: create/list definitions, LLM answer generation, validation + one bounded recovery, multi-section execution, receipt verification, persistence, structured events | **Implemented and tested** | `tests/test_api_benchmarks.py`, E2E journey |
| Phase 7 | Multi-agent run (1–5), async start (202 + run_id), duplicate-start 409, cancellation, comparison metrics | **Implemented and tested** | `test_api_benchmarks::test_async_start_duplicate_conflict_cancel_and_events`, `test_agent_evaluation::test_comparison_api` |
| Phase 8 | Dashboard: Overview / Agent Studio / **Agent Room** / Form Workspaces (Mode A·B·C + Arena panels) / Tasks / Analytics / Settings, loading states, error handling | **Implemented and tested** | `test_v2::test_browser_dashboard` (no page errors under mocked API), live-server smoke against `127.0.0.1:8769`, Agent Room UI check (6 rooms, 7 tabs, arena authorize, zero JS errors) |
| Phase 9 | Analytics engine, reports (JSON/CSV/HTML) distinguishing measured vs estimated, overview metrics incl. LLM status | **Implemented and tested** | E2E asserts `measurement_note`, attachments for all three formats; `test_api_security::test_status_and_overview_shapes` |
| Phase 9 | SSE stream endpoint for live run events (plus polling in the UI) | **Implemented and tested** | E2E asserts `open`/`end` frames on a finished run |
| Phase 10 | Genuine respondent assistance: traceable mapping, draft validation, approval lifecycle, authorized isolated autofill with receipt | **Implemented and tested** | `tests/test_unit_genuine.py`, E2E Mode C (autofill verified before decision → 403, after → verified receipt) |
| Phase 10 | External submission gate: unauthorized URLs always refused | **Implemented and tested** | `test_unit_genuine.py::test_external_submission_is_blocked`, E2E asserts `501 external_submission_blocked` even after an approval decision (registry check runs first) |
| Agent Room | Migration v2: 11 additive Agent Room tables + auto-backup, `SCHEMA_VERSION=2` | **Implemented and tested** | `tests/test_unit_migrations.py`, `tests/test_agent_room.py` (fresh + idempotent provisioning) |
| Agent Room | Per-agent persistent identity (personality, objective, namespace, status, version) across restarts/model changes | **Implemented and tested** | `test_agent_room::test_identity_persists_and_versions`, `::test_provisioning_is_idempotent` |
| Agent Room | 7 memory kinds with timestamps/source/confidence/version history/flagging + ownership isolation | **Implemented and tested** | `test_agent_room::test_memory_crud_versioning_and_flagging`, `::test_memory_validation_and_ownership`, `::test_shared_memory_visibility` |
| Agent Room | Personal notebook with 10 fixed sections | **Implemented and tested** | `test_agent_room::test_notebook_has_ten_sections` |
| Agent Room | 16 default skills as callable tools with schemas/permissions/timeouts; invocation gates (active → live scope re-check → timeout) | **Implemented and tested** | `test_agent_room::test_sixteen_default_skills_have_schemas`, `::test_skill_invocation_respects_live_scopes`, `::test_skill_timeout_is_enforced` |
| Agent Room | Granular scopes (READ/WRITE/BROWSER/EXTERNAL/SYSTEM/ADMIN) + L0–L5 hierarchy; agents can never self-elevate | **Implemented and tested** | `test_agent_room::test_default_profile_and_levels`, `::test_agents_cannot_self_elevate`, `::test_level_gate_blocks_lower_authority`; API smoke: scope PUT without `admin_confirm` → 403 |
| Agent Room | Learned-skill lifecycle (proposed → validated → active, versioned, reversible, cannot bypass permissions / no ADMIN) | **Implemented and tested** | `test_agent_room::test_learned_skill_lifecycle`, `::test_validation_rejects_unknown_and_admin_scopes` |
| Agent Room | 10-step learning lifecycle (permission validation before execution, honest mismatch recording, skill proposal+validation+persist) | **Implemented and tested** | `test_agent_room::test_learning_cycle_runs_all_ten_steps`, `::test_learning_cycle_fails_before_execution_without_scope`, `::test_learning_cycle_records_mismatch_honestly` |
| Agent Room | Shared knowledge repository with approval workflow (author can never self-approve) + agent messages/delegation | **Implemented and tested** | `test_agent_room::test_shared_knowledge_requires_approval`, `::test_agent_messages_and_delegation` |
| Agent Room | Secrets stored separately, Fernet-encrypted, never returned by any API | **Implemented and tested** | `test_agent_room::test_secrets_are_separate_and_never_returned` (ciphertext + listing assertions) |
| Agent Room | Append-only audit log of sensitive actions | **Implemented and tested** | `test_agent_room::test_audit_records_sensitive_actions`, API smoke (activity endpoint) |
| Agent Room | Central dashboard API + UI page (identity/memory/notebook/skills/perms/learning/activity tabs) | **Implemented and tested** | `test_agent_room::test_dashboard_shape`; live UI check (`tests/ui_check_room.py`): 6 rooms, all 7 tabs, zero JS errors |
| Arena | Authorized-form registry (admin-only authorize/revoke, Google-hosts-only, audited) | **Implemented and tested** | `test_agent_room::test_arena_registry_requires_admin`; API smoke (403 without `admin_confirm`, 400 non-Google URL) |
| Arena | Role + memory based answer generation, honestly labeled `llm_role_synthetic` | **Implemented and tested** (labeling/validation) | `test_agent_room::test_arena_role_answers_are_synthetic_and_labeled` (mocked LLM client) |
| Arena | Role-based draft generation via live LLM | **Implemented but unverified** | Requires an API key (Settings → AI provider); deterministic fallback used in tests |
| Arena | Live fill + submit of an authorized Google Form (online isolated context, host-restricted, single attempt, honest verified/unverified receipt) | **Implemented but unverified** | Code path wired end-to-end (registry → approval → EXTERNAL scope → guarded fill → submit) but no live authorized form was submitted from this environment; navigation/fill happens inside Playwright and cannot be asserted without a real target |
| Phase 11 | Unit / integration / browser / E2E tests with mocked LLM (staged) | **Implemented and tested** | 124 tests: stage 1 = 113 (no browser), stage 2 = 11 (Chromium + E2E). `test.bat` green locally. |
| Phase 11 | Separate real-LLM smoke test | **Implemented but unverified** | `tests/smoke_real_llm.py` (prints SKIPPED without a key; never claims PASS without a live round-trip). Not run against a live key yet. |
| Phase 11 | API keys never in plaintext, logs or responses | **Implemented and tested** | `test_api_security::test_provider_settings_never_expose_the_key`, `test_unit_security` |
| Phase 12 | CI stages (static → unit/integration → browser/E2E → opt-in real-LLM) + artifacts | **Implemented but unverified** | `.github/workflows/ci.yml` written; GitHub Actions cannot be executed from this machine. Local equivalent: `test.bat`. |
| Phase 12 | Windows scripts `setup.bat` / `start.bat` / `stop.bat` / `test.bat` / `update.bat` + `.env.example` | **Implemented and tested** | All five written; `test.bat` executed locally (green); `start.bat`/`stop.bat` exercised end-to-end (start → port check → double-start guard → stop → already-stopped path). `.env` loading added to `app.py`. |
| Phase 12 | Docs: README, architecture, API, migrations | **Implemented and tested** | `README.md`, `docs/ARCHITECTURE.md`, `docs/API.md`, `docs/MIGRATIONS.md` |
| — | Mode A inspection against a live external Google Form | **Implemented but unverified** | Inspector is guarded (read-only, Google hosts only) and unit-tested for URL policy; no live external form was inspected from this environment. |
| Wave 2 | Migration v3: team tasks + assignments tables, scheduler settings, auto-backup | **Implemented and tested** | `tests/test_teamwork.py` (16 tests) |
| Wave 2 | Team tasks: all selected agents work together on one task (assignments, honest contributions, progress, shared report, cancellation, conflicts) | **Implemented and tested** | `test_teamwork.py::test_team_task_auto_work_via_api` (background collaboration via API), `::test_team_task_manual_completion_and_conflicts` |
| Wave 2 | Digital board: status columns, latest audited action, current assignment, recent activity, finished tasks | **Implemented and tested** | `test_teamwork.py::test_board_shows_status_columns_and_history` + API assertions |
| Wave 2 | Auto-work scheduler: agents activate on program start, fair rotation learning, stale-state recovery, never interferes with human work, human toggle | **Implemented and tested** | `test_teamwork.py` scheduler tests (tick, rotation, recovery, toggle) |
| Wave 2 | LLM provider settings persist across restart (same DB, new manager instance) | **Implemented and tested** | `test_teamwork.py::test_provider_settings_survive_restart` (re-check) |
| Wave 2 | Board / team-task / scheduler UI (Board page) | **Implemented and tested** | `static/index.html` (JS validated with `node --check`); `tests/ui_check_v7.py` (Playwright): 4 status columns, 6 agent cards, scheduler info, team-task form — zero JS errors |
| V7 | Migration v4: `agent_executions` + `execution_steps` + `shared_context` (additive, auto-backup, `SCHEMA_VERSION=4`) | **Implemented and tested** | `tests/test_agent_runtime.py` (fresh DB fixtures), suite green after migration |
| V7 | Iterative tool loop (plan → tool → observe → verify → learn) with max iterations / tokens / duration budgets and cancellation | **Implemented and tested** | `test_agent_runtime.py::test_iteration_budget_stops_the_loop`, `::test_cancellation_is_honored`, `::test_tool_loop_completes_and_audits_steps` |
| V7 | Objective-based statuses (13 states); `Completed` only after verification passes against observed evidence | **Implemented and tested** | `::test_unverified_objective_is_never_marked_completed` (LLM claim alone never completes), `::test_verification_checks_require_observed_evidence` (unknown checks never pass) |
| V7 | Backend-enforced tool permissions (18 tools, scope gates, no self-elevation) | **Implemented and tested** | `::test_unauthorized_tool_call_is_blocked_by_backend`, `::test_tool_registry_scope_gates_and_redaction` |
| V7 | OpenAI-compatible tool calling at `http://127.0.0.1:31415/v1` with capability detection (HTTP 400) + validated structured-action fallback | **Implemented and tested** | Protocol logic unit-tested with scripted providers (`::test_provider_client_detects_capability_and_falls_back`, `::test_provider_client_uses_native_tool_calls`); **live verified**: `python tests/smoke_v7_execution.py` ran twice against the real gateway with `protocol: native`, both `completed` + verified |
| V7 | Playwright browser tools (open, DOM/a11y extract, screenshot, click, type, scroll, select, wait, verify) exposed to the agent loop | **Implemented and tested** | `test_agent_runtime.py` browser tests (real Chromium, offline `data:` fixture) |
| V7 | Navigation policy: allow-list derived from the **user-supplied** task URL; foreign hosts blocked backend-side | **Implemented and tested** | `::test_browser_navigation_policy_blocks_foreign_hosts` |
| V7 | Form Intelligence Engine → structured JSON schema (`submission_enabled:false`), Google Forms inspector path + generic DOM path | **Implemented and tested** | `::test_form_intelligence_extracts_local_fixture` (real Chromium), `::test_form_schema_normalization` |
| V7 | Extract once → shared context distributed to every selected agent (~83% fewer extractions) | **Implemented and tested** | `::test_shared_context_extracted_once_and_distributed`, `::test_runtime_distributes_shared_context` |
| V7 | Per-step audit (tool, redacted args, observation, duration, error) + Execution Inspector API/UI | **Implemented and tested** | `::test_executions_api_and_tool_registry` (API); `tests/ui_check_v7.py` (Playwright): execution list, step table, verification/result rendered — zero JS errors |
| V7 | `form.submit` stays `501 external_submission_blocked` without registry + approval + EXTERNAL scope | **Implemented and tested** | `::test_external_submit_stays_disabled` |
| V7 | Compatibility assessment prepared before implementation | **Implemented and tested** | `docs/V7_COMPATIBILITY_ASSESSMENT.md` (§16 pre-implementation review) |
| One-shot | Google Form automation pipeline: URL gate → read-only Mode A inspect → `FormSchema` validation → persona draft (`llm_role_synthetic`) → pending approval → honest readiness blockers (`form_pipeline.py`) | **Implemented and tested** | `tests/test_form_pipeline.py` (stages, non-Google/unknown-agent 400/404, model binding, locator + dict-section normalization) |
| One-shot | Gate chain preserved end to end: unauthorized URL → 501, pending approval → 403, no `EXTERNAL` scope → 403, unknown approval → 404 | **Implemented and tested** | `test_form_pipeline.py::test_submit_gate_chain_preserved`, `::test_one_shot_api_flow` (API: 201 → decision → 501 honest `kind`) |
| One-shot | Fill strategies ported from the working Selenium samples: `normalize()` exact-then-substring option matching (`18-25` → `18–25`), listitem containers by inspector index with question-text fallback, Google listbox open-then-pick (visible page-level options), per-`<tr>`/row-major grid addressing (`pick_column`), `span[text()="Submit"]` fallback chain, "Submit another response" receipt check, multi-section Next navigation | **Implemented and tested** (offline fixture) | `tests/test_google_fill.py` (real Chromium against a Google-DOM-like local fixture; 2 tests) |
| One-shot | Live fill + submit of a real Google Form | **Implemented but unverified** | The user will supply a form link for end-to-end verification; until then no live submission has been attempted (nothing is ever claimed as submitted) |
| Model factory | `POST /api/agents/from-models`: auto-detect models from the configured provider, create one agent per model (bound `llm_model`), idempotent skip of models bound to **active** agents (archiving releases the model), subset/prefix, 400 on explicit empty list, 502 on discovery failure; rename via existing `PUT` | **Implemented and tested** | `tests/test_model_factory.py::test_from_models_factory_is_idempotent`, `::test_archived_binding_releases_the_model`, `::test_from_models_reports_discovery_failure` |
| Model factory | `llm_model` genuinely wired into execution: `ProviderToolClient(model=…)`, `_loop` binds the passport model, `chat`/`complete`/`chat_messages` accept a per-call override (omitted when unset → fake-provider compatible) | **Implemented and tested** | `test_model_factory.py::test_provider_client_passes_model_override`, `::test_execution_sends_the_agent_bound_model` (capture provider asserts every call carries the bound model) |
| One-shot | UI: ONE-SHOT panel (inspect → approve → submit, single-attempt submit button) + "Create agents from detected models" button (asks which models before creating) | **Implemented and tested** | `static/index.html` (JS validated with `node --check`); `tests/ui_check_oneshot.py` (Playwright against the live server): 7 controls, initially-disabled gates, honest status, input guard — zero JS errors |
| V7 | MCP server, vision/screenshot interpretation, WebSocket/SSE execution streaming, semantic/vector memory, file & terminal tools | **Not implemented** | Deferred to V8+; documented in README and the compatibility assessment |

## Known limitations (documented, not claimed as tested)

1. **Live external form fill/submit (Arena + one-shot)** — the guarded browser path is
   implemented and the locator strategies are verified offline against a Google-DOM-like
   fixture (`tests/test_google_fill.py`), but no real Google Form has been inspected,
   filled or submitted from this environment yet (a form link is pending). Until then,
   external submission for any URL outside the registry stays `501` (tested).
2. **Real LLM connectivity** — the local gateway (`http://127.0.0.1:31415/v1`) is
   configured with an encrypted key and answers live (V7 executions verified twice with
   `protocol: native`). Arena/one-shot persona drafts are covered by scripted clients in
   tests; a live one-shot draft generation has not yet been run end to end.
3. **Selenium fallback** and **live Mode A inspection** were not exercised in this environment.
4. Tests run against an isolated SQLite file (`STUDIO_DB`), never the developer's real
   `data/studio.sqlite3`.
5. **CI** (`.github/workflows/ci.yml`) is written but could not be executed from this
   machine; the local equivalent is `test.bat`.
6. **V7 deferrals (Not implemented)**: MCP protocol server, vision-based screenshot
   interpretation (screenshots are captured but not read), WebSocket/SSE live execution
   streaming (dashboard polls), semantic/vector memory, file & terminal tools.
7. **Generic DOM form extraction needs Playwright** — the Selenium fallback returns an
   honest error for `form.extract`; the Google Forms inspector path is engine-independent.
8. **Live tool calling was verified manually, not in CI**: `python tests/smoke_v7_execution.py`
   ran twice against the real gateway (`protocol: native`, both executions `completed` +
   verified, second run reused the shared context), but CI uses scripted clients only.
