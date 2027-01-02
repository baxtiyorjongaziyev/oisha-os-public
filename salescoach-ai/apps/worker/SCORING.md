# Scoring provider failover

Scoring uses the Anthropic SDK and Node fetch for Groq and Gemini. Every response
must pass `LLMScorecardOutputSchema`; failures never become a fabricated score.

The default provider list is `anthropic`. Alternate API keys alone do not activate
fallback or send transcripts to another service. The worker requires at least
one selected provider with both credentials and its required model settings.

## Configuration contract

| Variable | Meaning |
| --- | --- |
| `SALESCOACH_SCORING_PROVIDERS` | Explicit ordered allowlist, for example `anthropic,groq,gemini`. Only these three names are accepted; duplicates are removed. |
| `SALESCOACH_SCORING_TIMEOUT_MS` | Integer from 1 to 60000; default 15000 per provider, including response body decoding. |
| `ANTHROPIC_API_KEY` | Existing Claude API credential. Claude model remains `claude-sonnet-4-6`. |
| `GROQ_API_KEY`, `GROQ_TEXT_MODEL` | Both required for Groq. The model must be explicitly configured and available to that account. |
| `GEMINI_API_KEY`, `FREE_AI_GEMINI_MODEL` | Both required for Gemini's OpenAI-compatible endpoint. |

No key or model is invented when configuration is absent. Missing configurations
are skipped. Ordinary invalid requests stop the chain. Exhausted credits
(Anthropic HTTP 400 credit-balance error), authentication/access failures,
unavailable models (404), timeouts, rate limits, server/network failures and
invalid scorecards advance to the next selected provider.

Each selected provider receives at most one request per `score()` invocation.
SDK retries are disabled. A successful response stops the chain. At the default
timeout, all three providers consume at most about 45 seconds plus local
processing overhead. The outer job queue may retry a failed job independently.

Provider payloads, keys and transcripts are excluded from terminal errors.
Errors contain only fixed provider names and reason codes. Truncated, filtered,
empty and schema-invalid answers are rejected. All providers receive the same
system prompt, transcript, language and duration.

The adapter uses the Groq and Gemini API contracts already present in
`src/services/utils/free_ai_router.py` and `free_ai_helpers.py`, including low
reasoning effort for Groq GPT-OSS. The TypeScript adapter runs independently
of the Python router. The Python router's subscription priority,
ledger, cooldown and budget controls do not apply here. Account limits and
tariffs still apply.

## Verification

From `salescoach-ai/`, after the existing workspace dependencies are installed:

```sh
pnpm --filter @salescoach/worker test
pnpm --filter @salescoach/worker run type-check:scoring
```

The regression suite uses synthetic fixtures and the Anthropic SDK with an
injected fake HTTP transport. Default external fetch is blocked in the tests.
It starts no worker, queue, database, Telegram bot or real provider request.
The existing SalesCoach workspace check runs the worker tests and the scoring
type check through Turbo. The build also loads the compiled scoring module under
Node to verify that the shared schema is available without a TypeScript loader.

## Worker rollout

Build from the SalesCoach workspace with `pnpm run build`. Use the package entry
point `pnpm --filter @salescoach/worker start`. Compiling the shared schema
alongside the worker places the entry point at `dist/apps/worker/src/main.js`.
A supervisor which invokes the old `dist/main.js` directly needs to use the new
path or the start script.

Set the ordered list only on the intended worker after confirming provider and
model access. Startup lists configured provider names without keys. On each
successful score, the worker records the winning provider name. Confirm a
synthetic call completes and the expected provider wins before resuming normal
traffic. Application readiness of the separate Oisha service is insufficient
to establish worker health.

If Claude scored the call, its optional objection analysis remains enabled with
bounded retries and a timeout. After failover the worker runs local objection
patterns only, avoiding a second request to Claude. Live model quality, available
credits and keys are not established by synthetic tests.

To disable alternates, restore `anthropic` or unset the selection variable when
the Claude key and credits are available. If the worker is running on an
alternate alone, restore a known working configuration before restarting.
