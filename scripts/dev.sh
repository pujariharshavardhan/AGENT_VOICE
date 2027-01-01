#!/usr/bin/env bash
# Start ARIA for local development (macOS/Linux/Git Bash).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/services/orchestrator/.venv/bin/python"; [ -x "$PY" ] || PY="$ROOT/services/orchestrator/.venv/Scripts/python"
(cd "$ROOT/services/orchestrator" && "$PY" -m uvicorn aria.main:app --host 127.0.0.1 --port 8000) &
API=$!
(cd "$ROOT/apps/web" && npm run dev) &
WEB=$!
trap 'kill $API $WEB 2>/dev/null' EXIT
echo "ARIA web -> http://localhost:5173   core -> http://localhost:8000/docs"
wait
