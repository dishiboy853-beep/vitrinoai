#!/usr/bin/env bash
# Baza zaxirasi (ixtiyoriy: --media bilan barcha yuklangan fayllar ham)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/backend" && ./.venv/bin/python manage.py backup "$@"
