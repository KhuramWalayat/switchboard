#!/usr/bin/env bash
# Install dependencies (first run only), build the UI and start Switchboard on http://localhost:8000.
set -euo pipefail
cd "$(dirname "$0")"

python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
  echo "Note: Python 3.11+ is recommended (tested on 3.13); you have $(python3 --version). Continuing." >&2
node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit(a > 20 || (a === 20 && b >= 19) ? 0 : 1)' || {
  echo "Node 20.19+ is required for the UI build (you have $(node --version)). With nvm: nvm install 22" >&2
  exit 1
}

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

echo "Switchboard: http://localhost:${SWITCHBOARD_PORT:-8000}  (Ctrl+C to stop; state is kept in backend/switchboard.db)"
cd backend && exec python -m switchboard
