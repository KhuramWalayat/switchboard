#!/usr/bin/env bash
# Install dependencies (first run only), build the UI and start Switchboard on http://localhost:8000.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  python3 -m venv .venv || {
    echo "Couldn't create a virtual environment. On Ubuntu/WSL: sudo apt install python3-venv" >&2
    exit 1
  }
fi
# shellcheck disable=SC1091
. .venv/bin/activate
pip install -q -r backend/requirements.txt

if [ ! -d frontend/node_modules ]; then
  (cd frontend && npm install --no-fund --no-audit)
fi
(cd frontend && npm run build --silent)

echo "Switchboard: http://localhost:8000  (Ctrl+C to stop; state is kept in backend/switchboard.db)"
cd backend && exec python -m switchboard
