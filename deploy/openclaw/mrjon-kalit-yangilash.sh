#!/usr/bin/env bash
# Mr.Jon AI (OpenClaw Gateway) kalitlarini Hetzner VPS da xavfsiz yangilash skripti.
#
# Qoʻllab-quvvatlanadigan muhit oʻzgaruvchilari (faqat berilganlari yangilanadi):
#   NEW_CLAUDE_TOKEN      — Mr.Jonning oʻz Claude tokeni (Oishanikini bermang) (offline paste-token orqali yoziladi)
#   NEW_MRJON_GEMINI_KEY  — Mr.Jon uchun alohida Google AI Studio Gemini API kaliti
#   NEW_MRJON_BOT_TOKEN   — @jon_clawbot Telegram BotFather tokeni
#   NEW_OPENCLAW_SECRET   — OpenClaw Gateway <-> Oisha webhook umumiy maxfiy kaliti
#
# Ishlatish (serverda deploy foydalanuvchisi sifatida; skript oʻzi sudo oladi):
#   NEW_MRJON_GEMINI_KEY="..." bash deploy/openclaw/mrjon-kalit-yangilash.sh
#   NEW_CLAUDE_TOKEN="..."     bash deploy/openclaw/mrjon-kalit-yangilash.sh
#
# Kalit qiymatlari ekranga, logga va process argv roʻyxatiga chiqarilmaydi.

set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
if [ "$(id -u)" != 0 ]; then
  exec sudo --preserve-env=NEW_CLAUDE_TOKEN,NEW_MRJON_GEMINI_KEY,NEW_MRJON_BOT_TOKEN,NEW_OPENCLAW_SECRET,OISHA_ENV_PATH \
    bash "$HERE/$(basename "$0")"
fi

# Bot papkasiga root emas, faqat `mrjon` yozadi: aks holda bot faylini havolaga almashtirib,
# root qoʻli bilan boshqa faylni ustidan yozdirishi mumkin.
as_bot() { runuser -u mrjon -- "$@"; }
cd /

OC_DIR=/var/lib/mrjon/.openclaw
OC_JSON="${OC_DIR}/openclaw.json"
OISHA_ENV="${OISHA_ENV_PATH:-/home/deploy/oisha-os/.env}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SERVICES_STOPPED=0

restore_stopped_services() {
  if [ "$SERVICES_STOPPED" = "1" ]; then
    sudo systemctl start openclaw-gateway.service 2>/dev/null || true
    sudo systemctl start oisha-watchdog.service 2>/dev/null || true
    SERVICES_STOPPED=0
  fi
}
trap restore_stopped_services EXIT INT TERM

if [ ! -f "$OC_JSON" ] || [ -L "$OC_JSON" ]; then
  echo "[XATO] $OC_JSON topilmadi. Avval deploy/openclaw/isolate.sh ni ishga tushiring." >&2
  exit 1
fi

if [ -z "${NEW_CLAUDE_TOKEN:-}" ] && [ -z "${NEW_MRJON_GEMINI_KEY:-}" ] \
   && [ -z "${NEW_MRJON_BOT_TOKEN:-}" ] && [ -z "${NEW_OPENCLAW_SECRET:-}" ]; then
  echo "[XATO] Yangilanadigan kalit berilmadi." >&2
  echo "Kamida bittasini uzating: NEW_CLAUDE_TOKEN, NEW_MRJON_GEMINI_KEY, NEW_MRJON_BOT_TOKEN, NEW_OPENCLAW_SECRET" >&2
  exit 1
fi

umask 077
as_bot cp -a "$OC_JSON" "${OC_JSON}.bak-${STAMP}"

# Qiymat argv orqali emas, faqat shu child process muhiti (UPSERT_VAL) orqali uzatiladi
upsert_env() {
  local file="$1" key="$2" val="$3"
  chmod 600 "$file"
  UPSERT_VAL="$val" python3 - "$file" "$key" <<'PY'
import os, pathlib, sys
path = pathlib.Path(sys.argv[1])
key = sys.argv[2]
val = os.environ["UPSERT_VAL"]
lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
out, found = [], False
for ln in lines:
    if ln.strip().startswith(f"{key}="):
        out.append(f"{key}={val}")
        found = True
    else:
        out.append(ln)
if not found:
    out.append(f"{key}={val}")
path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
}

