#!/usr/bin/env bash
# Launch the AgentHub MCP + REST/SSE + Dashboard server on 127.0.0.1:8765.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$ROOT_DIR"

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

if [[ -x ".venv/Scripts/python.exe" ]]; then
  PYTHON_BIN=".venv/Scripts/python.exe"
elif [[ -x ".venv/bin/python" ]]; then
  PYTHON_BIN=".venv/bin/python"
else
  PYTHON_BIN="python"
fi

echo "Starting AgentHub on http://${AGENTHUB_HOST:-127.0.0.1}:${AGENTHUB_PORT:-8765}/"
exec "$PYTHON_BIN" -m hub.server
