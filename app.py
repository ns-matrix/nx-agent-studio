"""Run NX Agent Studio on your Windows machine."""
import os
import logging
import uvicorn
from studio.web import app

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)-7s | %(name)s | %(message)s', datefmt='%H:%M:%S')
    logging.getLogger('NX').info('Studio ready | External inspection and answer drafts; execution is local QA only')
    # Bind only localhost by default: no login/auth is enabled in this local MVP.
    uvicorn.run(app, host='127.0.0.1', port=int(os.getenv('STUDIO_PORT','8769')), access_log=os.getenv('STUDIO_HTTP_LOGS','0')=='1')
