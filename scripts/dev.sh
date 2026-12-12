#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/amh-api ]; then
  echo "missing .venv; run: python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2
  exit 1
fi

.venv/bin/amh-api &
api_pid=$!
trap 'kill "$api_pid" 2>/dev/null || true' EXIT

for _ in $(seq 1 30); do
  settings="$HOME/Library/Application Support/AgentMemoryHub/config/settings.json"
  if [ -f "$settings" ]; then
    export VITE_AMH_TOKEN="$(.venv/bin/python -c 'import json,sys; print(json.load(open(sys.argv[1])).get("api_token", ""))' "$settings")"
    break
  fi
  sleep 0.2
done

if [ ! -d apps/desktop/node_modules ]; then
  (cd apps/desktop && npm install)
fi
cd apps/desktop
npm run dev
