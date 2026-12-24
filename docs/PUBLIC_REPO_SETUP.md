# Running this repository in public

The code can be public. Real identities, client data and the production runner cannot.

## 1. Private configuration

Nothing below is in the repository. Keep each item on the server (mode 600) or in GitHub Secrets.

| What | Where | If it is missing |
|---|---|---|
| Staff names, usernames, work emails, phones, Telegram and amoCRM IDs, internal chat IDs, exclusion lists, watched cards | `data/private_identity.json`, or the path in `OISHA_PRIVATE_IDENTITY_FILE`, or the JSON itself in `OISHA_PRIVATE_IDENTITY_JSON` | IDs match nobody, phones and lists are empty, names and chat IDs stay neutral stand-ins, and the log says which key is unset |
| Group list for post distribution | `data/tarqatish_qoidalari.json`, or the path in `TARQATISH_QOIDALARI_FILE` | Nothing is distributed |
| Client chats where Oisha may write by itself | `data/business_live_chats.json`, or the path in `MRJON_LIVE_CHATS_PATH` | Every chat stays in draft mode |
| Name-check seed (client requests) | `config/name_checks_seed.json` | No seed records are loaded |
| Owner Telegram ID | GitHub secret `OWNER_TELEGRAM_ID` (becomes `OWNER_ID`) | Owner-only actions are unavailable |
| Google Drive account | GitHub secret `GDRIVE_EXPECTED_EMAIL` | Drive onboarding is refused |
| SIP server | `SIP_SERVER_HOST` | Telephony gateway is not configured |
| Everything else | `.env`, documented in `.env.example` | See each setting |

Every identity key and its type is in `config/private_identity.example.json`. The format of the group list is in
`config/tarqatish_qoidalari.example.json`.

### Stand-ins for people and chats

Code, prompts, pages and tests use invented names (`Sigmona`, `Omeganzerin`, ...) and chat IDs (`-1009000001xxx`).
In code they are wrapped: `real_text("Sigmona")`, `real_id(-1009000001001)` from `src/private_identity.py`. Each
`alias.<stand-in>` key in the private file holds the real spelling in lower case (capital and upper-case forms follow
from it) or the chat ID without the `-100` prefix. Prompt files, the CRM page and `config/moizvonki_roster.json` are
converted when they are read.

- New colleague or chat: invent a stand-in, wrap it, add `alias.<stand-in>` to `config/private_identity.example.json`
  and the real value to the private file. The deploy gate refuses a commit whose example has a key the server lacks.
- Settings in `.env` keep real values, for example `CRM_SELLER_PIN_<real slug>`.
- systemd files cannot call `real_text()`. The control repository converts them during deploy.

**An empty exclusion list means nobody is excluded.** Family members and other people who must never receive
automatic messages are protected only when `excluded.names` and `excluded.phones` are filled in. Install
`data/private_identity.json` before starting the service, and check the log for `[PRIVATE_IDENTITY]`.

## 2. Production runner and deploy

The production runner, server secrets, deploy and maintenance workflows live in the private control repository. They
must never be added here: a pull request from a fork runs the workflow files *of that pull request*, so an `if:`
condition does not protect a runner registered in a public repository.

The control repository deploys a commit only if it is on `main` here and `test.yml`, `gitleaks.yml` and
`personal-data-guard.yml` succeeded on its push. Everything merged into `main` therefore reaches the server.

`tests/test_public_repo_workflows.py` checks these rules. Tests that read the server workflows are listed in
`tests/control_repo_tests.list`. They run in the control repository and are skipped here.

## 3. Logs and artifacts are public

Anyone can read the Actions logs of a public repository, and signed-in users can download artifacts. GitHub masks
secrets, not client names or phones. Never print CRM, message or service-journal data in a workflow here.

## 4. Repository settings before going public

- Protect `main`: pull request required, force push blocked, required checks including `personal-data-guard`.
- Default `GITHUB_TOKEN` permission: read-only.
- Enable secret scanning and push protection.
- Rotate every key that was ever committed to the old repository.
- There is no auto-merge workflow: everything merged into `main` reaches the server.

## 5. Personal-data guard

`python scripts/check_personal_data.py` runs on every pull request and blocks real-looking phone numbers, bank cards
and data files (csv, xlsx, pdf, session, db and similar). It prints only the file and line, never the value.

- Test numbers: `+998 90 000 12 34`. Test cards: `8600 0000 0000 0001`.
- Public company numbers: `config/public_phone_allowlist.txt`.
- It also blocks internal chat IDs and staff emails that are not stand-ins.
- With the private file present (`OISHA_PRIVATE_IDENTITY_FILE`), it searches for the real names too. Run it that way
  before pushing: CI has no private file and cannot recognise names or personal Telegram IDs.
