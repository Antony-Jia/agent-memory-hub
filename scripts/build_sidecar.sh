#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYINSTALLER="${PYINSTALLER:-$ROOT/.venv/bin/pyinstaller}"
if [[ ! -x "$PYINSTALLER" ]]; then
  echo "pyinstaller not found at $PYINSTALLER; install with .venv/bin/python -m pip install pyinstaller==6.11.1" >&2
  exit 1
fi
mkdir -p resources dist/sidecar build/sidecar
"$PYINSTALLER" \
  --clean --noconfirm --onefile --name amh-api \
  --distpath dist/sidecar --workpath build/sidecar --specpath build/sidecar \
  --add-data "$ROOT/services/core/database/migrations:services/core/database/migrations" \
  --add-data "$ROOT/resources/tiktoken-cache:tiktoken-cache" \
  --hidden-import tiktoken_ext.openai_public \
  scripts/amh_api_entry.py
mkdir -p apps/desktop/src-tauri/resources
cp dist/sidecar/amh-api apps/desktop/src-tauri/resources/amh-api
chmod +x apps/desktop/src-tauri/resources/amh-api
echo "sidecar copied to apps/desktop/src-tauri/resources/amh-api"
