# FieldProof: Telegram Photo & Document Verification Bot (Portfolio Demo)

A working, deployable demo that matches the Upwork post in `inspo.md`. The goal is to send the client a link to a live bot, a public GitHub repo and a 2-minute video that shows each requirement working, so they hire on proof rather than on promises.

**Stack:** Python Workers · Durable Objects · Cloudflare Queues · D1 · Gemini 3.1 Flash Lite · Wrangler

This is the client's first-choice stack (Cloudflare Workers + Durable Objects), fully serverless, and it runs on free tiers for the demo.

---

## 1. What the client asked for (mapped to deliverables)

| Client requirement | What the demo shows |
|---|---|
| Multi-group webhook bot (50–80 groups) | One Worker serves any number of groups. Groups register with `/register`, and the demo runs in 3 test groups. |
| Cloudflare Workers + Durable Objects | Python Workers + one Durable Object per job + one per group, Queues for async work, D1 for cross-job data |
| Strict dedup: retries never double-post or double-forward | Idempotency at 4 layers (see §5). A test replays the same webhook 10× and asserts one forward. |
| Per-job state machine: claim → photos in sequence → cross-check → signature/stamp | `JobDO` Durable Object owns each job's state (see §4) |
| OCR + Vision LLM verification | Gemini 3.1 Flash Lite extracts fields as structured JSON, Python code cross-checks them, and Gemini gives a signature/stamp verdict |
| Fallback / escape hatch | Retry limit → "Send for manual review" button → ops channel review with Approve/Reject buttons |
| Modular repo, tests, env config, one-command deploy | `make deploy` (wraps `wrangler deploy`), pytest suite, `.dev.vars.example` + Wrangler secrets, GitHub Actions CI |
| Structured JSON logs + health endpoint | Every event is one JSON log line (Workers Logs / `wrangler tail`) plus a row in D1. `/health` and `/status` return JSON. |

---

## 2. Demo scenario (the story in the video)

"Installation crew completes a job" workflow:

1. A dispatcher posts a job in a field group: `/newjob JOB-1042 "Meter install, 12 Elm St"`. The bot posts a job card with a **Claim** button.
2. A field user taps **Claim**. The card updates to "Claimed by @alice", and other users can no longer claim it.
3. The bot asks for the required photos in order:
   1. **Equipment serial plate**: extract the serial number.
   2. **Installed meter showing reading**: extract the meter ID and reading.
   3. **Signed and stamped completion form**: extract the job number, serial and meter ID, and check that a signature and a stamp are present.
4. After each upload the bot replies ✅ or ❌ with a reason, for example "Serial on form (SN-88412) doesn't match plate (SN-88421)".
5. When all checks pass, the bot forwards an album of the verified photos and a summary card to the **central ops channel**.
6. Unhappy path: the user uploads a blurry or unsigned form 3 times. The bot offers **Send for manual review**, the job lands in the ops channel with **Approve / Reject** buttons, and the user is told it's pending.

---

## 3. Architecture

```
Telegram ──webhook──▶ Worker: fetch handler
                        │ check X-Telegram-Bot-Api-Secret-Token
                        │ RPC straight to the chat's Durable Object (no queue hop)
                        ▼
                                  GroupDO (1 per Telegram chat)
                                  ├─ dedup update_id (atomic with processing)
                                  ├─ group config, who has which active job
                                  ├─ outbox + per-chat rate limit
                                  └─ forwards job events to ──▶ JobDO (1 per job)
                                                                ├─ state machine, attempts
                                                                ├─ alarms: reminders, auto-unclaim
                                                                └─ photo received ─▶ Queue: verify
                                                                                        │
                  verify consumer ◀─────────────────────────────────────────────────────┘
                    │ download photo from Telegram by file_id
                    │ Gemini 3.1 Flash Lite (REST, JSON schema)
                    │ rules / cross-checks (pure Python)
                    └─▶ result back to JobDO ─▶ GroupDO outbox ─▶ Telegram / ops channel

D1: groups, jobs index, events (audit)
HTTP: /health  /status  /admin/jobs/{id}  (token-protected)
Cron Trigger: hourly sweep for stuck jobs + cleanup of old dedup rows
```

