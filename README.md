# NX Agent Studio

A **local-first multi-agent orchestration dashboard** for Windows and Python. Create AI agent passports with names, roles, ages, interests, personal knowledge, and working style. Select any number of agents, give them one shared task, and examine their individually generated outputs, execution timestamps, errors and event logs.

> **Research integrity:** Demo identities are fictional AI personas, not respondents. The system does not create or submit fabricated responses to live questionnaires. All generated outputs must be labelled synthetic when used in QA or research demonstrations.

## What works

- Responsive single-page UI with **Overview**, **Agent registry**, **Task assignments** and **Execution history**.
- Agent create/edit, individual passport, knowledge-base text, agent task history.
- Idempotent seeding of **55 synthetic agents**: 25 students, 10 office professionals, 10 homemakers, 10 older adults.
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

If your gateway needs authentication, configure `LLM_API_KEY` **locally**; do not put it in GitHub. Open **http://127.0.0.1:8769**. Click **Generate 55 demo personas**, then use **Task assignments** and **Execution history**. Alternatively, launch `start.bat` in the project folder.

On first use `data/studio.sqlite3` is created automatically. Do not commit the database or `.env` (both are excluded by `.gitignore`).

## API

| Method | Route | Function |
|---|---|---|
| GET | `/api/status` | Agent, run and worker status |
| GET, POST | `/api/agents` | List/create agents |
| GET, PUT | `/api/agents/{id}` | Passport/history; edit passport |
| POST | `/api/agents/seed-demo` | Seed example identities (only if empty) |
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