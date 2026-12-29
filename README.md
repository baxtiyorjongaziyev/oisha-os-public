# ðŸ‘¸ Oisha OS

<div align="center">

**Autonomous AI Operating System & Business Intelligence Platform for Modern Agencies**

[![CI Build](https://img.shields.io/github/actions/workflow/status/baxtiyorjongaziyev/oisha-os-public/test.yml?branch=main&label=CI%20Build&logo=github&style=for-the-badge)](https://github.com/baxtiyorjongaziyev/oisha-os-public/actions/workflows/test.yml)
[![CodeQL Security](https://img.shields.io/github/actions/workflow/status/baxtiyorjongaziyev/oisha-os-public/codeql.yml?branch=main&label=CodeQL%20Security&logo=github&style=for-the-badge)](https://github.com/baxtiyorjongaziyev/oisha-os-public/actions/workflows/codeql.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg?logo=python&logoColor=white&style=for-the-badge)](https://www.python.org/)
[![Next.js 16](https://img.shields.io/badge/Next.js-16-black?logo=next.js&style=for-the-badge)](https://nextjs.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg?logo=fastapi&logoColor=white&style=for-the-badge)](https://fastapi.tiangolo.com/)
[![Turso](https://img.shields.io/badge/Turso-libSQL-00E599?logo=sqlite&logoColor=black&style=for-the-badge)](https://turso.tech/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=for-the-badge)](LICENSE)

[ðŸŒ Live Platform](https://oisha.jonbranding.uz) â€¢ [ðŸ“– Architecture](ARCHITECTURE.md) â€¢ [ðŸš€ Deployment](DEPLOYMENT.md) â€¢ [ðŸ” Public repo setup](docs/PUBLIC_REPO_SETUP.md) â€¢ [ðŸ¤ Contributing](CONTRIBUTING.md)

</div>

---

## ðŸŒŸ Overview

**Oisha OS** is an enterprise-grade, autonomous multi-agent operating system designed to orchestrate end-to-end agency business operations. It combines conversational intelligence, CRM pipeline automation, financial ledger tracking, voice agents, and real-time sales coaching into a unified platform.

Built with **Python 3.12**, **FastAPI**, **Aiogram 3.x / Telethon**, **FastMCP**, **Turso (libSQL)**, and a **Next.js 16 + NestJS** monorepo workspace.

```mermaid
graph TD
    subgraph Clients["ðŸŒ Client Ingress & Interfaces"]
        TG[Telegram Users / Groups]
        WEB[Next.js 16 Web Dashboard]
        API_IN[Meta / AmoCRM / Voice Webhooks]
    end

    subgraph Gateway["âš¡ Oisha Control Plane & Gateway"]
        FASTAPI[FastAPI API Server & OAuth2]
        MCP[FastMCP Multi-Tool Registry]
        DISPATCH[Aiogram 3.x & Telethon Dual-Head]
    end

    subgraph Agents["ðŸ§  Autonomous Agent Swarm"]
        HISOBCHI["ðŸ’° Hisobchi AI (Finance & Cashflow)"]
        FROG["ðŸ¸ FrogAgent (Priority Enforcer)"]
        COACH["ðŸŽ¯ SalesCoach AI (Call Scoring & Whisper ASR)"]
        VOICE["ðŸŽ™ Voice AI Agents (Vapi & Meta Graph)"]
        NEGOTIATE["ðŸ¤ NegotiationEngine (Hunter-Setter-Farmer)"]
    end

    subgraph Data["ðŸ’¾ Storage & Integrations"]
        TURSO[(Turso libSQL Database)]
        AMO[AmoCRM v4 REST API]
        AIRTABLE[Airtable Sync Engine]
        GSHEETS[Google Sheets Cashflow Ledger]
    end

    TG --> DISPATCH
    WEB --> FASTAPI
    API_IN --> FASTAPI

    FASTAPI --> MCP
    DISPATCH --> Agents
    FASTAPI --> Agents

    Agents --> TURSO
    Agents --> AMO
    Agents --> AIRTABLE
    Agents --> GSHEETS
```

---

## ðŸš€ Core Capabilities

### 1. ðŸ§  Autonomous Multi-Agent Swarm
* **ðŸ’° Hisobchi AI (Financial Controller)**: Real-time SMS & card receipt parsing, voice transaction extraction, double-entry cashflow categorization, debt tracking, and bidirectional Google Sheets synchronization.
* **ðŸ¸ FrogAgent (Daily Priority Enforcer)**: Analyzes deal pipeline margins and ROI to identify daily "Frog" tasks, delivering 09:00 AM Telegram operational briefings.
* **ðŸŽ¯ NegotiationEngine**: Surgical mission generator for account managers following the *Hunter-Setter-Farmer* methodology.
* **ðŸŽ™ Voice & Call Intelligence**: Automated voice intake, Whisper ASR speech-to-text, and conversational sentiment scoring.

### 2. ðŸ“Š CRM & Revenue Intelligence (AmoCRM v4)
* **DeepSales Lead Intelligence**: Automated phone normalization, buyer persona enrichment, lead scoring, and automated task scheduling.
* **Metasell Conversation Engine**: Automatic transcript generation, key insight extraction, objection detection, and automatic CRM note synchronization.
* **Reportagram Analytics**: Real-time sales conversion funnels, stagnant lead alerts, and revenue forecasts.

### 3. âš¡ Telegram Dual-Head Control Plane & FastMCP
* **Safe Two-Head Architecture**: Clean separation between Aiogram 3.x (stateless bot webhooks & admin commands) and Telethon (dedicated server-side userbot worker on the Hetzner host).
* **FastMCP Tool Registry**: 12 integrated MCP tools exposing Telegram history, AmoCRM pipeline mutations, Airtable project lookups, and Instagram Graph APIs with **Owner Approval Gates**.

### 4. ðŸ’¼ SalesCoach AI Workspace (`salescoach-ai/`)
* **Full-Stack Monorepo**: Next.js 16 App Router web dashboard, NestJS REST API, BullMQ background audio processing queues, and PostgreSQL/Prisma persistence.
* **Interactive Coaching Player**: Synchronized audio playback with speaker diarization, automated scorecard evaluation, and sharable feedback URLs.

---

## ðŸ— Repository Structure

```
oisha-os/
â”œâ”€â”€ apps/                         # Monorepo Web Applications
â”‚   â”œâ”€â”€ web/                      # Next.js 16 Tailwind Frontend
â”‚   â”œâ”€â”€ api/                      # NestJS REST & WebSocket API
â”‚   â”œâ”€â”€ worker/                   # BullMQ Transcription & Scoring Worker
â”‚   â””â”€â”€ whatsapp-gateway/         # Baileys WhatsApp Bridge
â”œâ”€â”€ src/                          # Core Python Engine
â”‚   â”œâ”€â”€ api/                      # FastAPI Routers (Health, OAuth2, CRM, Finance)
â”‚   â”œâ”€â”€ handlers/                 # Telegram & Ingress Message Handlers
â”‚   â”œâ”€â”€ schedulers/               # Background Cron Jobs & Autonomous Enforcers
â”‚   â”œâ”€â”€ services/
â”‚   â”‚   â”œâ”€â”€ core/                 # Agent Implementations (Hisobchi, Frog, Voice)
â”‚   â”‚   â””â”€â”€ ai/                   # LLM Routing, Whisper ASR, Gemini Vision
â”‚   â”œâ”€â”€ db/                       # Turso / libSQL Repositories & Migrations
â”‚   â”œâ”€â”€ boot.py                   # Runtime Orchestrator & Lifecycle Manager
â”‚   â””â”€â”€ settings.py               # Pydantic Settings & Environment Validation
â”œâ”€â”€ packages/                     # Shared TypeScript Packages
â”‚   â”œâ”€â”€ shared-types/             # Zod Schemas & Domain Interfaces
â”‚   â”œâ”€â”€ ui/                       # Reusable React Component Primitives
â”‚   â””â”€â”€ config/                   # Shared TypeScript / Tooling Configs
â”œâ”€â”€ scripts/                      # Operational Scripts, MCP Servers & Utilities
â”œâ”€â”€ docs/                         # Agent standards & public repo setup
â””â”€â”€ tests/                        # Comprehensive Pytest suite (3,900+ tests)
```

---

## âš¡ Quick Start

### Prerequisites
- **Python 3.12+**
- **Node.js 20+** & **pnpm 10+**
- **Docker & Docker Compose** (Optional, for full stack services)

### 1. Clone & Configure Environment

```bash
# Clone the repository
git clone https://github.com/baxtiyorjongaziyev/oisha-os-public.git
cd oisha-os-public

# Copy environment template
cp .env.example .env
```

### 2. Python Backend Setup

```bash
# Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install Python dependencies
pip install -r requirements.txt -r requirements-dev.txt

# Run FastMCP & API Server
python -m src.api_server
```

### 3. SalesCoach AI Web App Setup

```bash
# Install Monorepo Node dependencies
pnpm install

# Start development servers
pnpm dev
```

---

## ðŸ§ª Testing & Quality Assurance

Oisha OS enforces strict code quality gates, static security analysis, and contract tests before any pull request is merged:

```bash
# 1. Run full unit & integration test suite (3,900+ tests)
python -m pytest -q --tb=short

# 2. Run Bandit SAST Security Linter
bandit -r src/ -ll

# 3. TypeScript Typecheck & Monorepo Linting
pnpm typecheck
pnpm lint
```

---

## ðŸ›¡ Security & Privacy

- **Zero Open Vulnerabilities**: 100% compliant with CodeQL SAST and Dependabot security advisories.
- **Human-in-the-Loop Safeguards**: High-impact mutations (CRM deal updates, financial transfers, broadcast messages) require owner approval via Telegram inline callbacks.
- **Strict Credential Isolation**: Telegram session keys, API tokens, and OAuth credentials remain securely encrypted and never leak to client outputs or logs.
- For vulnerability reports, please consult [SECURITY.md](SECURITY.md).

---

## ðŸ¤ Contributing

We welcome contributions from the open-source community! Please review [CONTRIBUTING.md](CONTRIBUTING.md) for our branch strategies, commit conventions, and pull request workflow.

---

## ðŸ“„ License

This project is licensed under the terms of the [MIT License](LICENSE).

<div align="center">
Built with â¤ï¸ by <a href="https://github.com/baxtiyorjongaziyev">Baxtiyorjon Gaziyev</a> & the Jon Branding Team.
</div>
