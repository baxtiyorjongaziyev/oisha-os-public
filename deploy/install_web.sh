#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUNDLE_PATH="${1:-${HOME}/oisha-web-bundle.tar.gz}"
WEB_DIR="/home/deploy/oisha-web"
if [ ! -d /home/deploy ] && [ -d /home/ubuntu ]; then
  WEB_DIR="/home/ubuntu/oisha-web"
fi

# 1. Ensure node is installed
if ! command -v node >/dev/null 2>&1 || [ "$(node -v | cut -c2-3 | tr -d '.')" -lt 20 ]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt-get install -y -qq nodejs
fi

# 2. Extract standalone bundle
sudo systemctl stop oisha-web 2>/dev/null || true
sudo rm -rf "$WEB_DIR"
sudo mkdir -p "$WEB_DIR"
sudo tar -xzf "$BUNDLE_PATH" -C "$WEB_DIR"
if id -u deploy >/dev/null 2>&1; then
  sudo chown -R deploy:deploy "$WEB_DIR"
fi
rm -f "$BUNDLE_PATH"

# 3. Setup systemd unit
sudo cp "${SCRIPT_DIR}/oisha-web.service" /etc/systemd/system/oisha-web.service
sudo systemctl daemon-reload
sudo systemctl enable oisha-web
sudo systemctl restart oisha-web

# 4. Setup Caddyfile or Nginx snippet so Next.js routes/BFF reach port 3000
if systemctl is-active --quiet caddy; then
  sudo cp "${SCRIPT_DIR}/Caddyfile" /etc/caddy/Caddyfile
  sudo caddy validate --config /etc/caddy/Caddyfile
  sudo systemctl reload caddy
elif systemctl is-active --quiet nginx; then
  NGX_SITE=/etc/nginx/sites-enabled/oisha.conf
  [[ -f "$NGX_SITE" ]] || NGX_SITE=/etc/nginx/sites-enabled/oisha
  if [[ -f "$NGX_SITE" ]]; then
    sudo install -m 0644 "${SCRIPT_DIR}/nginx-oisha-web.conf" /etc/nginx/snippets/oisha-web.conf
    NGX_BAK="$(mktemp /tmp/oisha-web-nginx.XXXXXX)"
    sudo cp "$NGX_SITE" "$NGX_BAK"
    if ! sudo grep -q 'snippets/oisha-web.conf' "$NGX_SITE"; then
      if sudo grep -q 'include /etc/nginx/snippets/oisha-gemini-telegram.conf;' "$NGX_SITE"; then
        sudo sed -i '0,/include \/etc\/nginx\/snippets\/oisha-gemini-telegram.conf;/s//&\n    include \/etc\/nginx\/snippets\/oisha-web.conf;/' "$NGX_SITE"
      else
        sudo sed -i '0,/location \/ {/s//include \/etc\/nginx\/snippets\/oisha-web.conf;\n    location \/ {/' "$NGX_SITE"
      fi
    fi
    if sudo nginx -t; then
      sudo systemctl reload nginx
    else
      echo "[WEB] XATO: nginx -t yiqildi — eski konfiguratsiya tiklanmoqda"
      sudo cp "$NGX_BAK" "$NGX_SITE"
      rm -f "$NGX_BAK"
      exit 1
    fi
    rm -f "$NGX_BAK"
  else
    echo "[WEB] Nginx faol lekin $NGX_SITE topilmadi."
  fi
else
  echo "[WEB] Caddy/Nginx faol emas — proxy bosqichi o'tkazib yuborildi."
fi

# 5. Verify local port 3000 and domain routes
sleep 6
sudo systemctl status oisha-web --no-pager | head -10 || true
if ! sudo systemctl is-active --quiet oisha-web; then
  echo "XATO: oisha-web servisi ishga tushmadi"
  sudo journalctl -u oisha-web --no-pager -n 40 || true
  exit 1
fi
curl -s -m 8 -o /dev/null -w 'localhost:3000 -> %{http_code}\n' http://127.0.0.1:3000/ || true
curl -s -m 8 -o /dev/null -w 'https://oisha.jonbranding.uz -> %{http_code}\n' https://oisha.jonbranding.uz/ || true
curl -s -m 8 -o /dev/null -w 'https://oisha.jonbranding.uz/chat -> %{http_code}\n' https://oisha.jonbranding.uz/chat || true
