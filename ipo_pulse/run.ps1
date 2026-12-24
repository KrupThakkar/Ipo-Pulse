# One-command launcher for IPO Pulse (Windows PowerShell)
param(
    [int]$Port = 8000,
    [string]$BindHost = "127.0.0.1"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Error "Virtual environment not found at $VenvPython. Run python -m venv --system-site-packages .venv first."
    exit 1
}

Set-Location $RepoRoot
Write-Host "Starting IPO Pulse on http://${BindHost}:${Port} ..." -ForegroundColor Cyan
Write-Host "Press Ctrl+C to stop." -ForegroundColor DarkGray
& $VenvPython -m uvicorn ipo_pulse.app:app --host $BindHost --port $Port --reload