### Components

| Component | Responsibility |
|---|---|
| **Webhook Worker** (`fetch`) | Validates the secret header and hands the update straight to the chat's `GroupDO` over RPC. Slow work (Gemini) goes through the verify queue, so the webhook still answers in well under a second. Also serves `/health`, `/status` and admin routes. |
| **`GroupDO`** | One per Telegram group. Dedups `update_id` in its own SQLite storage. Holds the group's config, maps each user to their active job, and runs the outbox: the only place that sends to Telegram. Because a Durable Object processes one request at a time, per-group rate limits (Telegram allows ~20 msgs/min per group) are easy to enforce. |
| **`JobDO`** | One per job. Single owner of that job's state, so two retries or two users can never race. Uses its built-in SQLite storage and **alarms** for reminders and timeouts. |
| **Verify consumer** (`queue`) | Downloads the photo, calls Gemini, runs the cross-check rules and reports the verdict to the `JobDO`. Queue retries with backoff handle Gemini 429 and 5xx errors, and a dead-letter queue catches messages that keep failing. |
| **D1** | Data needed across jobs: registered groups, the job index for `/status`, and the audit `events` table. |
| **Cron Trigger** | Safety net: finds jobs stuck in `VERIFYING` and cleans dedup rows older than 7 days. |

### Key design choices
- **Photos are not stored by us.** Telegram keeps the file, so we store the `file_id` and re-use it to forward. Bytes are downloaded only in memory for verification. This means no R2 bucket and less personal data held.
- **Durable Objects replace locks.** Each job and each group has exactly one live instance processing one request at a time, so the double-claim and double-forward races disappear by design.
- **Outbox lives in `GroupDO` storage.** A state change and the message it triggers are written together before anything is sent.
- **Plain HTTP (`fetch`) for Telegram and Gemini**, not SDKs. Python Workers run on Pyodide, and many native packages don't work there. Using HTTP keeps dependencies minimal.
- **`core/` is pure Python** (state machine, rules, normalization, job-type config). It imports nothing from Cloudflare, so it is tested with plain pytest and could move to another platform without changes.

### Vision: Gemini 3.1 Flash Lite

> Switched from 2.5 Flash Lite on 2026-12-18: Google no longer offers 2.5 Flash Lite to new API keys. 3.1 Flash Lite (GA) read all 6 recorded fixtures correctly; 3.5 Flash Lite was also accurate but returned 503 "high demand" on most calls that day. The model is one var (`GEMINI_MODEL`), so it can be changed without a code change.
- Called via the Gemini REST API with **structured output** (`responseMimeType: "application/json"` + a `responseSchema`), so the reply always parses into:
  `{fields: {...}, signature_present, stamp_present, legible, confidence, issues[]}`
- One call per photo handles both OCR and signature/stamp detection. Prompts and schemas live in `config/prompts/` per step type.
- It sits behind a `VisionProvider` interface. The model name is an env var, so a stronger model (Gemini 2.5 Flash/Pro or another vendor) is a config change. This makes a good upsell line: "the demo runs on the cheapest tier, and production can step up".
- **Making a lite model reliable:**
  - Temperature 0.
  - Extracted fields are checked in Python, not trusted: normalize (strip spaces, O↔0, I↔1), regex-validate formats, then compare across photos.
  - Low confidence or `legible=false` counts as a failed attempt, never a pass.
  - Signature and stamp are asked about **separately**, each with a short reason. Anything ambiguous goes to human review.
  - Telegram's largest photo size is always requested, and images under a minimum resolution are rejected before spending a call.
- After max retries (or Gemini quota exhausted) the job goes to `NEEDS_REVIEW` with reason `verifier_unavailable`.

---

