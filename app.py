"""Run NX Agent Studio on your Windows machine."""
import os
import uvicorn
from studio.web import app

if __name__ == '__main__':
    # Bind only localhost by default: no login/auth is enabled in this local MVP.
    uvicorn.run(app, host='127.0.0.1', port=int(os.getenv('STUDIO_PORT','8769')))
