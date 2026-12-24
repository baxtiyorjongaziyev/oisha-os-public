# Oisha-OS — CLAUDE.md

## Project Overview

Oisha-OS is an autonomous internal management system ("Surgical COO") for Jon Branding Agency.
It manages AmoCRM leads, Telegram communications, finance ("Hisobchi"), Instagram/Meta messaging,
and team workflows. Comments and docs mix **Uzbek and English** — expected, not noise.

> **Polyglot monorepo:** Python/asyncio automation platform in `src/` (primary), two separate
> TypeScript workspaces (`apps/` + `packages/` at root, and `salescoach-ai/`), plus standalone
> `marketing-os/` (FastAPI + Vite/React). Full directory map, env vars, monorepo tables, Docker stack,
> and AI provider list are kept outside this repository; start with `ARCHITECTURE.md` and `.env.example`.

## Tech Stack (Python core)

- **Runtime:** Python 3.11 (Docker `python:3.11-slim-bookworm`), asyncio
- **Telegram:** Telethon (userbot) + aiogram / python-telegram-bot + Telegram-MCP approval gateway (`mcp`)
- **AI:** Claude (`claude_max` via `CLAUDE_CODE_OAUTH_TOKEN`) primary text LLM, Google Gemini (`gemini-3.8-flash`)
  for vision/audio/calls, and `free_ai_router` failover across free/paid providers
- **Database:** Turso (`TURSO_DATABASE_URL` + `TURSO_AUTH_TOKEN`) or local SQLite `data/bot.db` via `database_pool.py`
  (`settings.DATABASE_URL` does **not** select the local file)
- **Integrations:** AmoCRM v4 (+ Moizvonki), Airtable, Google Workspace, Meta Graph, DocuSign, Apollo, SMS Gateway
- **API:** FastAPI + uvicorn (`src/api_server.py`, health: `GET /healthz`, `GET /readyz`)

## Commands

```bash
# Python tests & pre-flight (see AGENTS.md)
SKIP_LIVE=1 python -m pytest -q --tb=short
pytest --cov=src --cov-report=xml
python -m pytest tests/test_api_server_security.py -v
bandit -r src/ -ll                       # AGENTS.md strict pre-flight scan (CI adds -x src/services/debug/ --quiet)
python scripts/check_uzbek_text.py --staged

# Local run ONLY with non-production Telegram session (default ALLOW_LOCAL_RUN=0 blocks userbot)
ALLOW_LOCAL_RUN=1 python src/main.py

# TypeScript monorepo (use pnpm, never npm) & Docker stack
pnpm run build   # also: dev | lint | test | typecheck | format
make up          # postgres + redis + minio; make python-test
```

## Architecture & Runtime

- **Agent Loop:** `Task → Planner → Executor (tool_adapters) → Verifier → audit log`.
  Return `tool_registry.ToolResult`; route LLMs via `free_ai_router`.
- **Key Subsystems:** `controllers/message_controller.py` (Telegram routing), `src/agents/` (agent fleet),
  `services/core/finance/` (Hisobchi), `services/core/crm/` (AmoCRM engine), `services/core/instagram_agent.py`
  + `api/routes/instagram_routes.py`, `services/core/telegram_mcp/` (approval gateway),
  `services/core/amocrm_mcp/`, `services/core/enterprise_reporter.py`, `services/utils/free_ai_router.py`.
- **Multi-agent Coordination:** Read `AGENTS.md` before large changes (`## Roles`, `## Locks`, `Dead Files`).
  Shared files (`settings.py`, `context.py`, `boot.py`) are coordinator-owned.
- **Primary Production:** **Hetzner VPS (systemd)** owns the single userbot session
  (`oisha.service`, `openclaw-gateway.service`, `hermes-gateway.service`). Older servers
  are decommissioned; Cloud Run (`europe-west3`) is legacy fallback.
  **Never run a local userbot with the prod session** (`AuthKeyDuplicatedError`).
  Runtime mode resolves via `services/core/agent_runtime.py`.
- **Telegram MCP Gateway:** Local ports `127.0.0.1:8765/mcp` (upstream) and `127.0.0.1:8766/mcp` (gateway).
  `TELEGRAM_MCP_SESSION_STRING` must be a dedicated session, never `USERBOT_SESSION_STRING`. Neither port
  may be public; writes require owner Telegram approval (except team-auto text rules in policy).
