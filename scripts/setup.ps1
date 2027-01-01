# One-time setup on Windows. Usage:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location "$root\services\orchestrator"
if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -e ".[dev]"
Pop-Location
Push-Location "$root\apps\web"
npm install
Pop-Location
Write-Host "Setup complete. Run scripts\dev.ps1 to start ARIA."
