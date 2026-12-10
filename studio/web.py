"""FastAPI local UI and task endpoints. Uses localhost-only defaults."""
from __future__ import annotations
import os
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from .core import Store, Orchestrator

ROOT = Path(__file__).resolve().parent.parent
store = Store()
orchestrator = Orchestrator(store, max_workers=int(os.getenv('AGENT_WORKERS', '5')))
app = FastAPI(title='NX Agent Studio', version='0.1.0')


class AgentInput(BaseModel):
    name: str = Field(min_length=1,max_length=100)
    role: str = Field(min_length=1,max_length=100)
    age: int | None = Field(default=None, ge=0, le=120)
    occupation: str = Field(default='',max_length=100)
    hobbies: str = Field(default='',max_length=1000)
    description: str = Field(default='',max_length=3000)
    knowledge: str = Field(default='',max_length=16000)


class TaskInput(BaseModel):
    title: str = Field(min_length=1,max_length=200)
    instructions: str = Field(min_length=1,max_length=20000)
    agent_ids: list[str] = Field(min_length=1,max_length=500)


@app.get('/')
def index():
    return FileResponse(ROOT/'static'/'index.html')


@app.get('/api/status')
def status():
    return {'agents':len(store.agents()), 'runs':len(store.runs()),
            'workers':orchestrator.max_workers, 'model':orchestrator.client.model,
            'endpoint':orchestrator.client.base_url}


@app.get('/api/agents')
def agents():
    return store.agents()


@app.post('/api/agents',status_code=201)
def add_agent(payload: AgentInput):
    return store.add_agent(payload.model_dump())


@app.put('/api/agents/{agent_id}')
def update_agent(agent_id: str, payload: AgentInput):
    if store.get_agent(agent_id) is None:
        raise HTTPException(status_code=404,detail='Agent not found')
    store.update_agent(agent_id, payload.model_dump())
    return store.get_agent(agent_id)


@app.get('/api/agents/{agent_id}')
def agent_detail(agent_id: str):
    agent = store.get_agent(agent_id)
    if not agent:
        raise HTTPException(404,'Agent not found')
    return {'agent':agent,'history':store.agent_history(agent_id)}


@app.post('/api/agents/seed-demo')
def seed_demo():
    store.seed_demo()
    return {'agents':len(store.agents())}


@app.get('/api/runs')
def runs():
    return store.runs()


@app.get('/api/runs/{run_id}')
def run_detail(run_id: str):
    detail = store.run_detail(run_id)
    if not detail:
        raise HTTPException(404,'Task run not found')
    return detail


@app.post('/api/runs',status_code=202)
def create_run(payload: TaskInput):
    try:
        run_id = orchestrator.submit(payload.title,payload.instructions,payload.agent_ids)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    return {'id':run_id}


from .form_inspector import inspect_form
from urllib import request

class FormInspection(BaseModel):
    url: str = Field(max_length=2048)

@app.post('/api/forms/inspect')
def form_inspection(payload: FormInspection):
    try:
        return inspect_form(payload.url)
    except Exception as exc:
        raise HTTPException(400, str(exc)[:500]) from exc

@app.get('/api/llm/check')
def llm_check():
    client = orchestrator.client
    try:
        req = request.Request(client.base_url+'/models', headers={'Authorization':'Bearer '+client.api_key})
        with request.urlopen(req, timeout=8) as response:
            return {'connected':response.status==200,'model':client.model}
    except Exception:
        return {'connected':False,'model':client.model}
