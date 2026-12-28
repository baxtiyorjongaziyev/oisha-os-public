#!/usr/bin/env bash
# Mr.Jon (OpenClaw) ni `deploy` hisobidan sudo huquqisiz `mrjon` foydalanuvchisiga koʻchiradi.
#   sudo bash deploy/openclaw/isolate.sh            — koʻchirish yoki unit fayllarini yangilash
#   sudo bash deploy/openclaw/isolate.sh rollback   — oxirgi zaxiradan eski holatga qaytish
# Sirlar ekranga chiqarilmaydi. Eski holat /var/backups/mrjon da faqat root uchun saqlanadi.
set -euo pipefail
umask 077

HERE="$(cd "$(dirname "$0")" && pwd)"
OLD=/home/deploy/.openclaw
HOME_DIR=/var/lib/mrjon
BACKUPS=/var/backups/mrjon
UNITS=/etc/systemd/system
BRIDGE=/opt/oisha-fleet/bridge.py
CODEX=/home/deploy/.local/node_modules

[ "$(id -u)" = 0 ] || { echo "[XATO] sudo bilan ishga tushiring." >&2; exit 1; }

rollback() {
  local from
  from="$(readlink -f "$BACKUPS/latest")"
  [ -d "$from/units" ] || { echo "[XATO] Zaxira topilmadi." >&2; return 1; }
  systemctl stop oisha-watchdog openclaw-gateway || true
  # Yangi papka oʻchirilmaydi, zaxira yoniga suriladi.
  [ ! -e "$HOME_DIR" ] || mv "$HOME_DIR" "$from/mrjon-$(date +%s)"
  if [ -d "$from/openclaw" ] && [ ! -e "$OLD" ]; then mv "$from/openclaw" "$OLD"; fi
  [ ! -d "$UNITS/openclaw-gateway.service.d" ] || rm -r "$UNITS/openclaw-gateway.service.d"
  # Papkaning oʻzi emas, ichidagilar: `units/.` nusxasi /etc/systemd/system ruxsatini 0700 qilib qoʻyadi.
  cp -a "$from"/units/openclaw-gateway.service* "$UNITS/"
  cp -a "$from/bridge.py" "$BRIDGE"
  systemctl daemon-reload
  systemctl restart oisha-roles
  systemctl start openclaw-gateway oisha-watchdog
  echo "[OK] Eski holat qaytarildi: $from"
}

if [ "${1:-}" = rollback ]; then rollback; exit; fi

id mrjon >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir "$HOME_DIR" \
  --shell /usr/sbin/nologin mrjon
[ "$(id -Gn mrjon)" = mrjon ] || { echo "[XATO] mrjon qoʻshimcha guruhda." >&2; exit 1; }
[ -d "$OLD" ] || [ -d "$HOME_DIR/.openclaw" ] || { echo "[XATO] OpenClaw papkasi topilmadi." >&2; exit 1; }

install -d -m 0755 /etc/mrjon
install -m 0644 "$HERE/guard.nft" /etc/mrjon/guard.nft
nft -c -f /etc/mrjon/guard.nft

STAMP="$BACKUPS/$(date -u +%Y%m%dT%H%M%SZ)"
if [ -d "$OLD" ]; then
  [ ! -e "$HOME_DIR/.openclaw" ] || { echo "[XATO] Ikkala papka ham bor: $OLD va $HOME_DIR" >&2; exit 1; }
  install -d -m 0700 "$BACKUPS" "$STAMP" "$STAMP/units"
  cp -a "$UNITS"/openclaw-gateway.service* "$STAMP/units/"
  cp -a "$BRIDGE" "$STAMP/bridge.py"
  ln -sfn "$STAMP" "$BACKUPS/latest"
  install -d -m 0700 "$HOME_DIR" "$HOME_DIR/.openclaw" "$HOME_DIR/.local"
  [ ! -d "$CODEX" ] || cp -a "$CODEX" "$HOME_DIR/.local/"

  trap 'echo "[XATO] Koʻchirish toʻxtadi, eski holat qaytarilmoqda." >&2; trap - ERR; rollback; exit 1' ERR
  systemctl stop oisha-watchdog openclaw-gateway
  # `.env` koʻchirilmaydi: unda Oisha bilan umumiy kalitlar bor. Bot tokeni va Gemini kaliti
  # openclaw.json da, zaxira AI kaliti /etc/oisha-ai/mrjon da (uni systemd oʻqiydi).
  tar -C "$OLD" --exclude='./.env*' --exclude='./tmp' --exclude='*.bak*' --exclude='*.v1' -cf - . \
    | tar -C "$HOME_DIR/.openclaw" -xpf -
  chown -R --no-dereference --from=deploy:deploy mrjon:mrjon "$HOME_DIR"
  chown mrjon:mrjon "$HOME_DIR" "$HOME_DIR/.openclaw" "$HOME_DIR/.local"
  chmod 0700 "$HOME_DIR" "$HOME_DIR/.openclaw"
  # Eski skillar Oisha kalitini soʻraydi: bor boʻlsa, `oisha-role` li yangisi bilan almashtiriladi.
  for skill in workspace/skills/oisha-crm workspace/skills/oisha-web \
               workspace/oisha/skills/oisha-crm workspace/oisha/skills/oisha-web; do
    [ ! -d "$HOME_DIR/.openclaw/$skill" ] || runuser -u mrjon -- tee "$HOME_DIR/.openclaw/$skill/SKILL.md" \
      < "$HERE/workspace/skills/$(basename "$skill")/SKILL.md" >/dev/null
  done
  mv "$OLD" "$STAMP/openclaw"
  rm -f "$UNITS/openclaw-gateway.service.d/env.conf"
fi

install -m 0644 "$HERE/../systemd/mrjon-guard.service" "$HERE/../systemd/openclaw-gateway.service" "$UNITS/"
install -m 0644 "$HERE/../fleet/bridge.py" "$BRIDGE"
systemctl daemon-reload
systemctl enable mrjon-guard openclaw-gateway
systemctl restart mrjon-guard
systemctl restart oisha-roles

if [ -d "$STAMP/openclaw" ]; then
  # Claude kaliti Oishaniki edi: botning yangi nusxasidan oʻchiriladi.
  bash "$HERE/run-as-mrjon.sh" openclaw models auth logout anthropic:manual --yes
fi
systemctl restart openclaw-gateway
systemctl start oisha-watchdog
trap - ERR
echo "[OK] openclaw-gateway endi mrjon foydalanuvchisida."
