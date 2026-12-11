@echo off
setlocal
cd /d "%~dp0"
echo === NX Agent Studio — stop ===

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

echo Looking for a listener on port %STUDIO_PORT%...
powershell -NoProfile -Command "$listeners=@(Get-NetTCPConnection -LocalPort $env:STUDIO_PORT -State Listen -ErrorAction SilentlyContinue); if($listeners.Count -eq 0){Write-Host ('Nothing listening on port '+$env:STUDIO_PORT+' - the studio is already stopped.');exit 0}; $pids=$listeners|Select-Object -ExpandProperty OwningProcess -Unique; foreach($procId in $pids){ $p=Get-Process -Id $procId -ErrorAction SilentlyContinue; if($p){ Write-Host ('Stopping '+$p.ProcessName+' (PID '+$procId+')...'); try{ Stop-Process -Id $procId -Force -ErrorAction Stop } catch { Write-Host ('  could not stop PID '+$procId+': '+$_.Exception.Message); exit 1 } } else { Write-Host ('PID '+$procId+' already gone.') } }; Start-Sleep -Seconds 2; if(Get-NetTCPConnection -LocalPort $env:STUDIO_PORT -State Listen -ErrorAction SilentlyContinue){ Write-Host ('FAILED: port '+$env:STUDIO_PORT+' is still in use.'); exit 1 }; Write-Host ('Studio stopped - port '+$env:STUDIO_PORT+' is free.'); exit 0"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo Stop failed with code %RC%.
  exit /b %RC%
)
echo.
echo Done. Start again with start.bat
exit /b 0
