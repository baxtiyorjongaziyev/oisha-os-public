# Oisha OS Deployment Guide

Production runs on the Hetzner VPS (`jon-ai-prod-01`, Ubuntu 24.04). Application code comes from this public repository; release permissions, the production runner, and internal operations live in the private control repository (`baxtiyorjongaziyev/oisha-os`).

> Older Cloud Run/Cloud Build instructions are obsolete and have been replaced by this guide. Files under `deploy/` that mention Cloud Run are historical references only.

## 1. Ownership boundary

| Change | Repository | Verification |
|---|---|---|
| Runtime, handlers, migrations, dependencies, app tests | `oisha-os-public` | Public PR CI + push CI on the exact merge SHA + production readiness |
| Release policy, runner, production environment, private workflows | `oisha-os` (private) | Private workflow tests and `hetzner-deploy.yml` |
| Customer data, real identities, sessions, runtime state | Server storage / external SaaS | Private checks; never commit |

Do not put secrets, client records, real staff names/phones/chat IDs, or internal data in this repository. Read [docs/PUBLIC_REPO_SETUP.md](docs/PUBLIC_REPO_SETUP.md) before creating a public PR.

## 2. Production topology

- **Host**: Hetzner VPS `jon-ai-prod-01`, Ubuntu 24.04, systemd.
- **Runtime directory**: `/home/deploy/oisha-os`, owned by `deploy`.
- **Main unit**: `oisha.service` runs `/home/deploy/oisha-os/venv/bin/python3 src/main.py` as `deploy`.
- **HTTP**: FastAPI listens on `127.0.0.1`/host port `8080`; nginx proxies public traffic. UFW allows inbound only on 22, 80 and 443; SSH password login and password root login are disabled.
- **Companion units**: `oisha-api-private`, `oisha-watchdog`, `mrjon-guard`, `amina-guard`, `openclaw-gateway`, `hermes-gateway`, plus `nginx` and `cloudflared-brain`.
- **Runtime config**: `/home/deploy/oisha-os/.env`, `/home/deploy/.secrets/*.env` / `*.conf`, `/etc/oisha-text-model.conf` (mode 600, root), optional `/etc/oisha-quota-window.conf`. Never store these in Git.
- **State**: `/home/deploy/oisha-os/data/` (SQLite/libSQL database, CRM mirror, sessions, private identity).
- **Backups**: `/home/deploy/oisha-backups/` with subfolders `db`, `crm-mirror`, `leadgen`, `callbacks`, refreshed by `oisha-db-backup.timer`.
- **Boot verification**: `oisha-boot-check.service` writes readiness, unit and disk status to `/var/log/oisha-boot-check.log`.

## 3. Local development and checks

Prerequisites: Python 3.12+, Node.js 20+, pnpm 10+ (or uv/docker as used by the CI jobs).

```bash
# Python environment
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt

# Core checks used by CI
ruff check --select F821,F822,ASYNC210,ASYNC221 --per-file-ignores "src/config.py:F822" src/
bandit -r src/ -ll -x src/services/debug/ --quiet
pytest -q --tb=short --cov=src --cov-report=xml --cov-fail-under=50

# TypeScript workspace checks (where relevant to your change)
pnpm install --frozen-lockfile
pnpm run typecheck
pnpm run lint
pnpm run test
pnpm run build
```

For SalesCoach-only changes: `cd salescoach-ai && pnpm install --frozen-lockfile && pnpm run type-check && pnpm run test && pnpm run build`.

`SKIP_LIVE=1` is set in CI so tests do not call live Telegram/CRM services. Before pushing, run the personal-data check in your normal environment; CI runs it on every PR:

```bash
python scripts/check_personal_data.py
```

When `OISHA_PRIVATE_IDENTITY_FILE` is available locally, run the guard with it so real names are also checked. CI cannot see private identity values.

## 4. Release flow (standard)

1. **Merge through a public PR.** Branch from current `main`; keep changes scoped; ensure tests, gitleaks and personal-data guard pass. Do not force-push or delete `main`.
2. **Confirm push CI on the merge commit.** The release gate requires the push run on public `main` for the exact full merge SHA to have successful `test.yml`, `gitleaks.yml` and `personal-data-guard.yml`. A green PR alone is not sufficient.
3. **Automatic release.** The private workflow `Deploy public code` (`deploy-public-code.yml`) runs on a 15-minute schedule, finds the newest approved public commit, and starts `hetzner-deploy.yml` with that exact `code_sha`.
4. **Verify rollout.** Confirm the deployed SHA, active unit and readiness response:

```bash
# From the configured administrative SSH session
git -C ~/oisha-os rev-parse HEAD
systemctl is-active oisha.service
curl -fsS --max-time 10 http://127.0.0.1:8080/healthz/ -o /dev/null -w '%{http_code}\n'
python3 - <<'PY'
import json
from urllib.error import HTTPError
from urllib.request import urlopen

try:
    response = urlopen("http://127.0.0.1:8080/readyz/", timeout=10)
except HTTPError as error:
    response = error
with response:
    data = json.load(response)
    print(response.status, data.get("status"), data.get("blocking"), data.get("degraded"))
    if response.status != 200 or data.get("ready") is not True or data.get("blocking") != []:
        raise SystemExit(1)
PY
```

