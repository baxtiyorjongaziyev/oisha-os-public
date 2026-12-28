#!/usr/bin/env bash
# Amina AI (Hermes Agent Telegram Gateway) — Hetzner Ubuntu 24.04 tiklash va sozlash skripti.
# Ishlatish: sudo bash deploy/hermes/setup.sh [--force-config]

set -euo pipefail

FORCE_CONFIG=0
if [ "${1:-}" = "--force-config" ]; then
  FORCE_CONFIG=1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
HERMES_USER="hermes"
HERMES_BASE="/home/${HERMES_USER}"
HERMES_HOME="${HERMES_BASE}/.hermes"
HERMES_AGENT_DIR="${HERMES_BASE}/hermes-agent"
HERMES_VENV="${HERMES_AGENT_DIR}/venv"
HERMES_REPO_URL="${HERMES_REPO_URL:-https://github.com/NousResearch/hermes-agent.git}"

echo "=== Amina AI (Hermes Gateway) sozlash boshlandi ==="

# 1. Foydalanuvchi va systemd linger (cron/systemd-run uchun zarur)
if ! id -u "$HERMES_USER" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$HERMES_USER"
  echo "[OK] $HERMES_USER foydalanuvchisi yaratildi."
fi
# Amina Oisha papkasini ocha olmasligi kerak: vazifalar koʻprigi unga alohida ACL bilan ochiq.
if id -nG "$HERMES_USER" | grep -qw deploy; then
  gpasswd -d "$HERMES_USER" deploy
fi
loginctl enable-linger "$HERMES_USER" 2>/dev/null || true

# 2. Kataloglar, Hermes Agent manba kodi va Python 3.12 venv
install -d -m 0750 -o "$HERMES_USER" -g "$HERMES_USER" "$HERMES_HOME"
if [ ! -f "${HERMES_AGENT_DIR}/pyproject.toml" ]; then
  if [ -d "$HERMES_AGENT_DIR" ] && [ -n "$(ls -A "$HERMES_AGENT_DIR" 2>/dev/null || true)" ]; then
    echo "[XATO] ${HERMES_AGENT_DIR} boʻsh emas, lekin pyproject.toml topilmadi." >&2
    exit 1
  fi
  rm -rf "$HERMES_AGENT_DIR"
  sudo -iu "$HERMES_USER" git clone --depth 1 "$HERMES_REPO_URL" "$HERMES_AGENT_DIR"
  echo "[OK] Hermes Agent repozitoriysi yuklab olindi: $HERMES_AGENT_DIR"
fi

if [ ! -x "${HERMES_VENV}/bin/python" ]; then
  PY_BIN="$(command -v python3.12 || command -v python3)"
  sudo -iu "$HERMES_USER" "$PY_BIN" -m venv "$HERMES_VENV"
  echo "[OK] Virtualenv yaratildi: $HERMES_VENV"
fi

# Hermes paketining oʻzini va Python 3.12 ga mos anthropic/pydantic versiyalarini oʻrnatish
sudo -iu "$HERMES_USER" "${HERMES_VENV}/bin/python" -m pip install -q --upgrade pip
sudo -iu "$HERMES_USER" "${HERMES_VENV}/bin/python" -m pip install -q -e "$HERMES_AGENT_DIR"
sudo -iu "$HERMES_USER" "${HERMES_VENV}/bin/python" -m pip install -q "anthropic==0.125.0" "pydantic==2.14.1"

# 3. SOUL.md va config.yaml sinxronlash
install -m 0644 -o "$HERMES_USER" -g "$HERMES_USER" "${SCRIPT_DIR}/SOUL.md" "${HERMES_HOME}/SOUL.md"
if [ ! -f "${HERMES_HOME}/config.yaml" ] || [ "$FORCE_CONFIG" = "1" ]; then
  if [ -f "${HERMES_HOME}/config.yaml" ]; then
    cp -a "${HERMES_HOME}/config.yaml" "${HERMES_HOME}/config.yaml.bak-$(date -u +%Y%m%dT%H%M%SZ)"
  fi
  install -m 0640 -o "$HERMES_USER" -g "$HERMES_USER" "${SCRIPT_DIR}/config.yaml" "${HERMES_HOME}/config.yaml"
  echo "[OK] config.yaml oʻrnatildi: ${HERMES_HOME}/config.yaml"
else
  echo "[OK] Mavjud config.yaml saqlab qolindi (--force-config bilan yangilash mumkin)."
fi

# 4. .env shabloni va guruh mention guardlari
if [ ! -f "${HERMES_HOME}/.env" ]; then
  install -m 0600 -o "$HERMES_USER" -g "$HERMES_USER" "${SCRIPT_DIR}/.env.example" "${HERMES_HOME}/.env"
  echo "[MUHIM] ${HERMES_HOME}/.env shablondan yaratildi — haqiqiy tokenlarni kiriting."
fi

PYTHONPATH="$REPO_ROOT" python3 -c "
import pathlib
from scripts.hermes_env_guard import enforce_hermes_telegram_guards, ensure_amina_soul_guards
ensure_amina_soul_guards(pathlib.Path('${HERMES_HOME}/SOUL.md'))
enforce_hermes_telegram_guards(pathlib.Path('${HERMES_HOME}/.env'), owner_user='${HERMES_USER}')
"

# 5. Systemd unit oʻrnatish
install -d -m 0755 /etc/amina
install -m 0644 "${SCRIPT_DIR}/guard.nft" /etc/amina/guard.nft
nft -c -f /etc/amina/guard.nft
install -m 0644 "${REPO_ROOT}/deploy/systemd/amina-guard.service" "${REPO_ROOT}/deploy/systemd/hermes-gateway.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable amina-guard.service hermes-gateway.service
systemctl restart amina-guard.service
echo "[OK] hermes-gateway.service oʻrnatildi va yoqildi."
echo "Ishga tushirish: sudo systemctl restart hermes-gateway.service"
