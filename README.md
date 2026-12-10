# NX Agent Studio

A **local-first agent orchestration dashboard** for Windows and Python. The workspace starts with **one NX Primary Agent**; additional agents can be created individually from the Agent Registry when needed. Review tasks, skill permissions, historical outputs, errors and execution event logs.

> **Research integrity:** Demo identities are fictional AI personas, not respondents. The system does not create or submit fabricated responses to live questionnaires. All generated outputs must be labelled synthetic when used in QA or research demonstrations.

## What works

- Responsive single-page UI with **Overview**, **Agent registry**, **Task assignments** and **Execution history**.
- Agent create/edit, individual passport, knowledge-base text, agent task history.
- **One-agent default:** a one-time startup migration archives legacy demo agents and makes exactly one agent active. No agent records or historical jobs are deleted. Agents created later survive restarts.
- Parallel task execution using a bounded worker pool (default: five concurrent jobs).
- OpenAI-compatible `/chat/completions` endpoint and configurable model.
- SQLite-based durable records for agents, runs, jobs and event logs. Job statuses: queued, running, completed, failed.
- Output and errors inspectable from the dashboard. API docs at `/docs`.
- Core automated tests using a fake local LLM (no API credits required).

## Quick start (Windows CMD)

```cmd
cd /d "%USERPROFILE%\Downloads\nx-agent-studio"
python -m pip install -r requirements.txt
set "LLM_BASE_URL=http://127.0.0.1:31415/v1"
set "LLM_MODEL=auto"
set "AGENT_WORKERS=5"
python app.py
```

If your gateway needs authentication, configure `LLM_API_KEY` **locally**; do not put it in GitHub. Open **http://127.0.0.1:8769**. One primary agent is already available. Use **Task assignments** to run it, or **Agent Registry → Create Agent** to add more agents when needed. Alternatively, launch `start.bat` in the project folder.

On first use `data/studio.sqlite3` is created automatically. Do not commit the database or `.env` (both are excluded by `.gitignore`).


## Single-agent migration (important)

On the first application start after updating, `studio.single_agent.bootstrap_one` archives existing demo profiles by setting `agents.is_active=0`, while creating **NX Primary Agent** (or retaining an existing single active agent). Archived profiles are hidden from new task assignments; their IDs remain in SQLite so previous tasks, logs, and memory are still readable. **No historical data is deleted.**

The migration records completion in the `studio_settings` table. Subsequent server restarts **do not re-archive agents you create later**. Before upgrading, make a copy of `data/studio.sqlite3` as a backup. The old 55-agent demo seed button and endpoint are disabled.

This product is independent of the linked [Agents Arena](https://github.com/agents-arena/agents-arena) example. We use its server-authoritative workflow as an architectural reference; the games, Go server, and match system are not imported.

## API

| Method | Route | Function |
|---|---|---|
| GET | `/api/status` | Agent, run and worker status |
| GET, POST | `/api/agents` | List/create agents |
| GET, PUT | `/api/agents/{id}` | Passport/history; edit passport |
| POST | `/api/agents/seed-demo` | Retired (HTTP 410). Create agents individually. |
| POST | `/api/runs` | Submit task to selected agent IDs |
| GET | `/api/runs` | Recent run summaries |
| GET | `/api/runs/{id}` | Individual jobs, outputs and event logs |

## Architecture

```text
Browser UI (static/index.html)
  └─ FastAPI (studio/web.py)
       ├─ Agent registry and SQLite event store (studio/core.py)
       └─ Orchestrator: controller and bounded ThreadPoolExecutor
            └─ Each agent: personal context + assigned task
                 └─ OpenAI-compatible LLM endpoint → output / error → SQLite
```

`LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`, `AGENT_WORKERS`, `STUDIO_PORT`, and `STUDIO_DB` are supported environment variables.

## Scope / security

- This is a **single-user localhost MVP**. It deliberately binds to `127.0.0.1`. It has **no login/authentication**; do not expose the server publicly.
- Personal knowledge is scoped per agent via prompt context; it is not a vector/RAG index yet.
- "Research" and "writing" are LLM-based tasks. This MVP has **no web search, authenticated browser automation, Playwright execution, external form submission, email actions, or autonomous tool loop**. Those require explicit, permission-scoped tools and additional safeguards.
- Task logs contain metadata and final output, not hidden model reasoning. They do not claim to reveal private chain-of-thought.
- Runs cannot be cancelled mid-flight and tasks queued just before a restart are not resumed automatically.
- A real LLM endpoint is needed for production task execution; automated tests use a fake client.

## Test

```cmd
python -m pip install pytest
python -m pytest -q
```

See `.github/workflows/ci.yml` for automated smoke tests.