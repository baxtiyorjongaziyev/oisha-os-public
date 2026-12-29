# Oisha OS Architecture

This document describes the production architecture of Oisha OS: the public source repository, the private release control plane, the Hetzner runtime, and the data/security boundaries between them.

## 1. System at a glance

```mermaid
flowchart TD
    subgraph Interfaces["Ingress and interfaces"]
        TG["Telegram bot and userbot chats"]
        WEB["Web dashboard and admin UI"]
        HOOKS["Meta, amoCRM, telephony and other webhooks"]
    end

    subgraph Public["Public source: oisha-os-public"]
        CI["PR and main CI gates: tests, gitleaks, personal-data guard, CodeQL"]
        CODE["Runtime code: Python engine + TypeScript workspaces"]
    end

    subgraph Control["Private control plane: oisha-os"]
        POLL["deploy-public-code: polls main every 15 min"]
        GATE["Release gate: exact merge SHA + green push checks"]
        RUNNER["Self-hosted runner (Hetzner) and deploy workflow"]
    end

    subgraph Host["Hetzner VPS: jon-ai-prod-01"]
        OISHA["oisha.service: Python runtime + FastAPI + schedulers"]
        COMPANION["Companion units: API, watchdogs, Mr.Jon, Amina"]
        EDGE["nginx reverse proxy + Cloudflare Tunnel"]
        DB[("Local SQLite / CRM mirror + session files")]
        BACKUP[("Daily backups: db, crm-mirror, leadgen, callbacks")]
    end

    subgraph External["External systems"]
        AMO["amoCRM"]
        AIR["Airtable / Google Sheets / Drive"]
        AI["Configured AI providers"]
        SANITY["Publishing endpoints"]
    end

    CODE --> CI
    CI --> POLL
    POLL --> GATE --> RUNNER --> OISHA
    TG --> OISHA
    WEB --> EDGE --> OISHA
    HOOKS --> EDGE --> OISHA
    OISHA --> DB
    OISHA --> AMO
    OISHA --> AIR
    OISHA --> AI
    OISHA --> SANITY
    OISHA --> BACKUP
    OISHA <--> COMPANION
```

The public repository contains application code, configuration examples, tests, and public operational documentation. Production secrets, real identities, session files, and release permissions stay on the server or in the private control repository.

## 2. Repository map

| Path | Role |
|---|---|
| `src/` | Main Python runtime: Telegram userbot and bot, HTTP API, handlers, agents, schedulers, integrations, and persistence adapters |
| `src/entrypoint/` | Startup facade, runtime assembly, message event pipeline, daemon tasks |
| `src/handlers/`, `src/commands/`, `src/controllers/` | Inbound message, command, callback, and workflow handlers |
| `src/agents/` | Orchestrator, persona router, negotiation engine, specialised agents and shared tools |
| `src/services/core/` | Domain services and external integrations: CRM, finance, Telegram/Instagram, calls, knowledge, marketing, sales quality, MCP adapters |
| `src/schedulers/`, `src/workers/` | In-process background loops and worker entry points |
| `src/api/`, `src/api_server.py` | FastAPI application, health/readiness routes, dashboards, webhooks, OAuth and admin routes |
| `src/db/`, `src/database.py` | SQLite/libSQL adapters, repositories, migrations and pools |
| `src/mcp_server.py`, `src/telegram_mcp_server.py` | MCP tools and the Telegram MCP gateway |
| `apps/`, `packages/` | Root pnpm workspace: `@salescoach/api`, `@salescoach/web`, `@salescoach/worker`, WhatsApp gateway, widgets, shared types/config/UI |
| `salescoach-ai/` | Self-contained pnpm + Turborepo workspace for the SalesCoach product (api, bot, web, worker, packages) |
| `marketing-os/` | Marketing frontend (pnpm) and FastAPI backend |
| `deploy/` | systemd units, nginx templates, companion-bot recovery guides, setup scripts; older Cloud Run files are kept for reference only |
| `scripts/`, `ops/` | Maintenance, CI helpers and operational utilities |
| `tests/` | Python test suite (3,900+ test functions in 800+ test files) |
| `docs/` | Public setup, agent conventions and deployment notes |

