# FieldProof

A Telegram bot that walks field workers through a job's photo checklist, verifies each photo with a vision LLM, cross-checks numbers across photos, and sends verified jobs to an ops chat. Anything it can't verify goes to a person, never into a black hole.

Runs on **Cloudflare Python Workers + Durable Objects + Queues + D1**, with **Gemini 3.1 Flash Lite** for vision. Built for 50–80 groups; there are no servers to manage.

- Live bot: [@fieldproof_bot](https://t.me/fieldproof_bot) · Health: `https://fieldproof.risekab.workers.dev/health`
- Design and decisions: [`plan.md`](plan.md) · Platform findings: [`PHASE0.md`](PHASE0.md) · For coding agents: [`AGENTS.md`](AGENTS.md)

## What a job looks like

```
Manager:  /newjob JOB-1042 Meter install, 12 Elm St      → job card with [Claim]
Worker:   taps Claim                                     → "Step 1/3: send the serial plate"
Worker:   📷 plate      → 🔎 Checking… → ✅ SN-88421     → "Step 2/3: the meter"
Worker:   📷 meter      → ✅ MTR-55310, reading 04521.7  → "Step 3/3: the signed completion form"
Worker:   📷 form       → checks job no., serial and meter id match steps 1–2, plus signature + stamp
                        → 🎉 verified → ops chat gets one album (3 photos + summary)
```

Failures explain themselves ("The serial number here (SN-88412) doesn't match the serial plate (SN-88421)"). After 3 failed tries, or if Gemini is down or over quota, the job goes to the ops chat with **✅ Approve / ❌ Reject** buttons.

## Architecture

```
                 ┌──────────────── Cloudflare ─────────────────────────────────────────┐
Telegram ──POST──▶ Worker  /telegram/webhook                                           │
  (secret header) │   │  verify secret, parse update (pure)                            │
                  │   ▼  RPC                                                           │
                  │ GroupDO  (one Durable Object per chat = single writer, no races)   │
                  │   ├─ seen(update_id)      dedup, same transaction as the change    │
                  │   ├─ jobs                 state machine (pure: core/jobs.py)       │
                  │   ├─ outbox               every Telegram send, idempotent keys,    │
                  │   │                       ordered per chat, 429-aware retries      │
                  │   └─ alarm                outbox retries + reminders/auto-release  │
                  │   │ photo                                         ▲ verdict (RPC)  │
                  │   ▼                                               │                │
                  │ Queue fieldproof-verify ──▶ consumer: download photo → Gemini      │
                  │   (retries, DLQ)            (JSON schema) → rules.py cross-checks  │
                  │                                                                    │
                  │ D1: groups, jobs (mirror), events (audit trail), settings          │
                  └────────────────────────────────────────────────────────────────────┘
```

**Why it can't double-post or double-forward**

| Risk | Guard |
|---|---|
| Telegram redelivers an update (timeouts, 500s) | `update_id` is recorded in the GroupDO's SQLite in the same step as the change it causes, so replays are no-ops. Tested with 10 parallel copies of one update. |
| A message is sent twice after a retry | Every send is an outbox row with a unique key derived from the job version; re-adding it is ignored. |
| The worker dies mid-send | The row is marked `unknown` and **not** resent (a missing message beats a duplicate). It shows in `/admin/groups/<id>`. |
| A queue message is delivered twice, or an old check arrives late | Verdicts carry `(step, attempt)`; stale ones are ignored. |
| Two reviewers tap Approve | The second tap gets "no longer waiting for review". |
| Telegram 429 | `retry_after` is honoured; that chat's later messages wait behind it (order kept) while other chats keep flowing. Capped at 18 messages/min per chat. |

### Layout

| Path | What |
|---|---|
| `src/entry.py` | Worker: webhook, queue consumer, `/health`, `/status`, `/admin/*` |
| `src/durable/group_do.py` | Per-chat Durable Object: dedup, routing, jobs, timers, ops chat |
| `src/durable/outbox.py` | Transactional outbox for Telegram sends |
| `src/core/` | Pure logic, no I/O: `commands`, `jobs` (state machine), `rules` (cross-checks), `job_types`, `texts` |
| `src/verify/` | `gemini.py` (prompt, schema, call) and `fake.py` (deterministic, for tests and dev) |
| `src/telegram/` | Update parsing (pure) and Bot API calls |
| `src/infra/`, `src/obs/` | fetch, D1, env helpers; JSON logging |
| `migrations/` | D1 schema |
| `tests/unit/` | 126 tests, incl. real Gemini responses replayed through the rules (`tests/fixtures/gemini/`) |
| `scripts/` | `bootstrap.sh`, `smoke.sh`, `e2e_job.sh`, `set_webhook.py`, fixture tools |

Three job types ship as examples: **Meter installation** (serial plate → meter → signed and stamped form), **Site inspection** (overview → asset tag → signed checklist) and **Repair visit** (before → after → signed job sheet). Every photo is also checked for showing what was asked for, so a photo of the wrong thing is rejected. Adding a job type is data, not code: add an entry to `src/core/job_types.py` (steps, fields with regexes, signature or stamp requirements, cross-checks, aliases).

## Setup

Needs [uv](https://docs.astral.sh/uv/), Node 20+, a Cloudflare account, a bot from @BotFather (with **Group Privacy off**), and a Gemini API key.

```bash
make install
cp .dev.vars.example .dev.vars      # fill in BOT_TOKEN and GEMINI_API_KEY
npx wrangler login
make bootstrap                      # D1 + queues + migrations + deploy + secrets + webhook + smoke test
```

Then in Telegram: add the bot to a work group and send `/register` (as a group admin). Add it to an ops group and send `/setops` there.

`make bootstrap` is idempotent. After the first run, `make deploy` (tests → migrations → deploy) is all you need. CI (`.github/workflows/ci.yml`) runs lint + tests on every PR, and deploys + smoke-tests on `main`.

## Commands

```bash
make test                # unit tests, no Cloudflare needed
make lint                # ruff
make dev                 # local worker on :8787 with the fake verifier (VERIFIER=gemini for real calls)
make e2e                 # 29-step job flow through the webhook, against `make dev` only
make smoke URL=https://… # 9 checks against a deployment: health, auth, secret, dedup storm
make deploy
make logs                # live JSON logs
```

### Bot commands

| Where | Command |
|---|---|
| Work group | `/claim JOB-ID` (or the Claim button), `/newjob [install\|inspection\|repair] [JOB-ID] [title]` (no type → pick with buttons), `/jobs` (`/jobs all` incl. finished), `/release`, `/cancel JOB-ID`, `/reset JOB-ID` (admins), `/register`, `/unregister`, `/status`, `/ping`, `/help` |
| Ops group | `/setops` once; after that, Approve/Reject buttons on review cards |

### Configuration (`wrangler.toml` `[vars]`)

| Var | Default | |
|---|---|---|
| `GEMINI_MODEL` | `gemini-3.1-flash-lite` | any Gemini vision model |
| `VERIFIER` | `gemini` | `fake` for demos without API calls |
| `REMIND_AFTER_MIN` / `UNCLAIM_AFTER_MIN` | 120 / 480 | idle claimed job: reminder, then back to open |
| `VERIFY_TIMEOUT_MIN` | 10 | a check that never returns goes to review |
| `BOT_ADMIN_IDS` | | Telegram user ids with admin rights in every group |
| `OPS_CHAT_ID` | | overrides `/setops` |

Secrets (`wrangler secret put`): `BOT_TOKEN`, `WEBHOOK_SECRET`, `GEMINI_API_KEY`, `ADMIN_TOKEN`.

## Operations

Endpoints (all except `/health` need `Authorization: Bearer $ADMIN_TOKEN`):

- `GET /health`: liveness + D1 check + version
- `GET /status`: groups, jobs by status, events in the last 24 h
- `GET /admin/events?chat_id=&event=&limit=`: audit log
- `GET /admin/groups/<chat_id>`: a group's Durable Object state (updates seen, jobs, outbox)
- `GET /admin/jobs/<chat_id>/<JOB-ID>`: a job's live state + full audit trail
- `POST /admin/jobs/<chat_id>/<JOB-ID>/notify-ops`: re-post a job's review or verified card to ops

Every log line is one JSON object (`event`, `chat_id`, `job_code`, …) in Workers Logs; `make logs` tails them.

### Runbook

| Symptom | Look at | Fix |
|---|---|---|
| Bot silent in one group | `/admin/groups/<id>`: is it `registered`? any `outbox.failed`? | `/register`; check the bot is still a member |
| Bot silent everywhere | `/health`; Telegram `getWebhookInfo` (`last_error_message`) | `make webhook URL=…` |
| Every photo goes to review with "automatic check unavailable" | logs: `verify_retry` / `verify_gave_up` | Gemini quota or outage. A 429 "per day" means the free tier is used up: enable billing or wait. Work continues through ops review meanwhile. |
| Ops chat gets nothing | logs: `ops_not_configured` | `/setops` in the ops group, then `notify-ops` for jobs that were already escalated |
| Job stuck | `/admin/jobs/<chat>/<JOB>` | `/reset JOB-ID` in the group |
| `outbox.unknown` > 0 | rows interrupted mid-send | informational: Telegram may or may not have shown that one message |

### Limits and cost

Measured CPU per invocation (live, 2026-12-18): webhook median 8 ms (p90 21), GroupDO 14 ms (p90 38), photo check 31 ms (p90 72). The Workers **free plan** caps CPU at 10 ms per invocation, so production should run on **Workers Paid ($5/month)**, which covers 50–80 groups many times over. Gemini 3.1 Flash Lite costs well under $0.001 per photo.