# 1. JSON ichidagi kalitlarni yangilash (qiymat chiqarilmaydi)
as_bot python3 - "$OC_JSON" <<'PY'
import json, os, pathlib, sys
cfg_path = pathlib.Path(sys.argv[1])
data = json.loads(cfg_path.read_text(encoding="utf-8"))

gemini_key = os.environ.get("NEW_MRJON_GEMINI_KEY", "").strip()
bot_token = os.environ.get("NEW_MRJON_BOT_TOKEN", "").strip()
oc_secret = os.environ.get("NEW_OPENCLAW_SECRET", "").strip()

if gemini_key:
    data.setdefault("models", {}).setdefault("providers", {}).setdefault("google", {})["apiKey"] = gemini_key
if bot_token:
    (
        data.setdefault("channels", {})
        .setdefault("telegram", {"enabled": True})
        .setdefault("accounts", {})
        .setdefault("jonclaw", {"enabled": True})
    )["botToken"] = bot_token
if oc_secret:
    data.setdefault("gateway", {}).setdefault("auth", {"mode": "token"})["token"] = oc_secret

cfg_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY

if [ -n "${NEW_MRJON_GEMINI_KEY:-}" ]; then
  echo "[OK] Mr.Jon GEMINI_API_KEY yangilandi."
fi

if [ -n "${NEW_MRJON_BOT_TOKEN:-}" ]; then
  echo "[OK] Mr.Jon Telegram botToken yangilandi."
fi

OISHA_SECRET_UPDATED=0
if [ -n "${NEW_OPENCLAW_SECRET:-}" ]; then
  if [ -f "$OISHA_ENV" ]; then
    cp -a "$OISHA_ENV" "${OISHA_ENV}.bak-${STAMP}"
    upsert_env "$OISHA_ENV" "OPENCLAW_SECRET" "$NEW_OPENCLAW_SECRET"
    OISHA_SECRET_UPDATED=1
  fi
  echo "[OK] OPENCLAW_SECRET gateway va Oisha .env fayllarida sinxronlandi."
fi

# 2. Claude OAuth tokeni offline paste-token talab qiladi (watchdog vaqtincha toʻxtatiladi)
NEED_RESTART=1
if [ -n "${NEW_CLAUDE_TOKEN:-}" ]; then
  echo "[...] Watchdog va openclaw-gateway vaqtincha toʻxtatilmoqda (offline paste-token)..."
  SERVICES_STOPPED=1
  sudo systemctl stop oisha-watchdog.service 2>/dev/null || true
  sudo systemctl stop openclaw-gateway.service
  PASTE_RC=0
  printf '%s\n' "$NEW_CLAUDE_TOKEN" | bash "$HERE/run-as-mrjon.sh" openclaw models auth paste-token --provider anthropic >/dev/null || PASTE_RC=$?
  restore_stopped_services
  if [ "$PASTE_RC" -ne 0 ]; then
    echo "[XATO] openclaw paste-token muvaffaqiyatsiz tugadi (rc=${PASTE_RC}); servislar qayta yoqildi." >&2
    exit "$PASTE_RC"
  fi
  NEED_RESTART=0
  echo "[OK] Claude OAuth tokeni anthropic profiliga yozildi."
fi

if [ "$NEED_RESTART" = "1" ]; then
  sudo systemctl restart openclaw-gateway.service
fi

# Oisha jarayonida ham yangi OPENCLAW_SECRET kuchga kirishi uchun faol servisni qayta yuklash
if [ "$OISHA_SECRET_UPDATED" = "1" ]; then
  if systemctl list-unit-files --no-legend oisha.service 2>/dev/null | grep -q '^oisha\.service'; then
    OISHA_UNIT="oisha.service"
  else
    OISHA_UNIT="oisha-os.service"
  fi
  if systemctl is-active --quiet "$OISHA_UNIT"; then
    sudo systemctl restart "$OISHA_UNIT"
    echo "[OK] ${OISHA_UNIT} yangi OPENCLAW_SECRET bilan qayta ishga tushirildi."
  fi
fi

sleep 5
STATE="$(systemctl is-active openclaw-gateway.service || true)"
echo "[HOLAT] openclaw-gateway.service: ${STATE}"
[ "$STATE" = "active" ]
