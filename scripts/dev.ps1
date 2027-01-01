# Start ARIA for local development: orchestrator on :8000, web on :5173 (proxying /v1 to :8000).
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
$root = Split-Path -Parent $PSScriptRoot
$api = Start-Process -PassThru -WorkingDirectory "$root\services\orchestrator" `
  -FilePath "$root\services\orchestrator\.venv\Scripts\python.exe" `
  -ArgumentList "-m","uvicorn","aria.main:app","--host","127.0.0.1","--port","8000"
$web = Start-Process -PassThru -WorkingDirectory "$root\apps\web" -FilePath "npm.cmd" -ArgumentList "run","dev"
Write-Host "ARIA core  -> http://localhost:8000/docs"
Write-Host "ARIA web   -> http://localhost:5173   (use Chrome or Edge for voice)"
Write-Host "Press Enter to stop both."
[void][Console]::ReadLine()
Stop-Process -Id $api.Id, $web.Id -ErrorAction SilentlyContinue
