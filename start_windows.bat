@echo off
cd /d "%~dp0"
rem Double-click to launch Evidica. First run sets things up (~1 min).
rem Safe to copy this folder between computers: a missing or foreign virtual
rem environment is rebuilt here.
set NEED_SETUP=0
if not exist ".venv\Scripts\python.exe" set NEED_SETUP=1
if "%NEED_SETUP%"=="0" (
  .venv\Scripts\python -c "import fastapi, uvicorn, requests, pdfplumber, pypdfium2, reportlab" 1>nul 2>nul || set NEED_SETUP=1
)
if "%NEED_SETUP%"=="1" (
  echo Setting up Evidica -- first run, or environment needs rebuilding, about a minute...
  if exist .venv rmdir /s /q .venv
  python -m venv .venv || (echo Python 3 not found. Install it from python.org and try again. ^& pause ^& exit /b)
  .venv\Scripts\pip install --quiet --upgrade pip
  .venv\Scripts\pip install --quiet -r requirements.txt
)
echo Starting Evidica -- your browser will open in a moment.
set PYTHONPATH=src
.venv\Scripts\python -m evidica.cli serve
