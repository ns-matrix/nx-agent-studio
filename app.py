"""Run NX Agent Studio on your Windows machine."""
import os
import logging


def load_env(path: str = '.env') -> None:
    """Minimal .env loader (no extra dependency). Existing environment
    variables always win, so real env vars remain the startup defaults."""
    if not os.path.exists(path):
        return
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, value)


load_env()  # must run before studio.core reads STUDIO_DB / LLM defaults

import uvicorn  # noqa: E402
from studio.web import app  # noqa: E402
from studio.runtime import store as _store  # noqa: E402
from studio.scheduler import get_worker  # noqa: E402

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)-7s | %(name)s | %(message)s', datefmt='%H:%M:%S')
    logging.getLogger('NX').info('Studio ready | External inspection and answer drafts; execution is local QA only')
    # Activate the agent ecosystem: provision rooms, recover stale statuses and
    # start the auto-work scheduler (agents learn autonomously on rotation).
    # Disable with STUDIO_AUTO_WORK=0 in .env or the environment.
    worker = get_worker(_store)
    worker.start()
    if worker.status()['enabled']:
        logging.getLogger('NX.scheduler').info(
            'Auto-work ON | agents activate and learn every %ds | '
            'toggle: POST /api/room/scheduler/toggle', worker.interval_s)
    else:
        logging.getLogger('NX.scheduler').info(
            'Auto-work OFF (STUDIO_AUTO_WORK=0) | agents idle until tasked')
    # Bind only localhost by default: no login/auth is enabled in this local MVP.
    uvicorn.run(app, host='127.0.0.1', port=int(os.getenv('STUDIO_PORT', '8769')), access_log=os.getenv('STUDIO_HTTP_LOGS', '0') == '1')
