#!/usr/bin/env bash
# Backend'ni ishga tushirish. DIQQAT: bitta jarayon (--workers 1): fon ishchisi shu jarayon ichida ishlaydi.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/backend"
[ -x .venv/bin/uvicorn ] || { echo "Avval: bash scripts/install.sh" >&2; exit 1; }
exec ./.venv/bin/uvicorn app.main:app --host "${VITRINO_HOST:-127.0.0.1}" --port "${VITRINO_PORT:-8000}" --workers 1