## 4. Job state machine

```
OPEN ──claim──▶ CLAIMED ──▶ AWAITING_STEP(n) ──photo──▶ VERIFYING(n)
                                ▲                        │
                                │◀──── fail (<3) ────────┤
                                │                        ├─ fail (≥3) ─▶ NEEDS_REVIEW
                                │                        │                 │ approve / reject
                                └──── pass, n<last ──────┘                 ▼
                                         pass, n=last ─▶ VERIFIED ─▶ FORWARDED
Any state ──/cancel or unclaim (claimer/admin)──▶ OPEN or CANCELLED
Idle > N hours ──JobDO alarm──▶ reminder, then auto-unclaim
```

- Steps come from config per job type (`config/job_types.yaml`): required photos, fields to extract, cross-check rules. A new workflow is added without code changes.
- Only the claimer can upload for a job. Photos from others get a polite reply.
- The state machine is a pure function, `transition(job, event) -> (new_state, effects)`. `JobDO` just loads the state, calls it, saves the result and carries out the effects.

### Escape hatches (so nobody gets stuck)
- **Retry limit** (default 3) → "Send for manual review".
- **Skip with reason** button on non-critical steps (configurable per step).
- **/status** in the group shows the job's current step and what's expected next.
- **/cancel** and admin **/reset JOB-ID**.
- Verifier down, Gemini quota exhausted or a job stuck in `VERIFYING` past its alarm timeout → `NEEDS_REVIEW`. It never fails silently.

---

## 5. Deduplication and idempotency (the client's top concern)

1. **Inbound updates:** the chat's `GroupDO` records each `update_id` in its own SQLite storage before acting on it. A repeat is dropped. If processing hits a retryable error (Telegram 429/5xx), the record is released and the webhook returns 500, so Telegram's redelivery is processed. A non-retryable error is logged and not retried. *(Phase 0 did this in D1 at the webhook, before the handoff. That could lose an update if the handoff failed, so it moved into the DO in Phase 1.)*
2. **Queue delivery** (verify jobs): Cloudflare Queues are at-least-once, so `JobDO` records each verify-message id and ignores repeats.
3. **State transitions:** a step only advances if the job is still in the expected state and step. A replayed "claim" or a second photo for a step that's already passed is a no-op. Durable Objects run one request at a time, so this check can't race.
4. **Outbound:** outbox entries are keyed by `idempotency_key = f"{job_id}:{action}:{step}"`. The sender marks each entry `sending` → `sent` + `telegram_message_id`. Entries left in `sending` after a restart are reconciled. The README states honestly that there is at most one duplicate, only in a crash window narrower than a single HTTP call.
5. **Callback buttons:** `callback_query.id` is deduped the same way, and buttons are edited or removed after use.

**Test:** `test_replay_storm` fires the same update 10× concurrently at the webhook (against `wrangler dev`) and asserts exactly one ops-channel forward.

---

## 6. Observability

- **Structured logs:** one JSON line per event, visible in Workers Logs and `wrangler tail`:
  `{"ts","level","component","event","job_id","chat_id","user_id","update_id","step","attempt","latency_ms","verdict","model","tokens","error"}`
- **`events` table** in D1 mirrors key events for querying: `wrangler d1 execute fieldproof --command "SELECT * FROM events WHERE job_id='JOB-1042'"`.
- `GET /health`: `{"ok":true,"version","commit","d1":"ok"}`
- `GET /status` (token): jobs per state, failures in the last 24h, verifier latency p50/p95, Gemini calls and estimated cost today, groups registered.
- `GET /admin/jobs/{id}` (token): the full timeline of one job, including each Gemini verdict.

---

## 7. Repo layout