`src/private_identity.py` replaces real people and chat IDs with invented stand-ins in code, tests, prompts and logs. Real values come from a private file or environment variables that are not committed.

## 3. Oisha runtime

### 3.1 Process model

Production runs `oisha.service` as the unprivileged `deploy` user from `/home/deploy/oisha-os`:

```text
python3 src/main.py
â”œâ”€â”€ Telethon userbot client (Telegram user session)
â”œâ”€â”€ Aiogram bot / admin interfaces
â”œâ”€â”€ FastAPI HTTP server on port 8080 (health, webhooks, dashboards, APIs)
â”œâ”€â”€ in-process schedulers and background monitors
â””â”€â”€ shared SQLite / libSQL state and CRM mirror
```

The HTTP server binds to port 8080 on the host. External access is not direct: UFW allows only SSH, HTTP and HTTPS, and nginx terminates public traffic. `/healthz/` is a liveness probe and stays 200 while the process can answer; `/readyz/` checks blocking dependencies and returns a JSON readiness report. A watchdog probes `/healthz/` and restarts the service if it stops responding.

### 3.2 Request and message flow

1. **Ingress**: Telegram userbot events, bot updates, CRM webhooks, telephony callbacks, Meta/Instagram events, or dashboard/API requests.
2. **Normalisation**: `src/entrypoint/` and `src/handlers/` turn raw events into typed messages and callbacks.
3. **Policy and context**: exclusion rules, privacy filters, auto-reply gates, identity stand-ins, conversation history and runtime context are applied.
4. **Reasoning**: `src/agents/` routes work to the appropriate agent/persona, using the configured AI providers and tools. High-impact actions pass through approval gates.
5. **Execution**: domain services update amoCRM, Airtable, Google Sheets/Drive/Calendar, internal SQLite state, publishing destinations and notifications.
6. **Feedback**: Telegram replies/callbacks, CRM notes/tasks, dashboard state, structured logs and journal records.

Schedulers perform recurring work independently of incoming messages: daily priority briefings, finance/receipt checks, CRM mirror sync, call analysis, follow-ups, reporting, and health/watchdog loops. They use the same services, persistence and approval rules as interactive handlers.

### 3.3 AI layer

Model providers are configuration, not hard-coded business logic. Environment variables select primary and fallback providers and models (for example Gemini, Groq, Cloudflare AI, Ollama, Claude, OpenAI, OpenRouter, Cerebras and others documented in `.env.example`). Provider keys live only on the server. The production systemd unit loads `/etc/oisha-text-model.conf` (mode 600, root-owned) as an extra environment file so model routing can be changed without editing the service unit.

### 3.4 Integrations

| Area | Integration |
|---|---|
| Messaging | Telegram bot API, Telethon userbot, Telegram MCP tools, WhatsApp gateway app, Instagram/Meta flows |
| CRM and sales | amoCRM v4 (leads, contacts, pipelines, tasks, notes, webhooks), sales quality and call analysis |
| Finance and reporting | Airtable, Google Sheets/Drive/Calendar, receipt parsing, cashflow and project reports |
| Voice and telephony | Call ingestion, transcription/analysis, callback widgets, telephony webhooks |
| Publishing | Site/blog and social publishing through dedicated services; external endpoints require configured credentials |

## 4. Data architecture

- **Primary operational state** lives under `/home/deploy/oisha-os/data/` on the server (SQLite database, CRM mirror, session files and caches). The repository's `data/` directory contains only public examples or is ignored.
- **Private identity data** lives in `data/private_identity.json` (or `OISHA_PRIVATE_IDENTITY_FILE` / `OISHA_PRIVATE_IDENTITY_JSON`). The deploy gate checks that every key in `config/private_identity.example.json` exists on the server.
- **Credentials** are stored in `.env`, `/home/deploy/.secrets/` files, `/etc/oisha-text-model.conf` and session/service-account files with mode `600`, owned by the runtime account or root as appropriate.
- **Backups** run through the `oisha-db-backup.timer` service into `/home/deploy/oisha-backups/` (`db`, `crm-mirror`, `leadgen`, `callbacks`). Backups are verified before disruptive maintenance; restore tests go to an isolated destination.

