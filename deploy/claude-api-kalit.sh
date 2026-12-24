#!/usr/bin/env bash
# Claude API kalitini Oisha .env fayliga xavfsiz yozadi (serverda ishga tushiriladi).
# Kalit yashirin soʻraladi: ekranga, logga va process argv roʻyxatiga chiqmaydi.
# Yozishdan oldin bitta kichik soʻrov bilan kalit va kredit ishlashi tekshiriladi.
set -euo pipefail
umask 077

ENV_FILE="${OISHA_ENV_PATH:-/home/deploy/oisha-os/.env}"
[ -f "$ENV_FILE" ] || { echo "[XATO] $ENV_FILE topilmadi." >&2; exit 1; }

read -rsp "Claude API kalitini qoʻying va Enter bosing (ekranda koʻrinmaydi): " KEY
echo
KEY="$(printf '%s' "$KEY" | tr -d '[:space:]')"
if [[ ! "$KEY" =~ ^sk-ant-[A-Za-z0-9_-]+$ || "$KEY" =~ ^sk-ant-(oat|admin) ]]; then
  echo "[XATO] Bu API kalitga oʻxshamaydi: u sk-ant-usr yoki sk-ant-api bilan boshlanadi. Hech narsa oʻzgarmadi." >&2
  exit 1
fi

CODE="$(printf 'header = "x-api-key: %s"\n' "$KEY" | curl -sS -o /dev/null -w '%{http_code}' --max-time 30 -K - \
  -H 'anthropic-version: 2023-06-01' -H 'content-type: application/json' \
  -d '{"model":"claude-haiku-5-5","max_tokens":10,"thinking":{"type":"disabled"},"messages":[{"role":"user","content":"ok"}]}' \
  https://api.anthropic.com/v1/messages || true)"
if [ "$CODE" != "200" ]; then
  echo "[XATO] Claude API kalitni qabul qilmadi (HTTP $CODE). Hech narsa oʻzgarmadi." >&2
  exit 1
fi

# Vaqtinchalik fayl orqali almashtiriladi: yozish uzilib qolsa ham .env butun qoladi.
NEW_KEY="$KEY" python3 - "$ENV_FILE" <<'PY'
import os
import pathlib
import shutil
import sys

path = pathlib.Path(sys.argv[1]).resolve()
lines = path.read_text(encoding="utf-8").splitlines()
kept = [line for line in lines if not line.startswith("ANTHROPIC_API_KEY=")]
kept.append("ANTHROPIC_API_KEY=" + os.environ["NEW_KEY"])
tmp = path.with_name(path.name + ".kalit-tmp")
tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
shutil.copymode(path, tmp)
os.replace(tmp, path)
PY
unset KEY

sudo systemctl restart oisha.service
echo "[TAYYOR] Kalit ishladi va saqlandi. Oisha qayta ishga tushdi."