```
fieldproof/
├── src/
│   ├── entry.py              # Worker entry: fetch (webhook, health, admin), queue consumers, scheduled
│   ├── durable/
│   │   ├── group_do.py       # GroupDO: dedup, routing, jobs, alarms
│   │   └── outbox.py         # transactional outbox: idempotent, ordered, rate-limited
│   ├── core/                 # pure Python: state machine, rules, normalization, job types
│   ├── telegram/             # thin Bot API client over fetch, update parsing, keyboards
│   ├── verify/               # VisionProvider interface, gemini.py, fake.py (for tests)
│   ├── infra/                # fetch helpers, D1 queries, env access
│   └── obs/                  # JSON logger, health/status
├── config/
│   ├── job_types.yaml
│   └── prompts/              # per-step Gemini prompts + JSON schemas
├── migrations/               # D1 SQL migrations
├── tests/
│   ├── unit/                 # core: state machine, rules, normalization (plain pytest)
│   ├── fixtures/             # sample photos + recorded Gemini JSON responses
│   └── integration/          # against `wrangler dev` with fake Telegram + fake verifier
├── scripts/set_webhook.py
├── wrangler.toml             # DO bindings, queues, D1, cron, vars
├── .dev.vars.example         # BOT_TOKEN, WEBHOOK_SECRET, GEMINI_API_KEY, GEMINI_MODEL, OPS_CHANNEL_ID, ADMIN_TOKEN
├── Makefile                  # make dev / test / migrate / deploy / logs
├── .github/workflows/ci.yml  # ruff + pytest, deploy on main with a Cloudflare API token
├── AGENTS.md                 # notes for the client's AI engineering tools: commands, log fields, runbook
└── README.md                 # 5-minute setup, architecture diagram, runbook
```

---

## 8. Phases

### Phase 0: Platform prototype (do this first)
Prove the Python Workers parts we rely on before building on them:
- Python Worker receives a Telegram webhook and replies.
- A Durable Object in Python stores state and sets an alarm.
- Send to and consume from a Queue.
- D1 insert/select.
- One Gemini call over `fetch` with an image and JSON schema.
- Measure CPU time per request against the free plan's **10 ms CPU limit**. Waiting on Gemini or Telegram doesn't count, but Python cold starts might.
- **Exit criteria:** all of the above works end to end on the free plan. **If it doesn't:** keep `core/` in Python and either use the $5/month Workers Paid plan (higher CPU limits) or write the thin Worker/DO layer in TypeScript. Decide before Phase 1.

### Phase 1: Foundation ✅
- Repo skeleton, `wrangler.toml`, Makefile, D1 migrations (`groups`, `events`).
- Webhook with secret check → `GroupDO` over RPC, with dedup inside the DO.
- JSON logger, `/health`, `/status`, admin endpoints, `/register` `/unregister` `/status` `/ping` `/help` commands, bot added/removed and group-migration handling.
- **Exit criteria:** the bot echoes in a test group, duplicate webhook posts are dropped, and `make deploy` deploys.

### Phase 2: Job workflow and state machine ✅
- Pure state machine in `core/jobs.py`, job types in `core/job_types.py` (Python data, not YAML: no parser in the Worker), pure verdict rules in `core/rules.py`, and full unit tests.
- **Jobs live in the `GroupDO`'s SQLite, not in a separate `JobDO`.** Job state, dedup and the outbox then commit in one synchronous block, and each update costs no extra Durable Object call. That matters for the CPU budget measured in Phase 0. One DO per group easily handles a group's job volume.
- `/newjob`, Claim/Release buttons, `/jobs`, `/release`, `/cancel`, sequential step prompts, claimer-only uploads, 3 attempts then `needs_review`.
- Outbox in `GroupDO` storage: idempotency keys, per-chat ordering and rate limiting, retry with backoff from the DO alarm, and job cards rendered at send time.
- Caption-driven fake verifier (`verify/fake.py`), with `scripts/e2e_job.sh` covering the full flow through the webhook.
- **Exit criteria met:** a full job runs end to end with the fake verifier (16/16 e2e checks).

