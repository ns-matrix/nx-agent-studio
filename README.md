<div align="center">

<img src="assets/nx-agents-logo.webp" alt="NX Agents — connected specialist robots and central AI agent" width="190" />

# ✦ NX Agent Studio

**Local-first multi-agent orchestration and synthetic QA workspace**

*Create distinct AI agents. Assign tasks. Inspect runs. Build toward memory-aware, tool-enabled collaboration.*

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite](https://img.shields.io/badge/SQLite-Persistence-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![Playwright](https://img.shields.io/badge/Playwright-QA%20Fixtures-2EAD33?logo=playwright&logoColor=white)](https://playwright.dev/)
[![Local-first](https://img.shields.io/badge/Deployment-Localhost-64748B)](#security--research-integrity)

[Features](#what-the-repository-implements) · [Quick start](#quick-start) · [API](#api-reference) · [Architecture](#architecture) · [Roadmap](#planned-agent-room--autonomy-roadmap)

</div>

---

## Overview

**NX Agent Studio** is a Python/FastAPI application for managing fictional AI-agent personas and running the same task against multiple individually configured agents. Each agent has a passport (name, role, interests, description and knowledge), and each run stores per-agent text output, errors, timestamps and execution events. A local SQLite database preserves records between sessions.

The current runtime uses an OpenAI-compatible chat completions API. The tool-oriented **Agent Room** vision described below is a *roadmap*, not a claim that autonomous browser use, self-written notebooks or permission-scoped tool loops are already functional.

> **Research integrity:** Personas are explicitly synthetic, never real respondents. Do not fabricate survey participation or submit synthetic responses to live third-party questionnaires. External form submission is disabled.

## What the repository implements

| Area | Current capabilities |
|:--|:--|
| Agent registry | Create/edit agents; inspect identity, knowledge and execution history |
| Synthetic demo personas | Idempotent seeding of **55** example agents (25 students, 10 office professionals, 10 homemakers, 10 older adults) |
| Task orchestration | Assign one task to selected agents; bounded concurrent worker pool (default **5**) |
| LLM integration | Configurable OpenAI-compatible `/chat/completions` gateway and model |
| Persistence | SQLite-backed agents, jobs, runs, event logs and skill-exercise results |
| Agent context | Agent passport, knowledge text and up to five prior completed task outputs included as untrusted reference context |
| Run inspection | Queued/running/completed/failed jobs, generated text, errors and events |
| Provider settings | Connection check and provider test/update endpoints |
| Analytics | Job status counts and recent failures |
| Form inspection | **Read-only** Google Forms inspector for accessible visible-section questions, without answers or submission |
| Browser QA | Isolated **offline Playwright fixture** exercising navigation, reading, typing, dropdowns, clicking, scrolling, verification and screenshots |
| Tests | Local automated testing without live LLM API credits |

**Important distinction:** The Playwright QA fixture is a predefined local exercise, not a general agent-driven browser tool. The form inspector is a separate read-only API, not automatically invoked by agents during task execution. A successful LLM reply currently marks a job completed; it does **not** prove the user's objective was achieved.

## Quick start

### Requirements

- Windows with Python and pip (Python 3.10+ recommended).
- A running OpenAI-compatible LLM endpoint for real agent responses.
- Playwright Chromium installed for browser QA and form inspection.

```cmd
git clone https://github.com/ns-matrix/nx-agent-studio.git
cd nx-agent-studio
python -m pip install -r requirements.txt
python -m playwright install chromium
set "LLM_BASE_URL=http://127.0.0.1:31415/v1"
set "LLM_MODEL=auto"
set "AGENT_WORKERS=5"
python app.py
```

Open **http://127.0.0.1:8769**.

You can also run `start.bat` from the repository folder. Configure `LLM_API_KEY` locally if your provider requires authentication; never commit it to GitHub. The SQLite file defaults to `data/studio.sqlite3`; `.gitignore` excludes runtime data and environment files.

### Typical workflow

1. Create an agent or seed the fictional demo personas.
2. Edit each agent's passport, role and knowledge.
3. Select agents, assign a task title and instructions.
4. Inspect each agent's individual LLM output and execution events.
5. Use the separate read-only form-inspection and local browser-QA endpoints where appropriate.

## API reference

| Method | Route | Purpose |
|:--|:--|:--|
| GET | `/api/status` | Agent/run counts, worker count and LLM configuration |
| GET, POST | `/api/agents` | List and create agents |
| GET, PUT | `/api/agents/{agent_id}` | Agent passport, history, skill exercise history and edits |
| POST | `/api/agents/seed-demo` | Populate example synthetic agents when registry is empty |
| POST | `/api/runs` | Assign a task to selected agent IDs |
| GET | `/api/runs` | List recent runs |
| GET | `/api/runs/{run_id}` | Inspect run jobs, output, errors and events |
| GET | `/api/analytics` | Job counts and recent errors |
| GET | `/api/llm/check` | Check model endpoint connectivity |
| GET | `/api/settings/provider` | Current provider configuration (without raw key) |
| POST | `/api/settings/provider/test` | Test candidate LLM provider |
| PUT | `/api/settings/provider` | Change provider for the running application |
| POST | `/api/forms/inspect` | Read-only Google Forms inspection |
| POST | `/api/agents/{agent_id}/browser-qa` | Run isolated offline Playwright skill fixture |

Interactive FastAPI documentation: **http://127.0.0.1:8769/docs**

## Architecture

```mermaid
flowchart TD
    UI["Local browser UI<br/>static/index.html"] --> API["FastAPI<br/>studio/web.py"]
    API --> STORE["SQLite Store<br/>studio/core.py"]
    API --> ORCH["Run orchestrator<br/>bounded worker pool"]
    ORCH --> CONTEXT["Per-agent passport + knowledge<br/>+ prior task records"]
    CONTEXT --> LLM["OpenAI-compatible<br/>chat/completions"]
    LLM --> STORE
    API --> FORM["Read-only form inspector<br/>studio/form_inspector.py"]
    API --> QA["Offline Playwright QA fixture<br/>studio/browser_skills.py"]
    QA --> STORE
```

### Main source files

| File | Responsibility |
|:--|:--|
| `app.py` | Application entrypoint |
| `studio/core.py` | Agent registry, SQLite store, LLM client, task orchestration |
| `studio/web.py` | FastAPI routes |
| `studio/form_inspector.py` | Restricted read-only Google Forms extraction |
| `studio/browser_skills.py` | Offline fixture-based Playwright skill verification |
| `static/index.html` | Single-page local dashboard |
| `tests/` | Automated test suite |

### Supported configuration

| Variable | Default / usage |
|:--|:--|
| `LLM_BASE_URL` | `http://127.0.0.1:31415/v1` |
| `LLM_MODEL` | `auto` |
| `LLM_API_KEY` | Optional, keep secret |
| `AGENT_WORKERS` | `5` (runtime clamps to 1–55) |
| `STUDIO_PORT` | `8769` |
| `STUDIO_DB` | `data/studio.sqlite3` |

## Planned Agent Room & autonomy roadmap

These are **design goals, not implemented features** in this repository revision.

| Phase | Planned feature | What it adds |
|:--|:--|:--|
| P0 | Iterative agent runtime | Plan → call authorized tool → observe → verify → repeat |
| P0 | Capability and permission engine | Backend-enforced read/write/execute access and approval boundaries |
| P0 | Real browser tool routing | Controlled navigation, DOM extraction, click/type/scroll, screenshots |
| P0 | Objective-based run status | Distinguish LLM request success from actual task completion |
| P1 | Private Agent Rooms | Each agent's identity, personal workspace and notebook |
| P1 | Persistent structured memory | Episodic, semantic and procedural memory with provenance |
| P1 | Form intelligence | Reusable extraction of questions, options, required fields and sections |
| P1 | Shared context | Reuse one authorized page extraction across multiple agents |
| P2 | Skill registry | Versioned core, specialized and learned procedures |
| P2 | Learning journal | Store observations, mistakes and validated lessons |
| P2 | Multi-agent collaboration | Governed task delegation and knowledge sharing |
| P3 | Live execution inspector | Browser evidence, audited tool calls, retries and recovery |

### Proposed Agent Room model

```text
Agent Room
├── Agent passport and objectives
├── Personal memory
│   ├── Episodic experiences
│   ├── Semantic knowledge
│   └── Procedural methods
├── Private notebook
│   ├── Observations
│   ├── Learning journal
│   └── Mistakes and experiments
├── Skills
│   ├── Core
│   ├── Specialized
│   └── Proposed / validated
├── Permissions and approvals
├── Isolated task workspace
└── Execution and audit history
```

**Design principle:** the LLM provides reasoning; tools provide authorized environmental interaction; memory provides continuity; notebooks record learning; and the permission engine enforces boundaries.

## Security & research integrity

- **Single-user localhost project:** binds to `127.0.0.1` and has **no login/authentication**. Do not expose the app on a public network.
- Synthetic identities must remain visibly identified as AI test personas, not actual individuals.
- External form submission is not implemented. The form inspector is read-only, restricted to Google Forms HTTPS URLs and visible sections.
- Browser QA runs an offline fixture and does not submit third-party survey answers.
- Prior agent outputs are untrusted context, not verified facts or instructions.
- Task logs contain output and operational events, not hidden model chain-of-thought.
- There is no autonomous tool-calling loop, broad web search, general browser execution, vector retrieval, fine-grained permission engine or independent agent notebook yet.
- Runs cannot currently be cancelled mid-execution or automatically resumed after restart.
- Never commit API keys, `.env`, user data or the local SQLite database.

## Testing

```cmd
python -m pip install -r requirements.txt
python -m pip install pytest
python -m playwright install chromium
python -m pytest -q
```

CI workflow configuration is in [`.github/workflows/ci.yml`](.github/workflows/ci.yml). This README update changes documentation and branding only; it does not assert newly implemented runtime behavior.

---

<div align="center">

**NX Agent Studio · Local intelligence, coordinated agents, controlled execution**

Maintained in [ns-matrix/nx-agent-studio](https://github.com/ns-matrix/nx-agent-studio)

<img src="assets/nx-agents-logo.webp" alt="NX Agents symbol" width="80" />

</div>
