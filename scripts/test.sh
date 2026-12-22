#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/backend"
[ -x .venv/bin/python ] || { echo "Avval: bash scripts/install.sh" >&2; exit 1; }
./.venv/bin/python -m pip install --quiet -r requirements-dev.txt
./.venv/bin/python -m pytest "$@"
