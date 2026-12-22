#!/usr/bin/env bash
# VITRINO AI STUDIO — backend o'rnatish (macOS / Linux). Faqat shu papka ichida ishlaydi,
# boshqa VITRINO loyihalariga tegmaydi.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
say() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
die() { printf '\033[1;31mXATO: %s\033[0m\n' "$*" >&2; exit 1; }

say "1/6 Python tekshiruvi"
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || die "Python 3.10+ topilmadi. macOS: 'brew install python@3.12' (Homebrew: https://brew.sh)"
echo "Python: $($PY --version)"

say "2/6 FFmpeg tekshiruvi"
if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "FFmpeg topilmadi. Homebrew orqali o'rnatilmoqda (brew install ffmpeg)..."
    brew install ffmpeg
  elif command -v apt-get >/dev/null 2>&1; then
    echo "FFmpeg topilmadi. O'rnatish: sudo apt-get update && sudo apt-get install -y ffmpeg"
    sudo apt-get update && sudo apt-get install -y ffmpeg
  else
    die "FFmpeg topilmadi. Uni o'rnating: https://ffmpeg.org/download.html"
  fi
fi
ffmpeg -version | head -1

say "3/6 Virtual muhit va kutubxonalar (backend/.venv)"
cd "$ROOT/backend"
[ -d .venv ] || "$PY" -m venv .venv
./.venv/bin/python -m pip install --quiet --upgrade pip
./.venv/bin/python -m pip install --quiet -r requirements.txt
echo "Kutubxonalar o'rnatildi."

say "4/6 Sozlamalar (.env)"
cd "$ROOT"
if [ ! -f .env ]; then
  cp .env.example .env
  KEY="$(./backend/.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))')"
  # macOS (BSD sed) va Linux (GNU sed) uchun mos usul
  ./backend/.venv/bin/python - "$KEY" <<'PY'
import sys, pathlib
p = pathlib.Path(".env")
p.write_text(p.read_text().replace("VITRINO_SECRET_KEY=\n", "VITRINO_SECRET_KEY=" + sys.argv[1] + "\n", 1))
PY
  chmod 600 .env
  echo ".env yaratildi (tasodifiy maxfiy kalit bilan, ruxsat 600)."
else
  echo ".env allaqachon mavjud — o'zgartirilmadi."
fi

say "5/6 Ma'lumotlar bazasi"
cd "$ROOT/backend"
./.venv/bin/python manage.py migrate

say "6/6 Birinchi administrator"
if ./.venv/bin/python - <<'PY'
import sys
sys.path.insert(0, ".")
from app import db
db.run_migrations()
sys.exit(0 if db.q1("SELECT 1 FROM users WHERE role='admin'") else 1)
PY
then
  echo "Administrator allaqachon mavjud — o'tkazib yuborildi."
else
  echo "Admin hisobini yarating (parol faqat terminalda kiritiladi, hech qayerda saqlanmaydi — faqat hash):"
  ./.venv/bin/python manage.py create-admin
fi

say "Tekshiruv"
./.venv/bin/python manage.py check || true

printf '\n\033[1;32mTayyor!\033[0m\n'
echo "Ishga tushirish:  bash scripts/run-backend.sh      (http://127.0.0.1:8000)"
echo "Testlar:          bash scripts/test.sh"
echo "Eslatma: Frontend (Next.js) keyingi bosqichda qo'shiladi."
