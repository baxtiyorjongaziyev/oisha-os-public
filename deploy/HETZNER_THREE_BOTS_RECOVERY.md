# Hetzner VPS — Uchta Bot (Oisha, Mr.Jon, Amina) Tiklash Qoʻllanmasi

Ushbu hujjat Hetzner VPS (`Ubuntu 24.04`, `jon-ai-prod-01`) oʻchib qolganda yoki yangi serverga koʻchirilganda uchala AI agentni repodagi tayyor konfiguratsiyalardan toʻliq tiklash tartibini belgilaydi. Sirlar (token va API kalitlar) repoda saqlanmaydi — faqat serverdagi `chmod 600` `.env` fayllariga kiritiladi.

## 1. Umumiy tizim talablari

- OS: `Ubuntu 24.04 LTS` (`2GB` swap bilan)
- Python: `Python 3.12` (`python3.12-venv`)
- Node.js: `Node 24 LTS` (Mr.Jon / OpenClaw `2026.11.3+` uchun)
- Foydalanuvchilar:
  - `deploy` — Oisha (`oisha.service`) va Mr.Jon (`openclaw-gateway.service`)
  - `hermes` — Amina (`hermes-gateway.service`)

## 2. Oisha AI (`@jonairobot` — `oisha.service`)

- Katalog: `/home/deploy/oisha-os`
- Unit va taymerlar:
  - `deploy/oisha.service` (`/home/deploy/oisha-os` ga moslangan)
  - `deploy/systemd/oisha-watchdog.service`
  - `deploy/systemd/oisha-sales-hourly.service` va `.timer`
  - `deploy/systemd/oisha-calls-report.service` va `.timer`
  - `deploy/systemd/oisha-crm-drive-poll.service` va `.timer`
  - `deploy/systemd/oisha-crm-drive-daily.service` va `.timer`
- Tekshiruv: `curl -fsS http://127.0.0.1:8080/readyz/`

## 3. Mr.Jon AI (`@jon_clawbot` — `openclaw-gateway.service`)

Repodagi fayllar:
- `deploy/systemd/openclaw-gateway.service` — systemd xizmati (`127.0.0.1:18789`, `User=deploy`)
- `deploy/openclaw/openclaw.hetzner.json` — Hetzner prod shabloni (`anthropic/claude-sonnet-5` asosiy + 3 ta Gemini zaxira)
- `deploy/openclaw/.env.example` — `/home/deploy/.openclaw/.env` shabloni
- `deploy/openclaw/workspace/` — `SOUL.md`, `IDENTITY.md`, `AGENTS.md`, `skills/`
- `deploy/openclaw/mrjon-kalit-yangilash.sh` — kalitlarni xavfsiz yangilash skripti

Tiklash ketma-ketligi (`deploy` foydalanuvchisi):

```bash
npm install -g openclaw@latest
mkdir -p /home/deploy/.openclaw/workspace
cp /home/deploy/oisha-os/deploy/openclaw/openclaw.hetzner.json /home/deploy/.openclaw/openclaw.json
cp /home/deploy/oisha-os/deploy/openclaw/.env.example /home/deploy/.openclaw/.env
chmod 600 /home/deploy/.openclaw/openclaw.json /home/deploy/.openclaw/.env
cp -r /home/deploy/oisha-os/deploy/openclaw/workspace/* /home/deploy/.openclaw/workspace/
sudo install -m 0644 /home/deploy/oisha-os/deploy/systemd/openclaw-gateway.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable openclaw-gateway.service
```

Kalitlarni kiritish va ishga tushirish:

```bash
NEW_MRJON_BOT_TOKEN="..." \
NEW_MRJON_GEMINI_KEY="..." \
NEW_OPENCLAW_SECRET="..." \
NEW_CLAUDE_TOKEN="..." \
bash /home/deploy/oisha-os/deploy/openclaw/mrjon-kalit-yangilash.sh
```

## 4. Amina AI (`@amina_testova` — `hermes-gateway.service`)

Repodagi fayllar:
- `deploy/systemd/hermes-gateway.service` — systemd xizmati (`User=hermes`)
- `deploy/hermes/config.yaml` — Hermes prod konfiguratsiyasi (`claude-sonnet-5` + Gemini/Groq zaxira)
- `deploy/hermes/.env.example` — `/home/hermes/.hermes/.env` shabloni va mention guardlar
- `deploy/hermes/SOUL.md` — Amina shaxsiyati
- `deploy/hermes/setup.sh` — avtomatik tiklash skripti

Tiklash ketma-ketligi:

```bash
sudo bash /home/deploy/oisha-os/deploy/hermes/setup.sh
# /home/hermes/.hermes/.env ichiga TELEGRAM_BOT_TOKEN, CLAUDE_CODE_OAUTH_TOKEN, GEMINI_API_KEY, GROQ_API_KEY kiriting
sudo systemctl restart hermes-gateway.service
```

## 5. Persona va Yadro sinxronizatsiyasi

```bash
python3 /home/deploy/oisha-os/scripts/sync_agents_runtime.py --bot all --no-restart
```
