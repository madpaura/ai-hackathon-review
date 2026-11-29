#!/usr/bin/env bash
# Local run: builds the UI once and serves API + UI on http://localhost:8000
set -euo pipefail
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r backend/requirements.txt
[ -f .env ] || cp .env.example .env
[ -f samples/out/ideas.xlsx ] || .venv/bin/python samples/generate_samples.py
set -a; source .env; set +a
# Rebuild the UI if dist is missing, was built for a different HRS_BASE_PATH, or REBUILD_UI=1
if [ ! -f frontend/dist/.base-path ] || [ "$(cat frontend/dist/.base-path 2>/dev/null)" != "${HRS_BASE_PATH:-/}" ]; then REBUILD_UI=1; fi
if [ ! -d frontend/dist ] || [ "${REBUILD_UI:-0}" = "1" ]; then (cd frontend && npm install --no-audit --no-fund && npx vite build && echo "${HRS_BASE_PATH:-/}" > dist/.base-path); fi
export HRS_DATA_DIR="${HRS_DATA_DIR:-./data}"
exec .venv/bin/uvicorn --app-dir backend app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
