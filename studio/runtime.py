"""Application singletons shared by the API layer.

Order matters: Store (runs migrations) -> single-agent bootstrap -> persona
registration -> settings/provider -> orchestrator -> benchmark manager.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger('NX.runtime')

from .core import Orchestrator, Store
from .single_agent import bootstrap_one
from .personas import register_personas
from .config import SettingsManager
from .llm_provider import LLMProviderManager
from .events import EventRecorder
from .browser_engine import BrowserSessionManager
from .benchmark import BenchmarkManager
from .agent_runtime import AgentRuntime

store = Store()
bootstrap_result = bootstrap_one(store)
persona_result = register_personas(store)
settings = SettingsManager(store)
provider = LLMProviderManager(store)
events = EventRecorder(store)
runtime_settings = settings.get_runtime()
browsers = BrowserSessionManager(runtime_settings)

_workers = int(os.getenv('AGENT_WORKERS', str(runtime_settings.workers)))
orchestrator = Orchestrator(store, client=provider, max_workers=_workers)

benchmark_manager = BenchmarkManager(
    store, get_client=lambda: orchestrator.client,
    settings=settings, browsers=browsers, events=events)

# V7 iterative agent runtime (tool loop) — same store/provider/browser pool.
agent_runtime = AgentRuntime(store, provider=provider, browsers=browsers,
                             settings=runtime_settings)

# Cached LLM connectivity status (never triggers a live probe per poll).
llm_status: dict = {'connected': None, 'endpoint': provider.base_url,
                    'model': provider.model, 'checked_at': None}


def refresh_llm_status(result: dict | None = None) -> dict:
    from .models import timestamp
    llm_status.update(result or {'connected': None})
    llm_status['endpoint'] = provider.base_url
    llm_status['model'] = provider.model
    llm_status['checked_at'] = timestamp()
    return llm_status


log.info('RUNTIME | ready | agents=%d | personas=%d | migrated=%s',
         len(store.agents()), len(persona_result.get('created', [])),
         bootstrap_result.get('initialized'))
