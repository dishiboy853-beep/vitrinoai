#!/usr/bin/env bash
# VITRINO AI STUDIO backend'ini Ubuntu serverga (22.04/24.04) o'rnatadi: Python, FFmpeg, systemd, HTTPS (Caddy).
# Ishlatish (root sifatida, kod /opt/vitrino-ai-studio ichida turishi kerak):
#   sudo bash deploy/setup-server.sh studio.sizning-domen.com https://vitrino-nine.vercel.app
set -euo pipefail

DOMAIN="${1:-}"; SITE="${2:-}"
[ -n "$DOMAIN" ] && [ -n "$SITE" ] || { echo "Ishlatish: sudo bash deploy/setup-server.sh DOMEN SAYT_MANZILI"; exit 1; }
[ "$(id -u)" = 0 ] || { echo "Root sifatida yuriting (sudo)."; exit 1; }
SITE="${SITE%/}"
APP=/opt/vitrino-ai-studio
[ -f "$APP/backend/manage.py" ] || { echo "Kod $APP ichida emas. Avval: git clone <repo> $APP"; exit 1; }

echo "==> 1/6 Paketlar"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-venv python3-pip ffmpeg ufw curl gnupg debian-keyring debian-archive-keyring apt-transport-https
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  apt-get update -y && apt-get install -y caddy
fi

echo "==> 2/6 Foydalanuvchi va papkalar"
id vitrino >/dev/null 2>&1 || useradd --system --home /var/lib/vitrino --shell /usr/sbin/nologin vitrino
mkdir -p /var/lib/vitrino && chown -R vitrino:vitrino /var/lib/vitrino
chown -R vitrino:vitrino "$APP"

echo "==> 3/6 Virtual muhit"
sudo -u vitrino python3 -m venv "$APP/backend/.venv"
sudo -u vitrino "$APP/backend/.venv/bin/pip" install --quiet --upgrade pip
sudo -u vitrino "$APP/backend/.venv/bin/pip" install --quiet -r "$APP/backend/requirements.txt"

echo "==> 4/6 Sozlamalar (.env)"
ENVF="$APP/backend/.env"
if [ ! -f "$ENVF" ]; then
  SSO=$(openssl rand -hex 32)
  cat > "$ENVF" <<ENV
VITRINO_DATA_DIR=/var/lib/vitrino
VITRINO_SECRET_KEY=$(openssl rand -hex 32)
VITRINO_FRONTEND_ORIGINS=$SITE
VITRINO_ADMIN_EMBED_ORIGINS=$SITE
VITRINO_PUBLIC_URL=$SITE
VITRINO_COOKIE_SECURE=true
VITRINO_TRUST_PROXY=true
VITRINO_SSO_SECRET=$SSO
ENV
  chown vitrino:vitrino "$ENVF"; chmod 600 "$ENVF"
else
  echo ".env mavjud, o'zgartirilmadi."
fi

echo "==> 5/6 Baza va administrator"
cd "$APP/backend"
set -a; . "$ENVF"; set +a
sudo -u vitrino -E "$APP/backend/.venv/bin/python" manage.py migrate
if ! sudo -u vitrino -E "$APP/backend/.venv/bin/python" manage.py list-admins 2>/dev/null | grep -q '@'; then
  echo "Birinchi administrator (parol faqat shu yerda kiritiladi):"
  read -r -p "Admin email: " AE; read -r -p "Ism: " AN
  sudo -u vitrino -E "$APP/backend/.venv/bin/python" manage.py create-admin --email "$AE" --name "$AN"
fi

echo "==> 6/6 Xizmat va HTTPS"
cat > /etc/systemd/system/vitrino-studio.service <<UNIT
[Unit]
Description=VITRINO AI STUDIO backend
After=network.target

[Service]
User=vitrino
WorkingDirectory=$APP/backend
EnvironmentFile=$ENVF
ExecStart=$APP/backend/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8001 --workers 1
Restart=always
RestartSec=3
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/caddy/Caddyfile <<CADDY
$DOMAIN {
    encode gzip
    reverse_proxy 127.0.0.1:8001
}
CADDY
systemctl daemon-reload
systemctl enable --now vitrino-studio
systemctl restart caddy
ufw allow 22/tcp >/dev/null; ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null; ufw --force enable >/dev/null

sleep 3
echo
echo "Tekshiruv: curl -s http://127.0.0.1:8001/api/health"
curl -s http://127.0.0.1:8001/api/health || echo "(backend javob bermadi: journalctl -u vitrino-studio -n 50)"
echo
echo "=============================================================="
echo "Vercel -> Project -> Settings -> Environment Variables ga yozing:"
echo "  AI_STUDIO_BACKEND_URL = https://$DOMAIN"
echo "  AI_STUDIO_SSO_SECRET  = $(grep '^VITRINO_SSO_SECRET=' "$ENVF" | cut -d= -f2)"
echo "Keyin Vercel'da Redeploy qiling."
echo "=============================================================="