- **Database:** All writes go through `database_pool.py` — never open raw connections.
- **Monorepo note:** Keep root `apps/` separate from `salescoach-ai/apps/`. Copy `.env.example` → `.env`.

## CI/CD

- `test.yml`: GitHub-hosted `ubuntu-latest` on `main`/PRs (`ruff`, `bandit`, `pytest --cov`, Codecov).
- `hetzner-deploy.yml`: Primary deploy on self-hosted runner `hetzner` (verified via `/readyz`; skips `chore(auto):`).
- Other workflows: `codeql.yml`, `gitleaks.yml`, `oisha-web.yml`, `personal-data-guard.yml`, `mcp-diagnose.yml`,
  plus AmoCRM audits (`amocrm-*.yml`) and greetings. `[skip ci]` or `chore(auto):` skips CI.

## Guardrails & Workflows

- **Public repo:** never commit real phones, Telegram IDs, cards or client files. Staff identities come from
  `src/private_identity.py`; run `python scripts/check_personal_data.py` before pushing. See `docs/PUBLIC_REPO_SETUP.md`.
- **Safety:** `services/core/agent_policy.py` enforces quiet-hours (23:00–07:00 Tashkent) and CRM approvals.
  `services/core/auto_reply_gate.py` defaults to `shadow` (drafts only; private DMs hard-blocked).
  Only `WHITELIST_IDS`/`OWNER_ID` get full actions. Never import `src/services/debug/` in prod.
- **O'zbekcha matn:** Kodda oʻzbekcha matn faqat **ikki tirnoq** ichida (`oʻ`/`gʻ` → `ö`/`ğ` yoki `ʻ`, tutuq → `ʼ`;
  soʻz ichida ASCII `'` taqiqlanadi). Tekshiruv: `python scripts/check_uzbek_text.py --staged` (`.agents/skills/uzbek-text/SKILL.md`).
- **Egasi nomidan yozish:** 🙏 kabi ibodat belgilari va "iltimos" soʻzi taqiqlanadi; xodimga aniq buyruq beriladi,
  bajarmasa sababini yozadi (`AGENTS.md` 16-qoida).
- **Code Mode:** Koʻp bosqichli API/MCP yoki katta JSON tahlilida xom maʼlumotni kontekstga toʻkmang —
  ixcham skript orqali lokal filtrlab yakuniy natijani oling (`.claude/skills/code-mode/SKILL.md`).
- **Kod grafi (Graphify):** Bogʻliqlik/taʼsir savollarida avval asosiy checkoutdagi grafdan foydalaning
  (worktreeʼdan ham ishlaydi); `grep` esa aniq matn uchun:
  `G="$(git rev-parse --path-format=absolute --git-common-dir)/../graphify-out/graph.json"`, keyin
  `graphify affected "fayl.py" --graph "$G"` yoki `graphify explain "funksiya" --graph "$G"`.
  `graphify query` / `GRAPH_REPORT.md` koʻp token oladi — faqat keng arxitektura uchun.
  Graf eskirganda toza `main` checkoutda `graphify update . --force` (0 LLM token) bilan yangilang.
- **Handoff & Harness Loop (MAJBURIY):** Har ish yakunida ichki handoff jurnaliga (repodan tashqarida) yozing.
  Har kod ishi `.agents/skills/harness-loop/SKILL.md` siklidan oʻtadi (`origin/main` → branch → gate → PR →
  AI self-review/CI → avtomatik merge → Hetzner deploy → `/readyz` → handoff); push dan oldin `gh pr view --json state` (`MERGED` boʻlsa yangi branch). Yashil PR owner reviewiga qoldirilmaydi.
- **Operational Skills & Coding Standards:** `docs/agents/code-standards.md` (≤ 400 lines/file, ≤ 60 lines/fn),
  `gemini-3.8-flash` (`2.5-flash` retired). Branch: `feat/<desc>` or `fix/<desc>`.

## VS Code: uch agent

Ish boshida `AGENTS.md` ni oʻqing.
Bir checkoutda bitta implementer yozadi; reviewer va analyst shu fayllarga yozmaydi.