### Phase 3: Verification with Gemini ✅
- `verify/gemini.py`: REST call with a prompt and JSON schema built from each step's fields and hints (`core/job_types.py`).
- Flow: photo → "🔎 Checking step n/3…" (edited in place with the verdict) → `fieldproof-verify` queue → consumer downloads the photo and calls Gemini → `GroupDO.verdict()` applies `core/rules.py`. Verdicts carry the attempt number, so a late or duplicate result is ignored.
- Retries: Gemini/Telegram 429, 5xx and network errors back off up to 4 tries. Non-retryable errors, the last failed try, and the dead-letter queue all send the job to `needs_review` ("automatic check unavailable"). It never hangs.
- **Finding:** on a blurred photo Flash Lite first *invented* a plausible serial with `legible: true`. Fixed by making the model judge image quality before it reads any fields (`image_quality` → `legible` → `fields` in the schema). It now returns `legible: false` and an empty serial.
- Real responses are recorded in `tests/fixtures/gemini/` (`scripts/record_gemini.py`) and replayed offline in `tests/unit/test_recorded_gemini.py`. Synthetic demo photos come from `scripts/make_fixtures.py`.
- **Exit criteria met:** the demo photos pass, and the blurry, unsigned and wrong-serial photos fail with clear reasons. Quota and download errors go to review.

### Phase 4: Fallbacks, ops channel and admin ✅
- Retry limit → manual review. Approve/Reject buttons in the ops channel. Skip-with-reason, `/status`, `/cancel`, `/reset`.
- Forward the verified album + summary card to the ops channel.
- `JobDO` alarms for reminders and auto-unclaim. Cron Trigger sweep for stuck jobs.
- `/status` and `/admin/jobs/{id}` endpoints.
- **Exit criteria:** no path leaves a user stuck, and every job ends in `FORWARDED`, `CANCELLED` or a reviewed state.

> **Done (as built).** The ops chat is set by sending `/setops` in it (stored in D1; `OPS_CHAT_ID` var overrides). After 3 failed attempts, or when the checker is down or a check times out, the job goes to the ops chat as the photo + reasons with ✅ Approve / ❌ Reject. The ops chat's GroupDO forwards the decision to the source group's DO over RPC, and a double tap is a no-op. A verified job is posted to ops as one album (the accepted photo of each step, with the summary as caption). When Telegram confirms delivery, the job moves to `FORWARDED`. Timers use the GroupDO's single alarm, which also serves outbox retries and is always set to the earliest deadline: a reminder after `REMIND_AFTER_MIN` (default 120), auto-release after `UNCLAIM_AFTER_MIN` (480), and a check stuck in `verifying` for `VERIFY_TIMEOUT_MIN` (10) goes to review. That made the Cron sweep unnecessary, since every job's deadline lives next to its data. `/reset JOB-ID` (admins) reopens a job from any state. Skip-with-reason was dropped: ops Approve covers the same need with an audit trail. Local e2e: 22/22. A live timer test (shortened timers) saw the reminder and auto-release fire on time.

### Phase 5: Hardening and delivery (code done; video and GitHub CI run are yours)
- Replay-storm test, queue redelivery test, Telegram 429 handling test.
- CI: lint + tests on PRs, `wrangler deploy` on main.
- README with architecture diagram and runbook, `AGENTS.md`.
- Record the demo video.
- **Exit criteria:** green CI, a live bot, and the video recorded.

> **Done (as built).** `tests/unit/test_outbox.py` runs the outbox on real SQLite with a scripted fake Telegram. It covers: 429 with `retry_after` (that chat waits in order while other chats keep going), 5xx back-off then give-up, permanent errors unblocking the chat, the per-chat rate cap, idempotent keys, edit coalescing, and no resend after an interrupted send. It found a real bug: rows queued behind a backed-off message pulled the DO alarm to "now", which would have spun the alarm until `retry_after` expired. Fixed in `Outbox._next_due`. The replay storm (10 parallel copies) is in `scripts/smoke.sh`; queue redelivery and late verdicts are covered by the `(step, attempt)` guard tests. CI is in `.github/workflows/ci.yml` (lint + tests on PRs; on `main`: migrate, deploy, live smoke). `make bootstrap` sets up a fresh Cloudflare account in one command. README (architecture, dedup guarantees, runbook, cost) and `AGENTS.md` are written, and `DEMO.md` is the video shot list. 114 unit tests; local smoke 9/9, e2e 22/22, live smoke 9/9.