## 5. Production host topology

| Layer | Implementation |
|---|---|
| Host | Hetzner VPS `jon-ai-prod-01`, Ubuntu 24.04, systemd |
| Edge | nginx reverse proxy; Cloudflare Tunnel for the brain endpoint; UFW denying inbound except 22/80/443 |
| Main service | `oisha.service` (`User=deploy`, `WorkingDirectory=/home/deploy/oisha-os`, `ExecStart=.../venv/bin/python3 src/main.py`) |
| Companion services | `oisha-api-private`, `oisha-watchdog`, `mrjon-guard`, `amina-guard`, `openclaw-gateway`, `hermes-gateway`; companion bot recovery is documented in `deploy/HETZNER_THREE_BOTS_RECOVERY.md` |
| Access | SSH key-only; root login with password disabled; password authentication disabled |
| Logging | systemd journal with a disk cap, plus `/var/log/oisha-boot-check.log` from the post-boot check |
| Maintenance | `oisha-boot-check.service` verifies readiness and core units after boot; scheduled kernel/security reboots are performed in a low-traffic window |

## 6. Delivery and release architecture

### 6.1 Public change path

1. Branch from public `main`.
2. Run local checks (see `DEPLOYMENT.md` and `docs/PUBLIC_REPO_SETUP.md`).
3. Open a pull request. CI runs tests, Ruff, Bandit, TypeScript/SalesCoach checks, CodeQL, gitleaks, personal-data guard, and import-time crash guard.
4. On merge, push CI runs again on the exact merge commit. Branch protection on `main` blocks force-push/deletion and requires the core checks.

### 6.2 Production release path

Production deployment is owned by the private control repository (`oisha-os`):

- **`deploy-public-code.yml`** runs every 15 minutes on the self-hosted runner. It looks for a newer public `main` commit and starts a deploy only when that commit's own push runs for `test.yml`, `gitleaks.yml`, and `personal-data-guard.yml` are green.
- **`hetzner-deploy.yml`** runs on the self-hosted runner with the `production` environment. A manual run requires an exact public `code_sha`, `confirm=DEPLOY_PRODUCTION`, and the currently deployed `expected_live_sha`.
- The release gate (`scripts/ops/public_code_gate.py`) verifies the exact SHA and check evidence before any runtime code lands. Public PR workflows never run on the production runner.
- The deploy backs up runtime credentials and session files, installs the approved commit, runs install/migration steps, restarts `oisha.service`, and checks readiness. On failure it restores the protected runtime files and reports the failed rollout.

This split exists because a pull request from a fork runs the workflow files from that PR; a production runner must not be reachable from arbitrary pull request code. Only the private repo holds the runner label, production environment and secrets.

## 7. Security model

- **Public/private separation**: public repo = code and public docs only. Real identities, client data, tokens, session strings and internal chat IDs never enter it.
- **Automated guards**: personal-data guard blocks phone numbers/cards/data files and real names when the private identity file is available; gitleaks scans for secrets; CodeQL runs SAST; Dependabot and secret scanning are enabled where the repository plan allows.
- **Approval gates**: high-impact CRM changes, financial actions, broadcast messages and other sensitive operations require owner-approved callbacks or explicit policy checks.
- **Least privilege**: application runs as `deploy`; root-owned secrets are readable only by the unit; SSH is key-only; firewall only exposes 22/80/443.
- **Supply chain**: lockfiles are pinned, security updates are merged through PRs with CI, and Node.js major version upgrades are held until validated.

## 8. Where to change what

| Change | Repository | Verification |
|---|---|---|
| Runtime, handlers, migrations, dependencies, app tests | `oisha-os-public` | PR CI + push CI on merge + deploy readiness |
| Release workflow, runner, secrets policy, internal operations | `oisha-os` (private) | Private workflow tests and controlled deploy |
| Customer records, real identities, runtime state | Server storage / SaaS systems | Private operational checks; never commit |

For setup and release steps, see [DEPLOYMENT.md](DEPLOYMENT.md) and [docs/PUBLIC_REPO_SETUP.md](docs/PUBLIC_REPO_SETUP.md).
