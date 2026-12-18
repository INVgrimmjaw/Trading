# Starts Signal Desk at http://127.0.0.1:8000  (Ctrl+C to stop)
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "First run: creating virtual environment and installing dependencies..."
    python -m venv (Join-Path $root ".venv")
    & $py -m pip install -r (Join-Path $root "backend\requirements.txt")
}
Start-Process "http://127.0.0.1:8000"
& $py -W ignore -m uvicorn app.main:app --app-dir (Join-Path $root "backend") --host 127.0.0.1 --port 8000
