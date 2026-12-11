@echo off
setlocal
cd /d "%~dp0"
echo === NX Agent Studio — update ===

REM 1) Precautionary database backup before touching anything.
if exist data\studio.sqlite3 (
  if not exist data\backups mkdir data\backups
  python -c "import shutil, datetime, os; src='data/studio.sqlite3'; dst=os.path.join('data','backups','studio-update-' + datetime.datetime.now().strftime('%%Y%%m%%d-%%H%%M%%S') + '.sqlite3'); shutil.copy2(src, dst); print('Pre-update backup:', dst)"
  if errorlevel 1 exit /b 1
)

REM 2) Refresh Python dependencies and the browser engine.
python -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
python -m playwright install chromium
if errorlevel 1 exit /b 1

REM 3) Import check (schema migrations run automatically on next start and
REM    create their own pre-migration backup under data/backups/).
python -c "from studio.web import app; print('Import check OK —', len(app.routes), 'routes')"
if errorlevel 1 exit /b 1

echo.
echo Update complete. Start with start.bat — migrations apply on boot.
exit /b 0