**Scope guard:** no web dashboard UI in v1. The `/status` JSON plus the ops channel are enough, and a dashboard is a natural upsell for the "ongoing part-time work".

---

## 9. Cost

The demo runs at **$0**: the Cloudflare Workers Free plan plus Gemini's free tier.

Free plan daily limits that matter (check [Cloudflare's pricing page](https://developers.cloudflare.com/workers/platform/pricing/) before quoting them):

| Service | Free per day |
|---|---|
| Workers | 100,000 requests, 10 ms CPU per request |
| Durable Objects (SQLite) | 100,000 requests |
| Queues | 10,000 operations (≈3,300 messages) |
| D1 | 5M rows read, 100k rows written, 5 GB storage |

**Phase 0 measured result:** Python handlers use 9–48 ms of CPU per invocation, which is over the free plan's documented 10 ms. Everything still ran fine for the demo, but production should plan on the paid plan (see `PHASE0.md`). With 50–80 active groups, Queues is the next limit they'd hit. The **$5/month Workers Paid plan** covers it comfortably. Gemini 3.1 Flash Lite costs about $0.0001–0.0002 per photo (~600 input + ~150 output tokens), i.e. cents per hundred photos. Its free tier is small (the 2.5 key hit 20 requests/day), so turn on billing before a live client demo.

---

## 10. What to send the client

- Live bot handle + invite to a demo group so they can try it themselves.
- Public GitHub repo (with CI badge green).
- A 2-minute Loom showing the happy path, a mismatch catch, the unsigned-form fallback to manual review, a replay test proving no double-forward, and `wrangler tail` JSON logs plus `/status`.
- Proposal answer to Question 1 **must start with `wrangler -`** (the post's screening check: Cloudflare's CLI in lowercase followed by a dash).

### Proposal talking points
- "I've already built a working version of this on your preferred stack, Cloudflare Workers + Durable Objects in Python. Here's the bot and the repo."
- Explain dedup in two sentences: each job is owned by a single Durable Object, so races can't happen, and every inbound update and outbound message carries an idempotency key.
- Their 50–80 groups are trivial for this design: one deploy, one Durable Object per group (its jobs live in that DO's SQLite), and it scales automatically.
- It costs $0 to run the demo, and about $5/month plus LLM usage in production. The model can be swapped with one env var.
- Offer v1 at their budget, and list follow-on items as part-time work: dashboard, per-group job types, analytics, multilingual prompts, stronger model.

---

## 11. Risks and open questions

- **Python Workers maturity:** Pyodide means limited packages, slower cold starts and fewer examples. Phase 0 exists to catch this early, and §8 lists the fallback options.
- **10 ms CPU limit on the free plan:** parsing and logic are light, but cold starts need measuring. The paid plan removes the concern if needed.
- **Flash Lite accuracy on signatures/stamps:** it may miss faint stamps or accept a scribble. Mitigate with separate signature and stamp questions, a confidence threshold, and the human review path. Show both a pass and a correct rejection in the video.
- **Gemini free-tier rate limits:** set a low concurrency on the verify queue consumer, retry with backoff on 429, and show the quota state in `/status`.
- **Queue message retention is 24h on the free plan:** fine for a demo, because the dead-letter queue and Cron sweep move anything stuck into review well before that.
- **Privacy:** photo bytes are never stored, only Telegram `file_id`s. Never log image content or tokens.
- **Questions for the client:** What documents and fields exist in reality? Is there one ops channel or one per region? Who can create jobs? Does a job come from an external system (API/webhook) or from a group command?
