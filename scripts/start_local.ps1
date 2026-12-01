$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$PyExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PyExe)) {
    Write-Error "Virtual environment not found at $PyExe. Create Python 3.11 .venv and install requirements.txt first."
}

Write-Host "Checking Alter SQLite database integrity (idempotent migrations)..."
& $PyExe "scripts\migrate_006_phase6_final.py" --no-backup

Write-Host "Starting Alter AI Twin locally on http://127.0.0.1:8000 ..."
& $PyExe -m uvicorn code.src.main:app --host 127.0.0.1 --port 8000
