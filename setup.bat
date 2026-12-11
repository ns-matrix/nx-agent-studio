@echo off
setlocal
cd /d "%~dp0"
echo === NX Agent Studio — setup ===

python --version >nul 2>&1
if errorlevel 1 (
  echo Python was not found on PATH. Install Python 3.12+ first.
  exit /b 1
)

python -m pip install --upgrade pip
if errorlevel 1 exit /b 1

python -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

echo Installing Playwright Chromium (browser engine)...
python -m playwright install chromium
if errorlevel 1 exit /b 1

if not exist .env (
  copy .env.example .env >nul
  echo Created .env from .env.example — edit it if needed.
)

python -c "from studio.web import app; print('Import check OK —', len(app.routes), 'routes')"
if errorlevel 1 exit /b 1

echo.
echo Setup complete.
echo   start.bat   launch the studio on http://127.0.0.1:8769
echo   stop.bat    stop the running studio (frees the port)
echo   test.bat    run the full test suite (staged)
echo   update.bat  pull updates, back up the DB and refresh dependencies
exit /b 0
