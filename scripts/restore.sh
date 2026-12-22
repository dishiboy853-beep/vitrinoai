#!/usr/bin/env bash
# Bazani tiklash. Avval serverni to'xtating! Foydalanish: bash scripts/restore.sh data/backups/vitrino-db-XXXX.sqlite
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ $# -ge 1 ] || { echo "Foydalanish: bash scripts/restore.sh <zaxira.sqlite>" >&2; exit 1; }
FILE="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
cd "$ROOT/backend" && ./.venv/bin/python manage.py restore "$FILE"
