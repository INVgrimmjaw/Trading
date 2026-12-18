@echo off
rem Starts Signal Desk at http://127.0.0.1:8000  (Ctrl+C to stop)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First run: creating virtual environment and installing dependencies...
  python -m venv .venv
  ".venv\Scripts\python.exe" -m pip install -r backend\requirements.txt
)
start "" http://127.0.0.1:8000
".venv\Scripts\python.exe" -W ignore -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
