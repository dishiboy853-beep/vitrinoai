#!/usr/bin/env bash
# Serverda yangi kodni olib, xizmatni qayta yoqadi: sudo bash deploy/yangilash.sh
set -euo pipefail
APP=/opt/vitrino-ai-studio
cd "$APP" && sudo -u vitrino git pull --ff-only
sudo -u vitrino "$APP/backend/.venv/bin/pip" install --quiet -r backend/requirements.txt
set -a; . backend/.env; set +a
(cd backend && sudo -u vitrino -E .venv/bin/python manage.py migrate)
systemctl restart vitrino-studio
sleep 2; curl -s http://127.0.0.1:8001/api/health; echo
