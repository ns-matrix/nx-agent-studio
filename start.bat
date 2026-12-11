@echo off
setlocal
cd /d "%~dp0"
echo === NX Agent Studio — start ===

REM Resolve the port exactly like app.py does:
REM   real env STUDIO_PORT  >  .env STUDIO_PORT  >  8769
set "USER_PORT=%STUDIO_PORT%"
set "STUDIO_PORT=8769"
if exist .env (
  for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
    if /i "%%A"=="STUDIO_PORT" set "STUDIO_PORT=%%~B"
  )
)
if not "%USER_PORT%"=="" set "STUDIO_PORT=%USER_PORT%"

REM Refuse to double-start: is something already listening on that port?
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort $env:STUDIO_PORT -State Listen -ErrorAction SilentlyContinue) { exit 1 } else { exit 0 }"
if errorlevel 1 (
  echo.
  echo Something is already listening on port %STUDIO_PORT%.
  echo   Open   http://127.0.0.1:%STUDIO_PORT%
  echo   Or run  stop.bat  first, then start.bat again.
  exit /b 1
)

REM Install dependencies only when they are missing (use setup.bat/update.bat
REM for an explicit refresh).
python -c "import fastapi, uvicorn, playwright, httpx, pydantic" >nul 2>&1
if errorlevel 1 (
  echo Installing dependencies...
  python -m pip install -r requirements.txt
  if errorlevel 1 exit /b 1
)

echo Starting NX Agent Studio on http://127.0.0.1:%STUDIO_PORT%
echo   Stop with Ctrl+C in this window, or run stop.bat from another console.
python app.py
exit /b %ERRORLEVEL%
