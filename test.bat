@echo off
setlocal
cd /d "%~dp0"
echo === NX Agent Studio — tests ===
if not exist reports mkdir reports

echo [Stage 1/2] unit + integration (mocked LLM, no browser)...
python -m pytest -q -m "not browser and not e2e" --junitxml=reports\junit-unit.xml
if errorlevel 1 (
  echo Stage 1 FAILED — see reports\junit-unit.xml
  exit /b 1
)

echo [Stage 2/2] browser + end-to-end (real Chromium, mocked LLM)...
python -m playwright install chromium >nul 2>&1
python -m pytest -q -m "browser or e2e" --junitxml=reports\junit-browser.xml
if errorlevel 1 (
  echo Stage 2 FAILED — see reports\junit-browser.xml
  exit /b 1
)

echo.
echo All test stages passed. Results: reports\junit-*.xml
echo Optional real-LLM smoke: set LLM_API_KEY and run
echo   python tests\smoke_real_llm.py
exit /b 0