A release is complete only when the deployed SHA matches the approved SHA, `oisha.service` is active, `/healthz/` returns 200 and `/readyz/` reports ready with no blocking items. Degraded dependencies are reviewed separately. Check the changed behaviour with a safe read-only operation or isolated test; a green workflow alone is not proof.

## 5. Manual production deploy

Use this only when the scheduled poll is delayed or a controlled retry is needed:

- Open **Actions → Production Deploy (Hetzner VPS)** in the private `oisha-os` repository on `main`.
- Supply:
  - `code_sha`: full 40-character approved public merge SHA;
  - `confirm`: `DEPLOY_PRODUCTION`;
  - `expected_live_sha`: the SHA currently live on the server (prevents overwriting a concurrent release).
- Keep the SHA gate, quarantine and runner restrictions unchanged. Never run unreviewed pull request code on the production runner.
- Before retrying, stop if the target SHA is already live or a deploy is queued/in progress.

Equivalent CLI shape:

```bash
gh workflow run hetzner-deploy.yml -R baxtiyorjongaziyev/oisha-os \
  -f code_sha=<full-public-sha> \
  -f confirm=DEPLOY_PRODUCTION \
  -f expected_live_sha=<current-live-sha>
```

## 6. Configuration and secrets

Nothing sensitive belongs in this repository. On the server:

| Item | Location | Notes |
|---|---|---|
| Application env | `/home/deploy/oisha-os/.env` | mode 600, `deploy:deploy` |
| Private API keys | `/home/deploy/.secrets/*.conf`, `*.env` | mode 600, directory 700 where applicable |
| Claude OAuth/session config | `/home/deploy/.secrets/claude_oauth.env` | mode 600 |
| Model routing | `/etc/oisha-text-model.conf` | mode 600, root; loaded by systemd |
| Optional quota window | `/etc/oisha-quota-window.conf` | create only with mode 600 |
| CRM/Google tokens | `/home/deploy/oisha-os/data/amocrm_token.json`, `credentials.json`, `gdrive_oauth_token.json` | restricted to owner account, mode 600 |
| Private identity | `/home/deploy/oisha-os/data/private_identity.json` (or env path) | never commit or log values |
| Telegram session files | `/home/deploy/oisha-os/data/*.session` | never overwrite during rollback |

The deploy workflow backs up `.env`, session files and OAuth/service-account files before updating code and restores them if the rollout fails. Token/session ownership stays on the server.

## 7. Backups and restore checks

- `oisha-db-backup.timer` refreshes database, CRM mirror, leadgen and callback backups under `/home/deploy/oisha-backups/`.
- Before a disruptive deploy or host maintenance, verify the newest files in each backup folder exist and are recent. A completed timer alone is not proof of a restorable backup.
- Test restores only into an isolated directory/database, never over the live SQLite database or Telegram session.
- Keep at least the latest verified backup set; prune older snapshots only after a newer restore check succeeds.

## 8. Observability and host maintenance

```bash
systemctl status oisha.service
journalctl -u oisha --since "30 minutes ago" --no-pager
systemctl --failed --no-legend --plain
df -h /
journalctl --disk-usage
```

- `oisha-watchdog`, `mrjon-guard` and `amina-guard` supervise the main runtime and companion services; `oisha-boot-check.service` verifies core units, readiness and disk after boot.
- journald is capped by `/etc/systemd/journald.conf.d/10-size.conf` (500M max; current vacuum target 300M). Rotate/clean large logs rather than filling the root disk.
- When `/var/run/reboot-required` exists (kernel/security updates), schedule a reboot in a low-traffic window and check `/var/log/oisha-boot-check.log` afterwards. Keep Node.js major upgrades held until tested.
- SSH: key-only, root password login disabled, UFW deny incoming except 22/80/443. Never weaken these to debug; use an authenticated tunnel or temporary rule with a clear rollback.
- If an old snapshot or untracked media is found in the runtime tree, move it out of `/home/deploy/oisha-os` instead of committing or deleting blindly.

## 9. Rollback and incident handling

- **Code regression**: revert on public `main` with a normal PR and let the same release gate deploy the revert. Do not force-push or bypass checks.
- **Release policy regression**: revert in the private repository through a private PR.
- **Database compatibility**: review migrations before reverting code that touched persistent data. Never overwrite the live database, and never overwrite a Telegram session during a rollback.
- **Failed rollout**: stop retrying the same SHA; check failed workflow steps, `journalctl -u oisha`, `/readyz/` blocking/degraded fields and disk space. Preserve backups and record the last verified SHA and incident time.
- **Health failure triage**: check `systemctl status oisha`, port 8080 listener and watchdog logs; verify `/home/deploy/.secrets` permissions and env files are readable by the unit. Do not print secret values in logs or chat.

## 10. Related documents

- [ARCHITECTURE.md](ARCHITECTURE.md) — components, data flow, security and release architecture
- [docs/PUBLIC_REPO_SETUP.md](docs/PUBLIC_REPO_SETUP.md) — what must stay private and how the public repo is guarded
- [deploy/HETZNER_THREE_BOTS_RECOVERY.md](deploy/HETZNER_THREE_BOTS_RECOVERY.md) — companion bot recovery on the Hetzner host
- `CONTRIBUTING.md` and `SECURITY.md` — contribution and disclosure rules
