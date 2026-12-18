# Phase 0: Platform prototype

Goal (from `plan.md` §8): prove that every Cloudflare primitive FieldProof depends on works from **Python Workers** before building on it.

## Results

| Check | Local (`wrangler dev`) | Deployed |
|---|---|---|
| Python Worker serves HTTP (`/health`) | ✅ | ✅ |
| Webhook secret check (`X-Telegram-Bot-Api-Secret-Token`) | ✅ | ✅ |
| D1 insert/select, `INSERT OR IGNORE` dedup via `meta.changes` | ✅ | ✅ |
| Queue send + consume, ack / retry / dead-letter queue | ✅ | ✅ |
| Durable Object (SQLite storage) RPC call from the Worker | ✅ | ✅ |
| Durable Object dedup (same `update_id` twice → second is a no-op) | ✅ | ✅ |
| Durable Object alarm set and fired | ✅ | ✅ |
| Replay storm: same webhook 10× concurrently → processed once | ✅ | ✅ |
| Non-retryable Telegram error (401) dropped, not retried forever | ✅ | ✅ |
| Real Telegram reply in a group | n/a | ✅ |
| Gemini 2.5 Flash Lite: image → structured JSON verdict | ✅ | ✅ |
| CPU time per invocation under the free plan's 10 ms limit | can't measure locally | ⚠️ mostly over (see below), but every invocation succeeded |

Unit tests: 13 passing (`make test`), covering Telegram parsing and Gemini request/response handling.

## What's in the prototype

```
Telegram ─▶ POST /telegram/webhook ─▶ D1 dedup ─▶ Queue ─▶ consumer ─▶ ChatDO (per chat)
                                                              ├─ text  → echo reply
                                                              └─ photo → Gemini verdict reply
ChatDO alarm (20 s after first message) → "⏰ alarm fired" message in the chat
```

- `src/entry.py`: Worker (webhook, queue consumer, cron, `/spike/*` admin probes) + `ChatDO`
- `src/lib/telegram.py`, `src/lib/gemini.py`: pure parsing/formatting plus async calls
- `src/lib/http.py`: `fetch` helpers; `src/lib/log.py`: JSON logs
- `scripts/smoke.sh`: the end-to-end checks above; `scripts/set_webhook.py`: register the webhook with Telegram

Admin probes (need `Authorization: Bearer $ADMIN_TOKEN`): `/spike/d1`, `/spike/queue`, `/spike/events`, `/spike/do?chat=X[&update_id=N]`, `/spike/gemini` (POST image bytes or `?image_url=`).

## Deployed results (2026-12-18)

Live at `https://fieldproof.risekab.workers.dev`, bot **@fieldproof_bot**. Smoke test 9/9 against the deployed Worker. Text echo, photo → Gemini verdict, and the Durable Object alarm message all confirmed in a real Telegram group.

**Gemini on the sample forms** (`tests/fixtures/`): every field read correctly. Signed form: signature ✅ stamp ✅. Unsigned form: both ❌. About 1.6–2.6 s and ~800 tokens per call.

**CPU time per invocation** (from `wrangler tail`, 14 invocations, all outcome `ok`):

| Invocation | CPU time | Wall time |
|---|---|---|
| `/health`, other plain fetches | 2–4 ms | 3–324 ms |
| Webhook (dedup + send to queue) | 9–29 ms | 139–349 ms |
| `ChatDO` RPC (`handle_update`) | 4–16 ms | 33–124 ms |
| `ChatDO` alarm | 19–25 ms | ~300 ms |
| Queue consumer, text reply | 17–22 ms | 0.7–1 s |
| Queue consumer, photo → Gemini → reply | 48 ms | 4 s |

**Verdict:** everything works on the free plan today, and no invocation was killed. But most handlers are over the documented 10 ms CPU limit. Python (Pyodide) overhead is the main cost, and base64-encoding the photo is what pushes the photo path to 48 ms.
- **Demo:** stay on the free plan. Watch `wrangler tail` for any outcome `exceededCpu`.
- **Production:** budget the **$5/month Workers Paid plan**, which has a much higher CPU allowance. Tell the client this up front.
- **Phase 1 to-do:** cut CPU per request where cheap: fewer JSON round-trips, fewer D1 writes per update, and return 200 from the webhook before logging.
- Queue delivery latency on the live service is ~5–6 s (under 1 s locally), so field users wait a few seconds for a reply. Phase 1 option: send the instant "got it" reply from the webhook and keep the queue for the slow Gemini step.

**Decision: Phase 0 passed. Continue to Phase 1 on Python Workers.**

## Re-deploying from scratch (reference)

1. **Keys**
   - Telegram: create a bot with @BotFather. In BotFather → Bot Settings → Group Privacy → **Turn off**, so the bot sees photos in groups.
   - Gemini: create an API key at aistudio.google.com.
   - Put both in `.dev.vars` (the `WEBHOOK_SECRET` and `ADMIN_TOKEN` there are already randomly generated).
2. **Gemini locally first:**
   ```bash
   make dev
   curl -H "Authorization: Bearer $ADMIN_TOKEN" --data-binary @some_form.jpg \
        -H "content-type: image/jpeg" http://localhost:8787/spike/gemini
   ```
3. **Cloudflare resources** (free plan):
   ```bash
   npx wrangler login
   npx wrangler d1 create fieldproof          # paste database_id into wrangler.toml
   npx wrangler queues create fieldproof-updates
   npx wrangler queues create fieldproof-dlq
   make migrate-remote
   for s in BOT_TOKEN WEBHOOK_SECRET GEMINI_API_KEY ADMIN_TOKEN; do uv run pywrangler secret put $s; done
   make deploy
   ```
4. **Wire up Telegram:** `make webhook URL=https://fieldproof.<subdomain>.workers.dev`
5. **Verify:** `make smoke URL=https://fieldproof.<subdomain>.workers.dev`. Then in a test group, send text and a photo of a signed form, and wait for the alarm message.
6. **CPU time:** in the Cloudflare dashboard → Workers → fieldproof → Observability/Metrics, check CPU time per invocation for the webhook, queue consumer and Durable Object. Pay special attention to the first request after deploy (cold start). Record the numbers here.

**Decision rule:** if CPU time stays under 10 ms, continue to Phase 1 on the free plan. If cold starts exceed it, try again on the $5/month Workers Paid plan. If that's still a problem, keep `core/` in Python and move the thin Worker/Durable Object layer to TypeScript.

## Findings so far

- **The Python SDK is solid.** `from workers import fetch, DurableObject, WorkerEntrypoint, Response` works, and D1/Queue/RPC values arrive as Python dicts automatically. No manual `to_js`/`to_py` was needed.
- **Docs gap:** the queue handler is called as `queue(batch, env, ctx)`. The docs example shows only `queue(self, batch)`, which crashes. The Durable Object get-started example is also missing `self` in `fetch`.
- **Durable Object RPC uses JSON strings** for arguments and return values in Phase 0. Plain dicts are probably fine too; this will be revisited in Phase 2.
- **`sql.exec` in Durable Objects is synchronous**, so check-then-insert inside one method is atomic. That makes dedup trivial.
- **Runtime is Pyodide on Python 3.14.** Locally, `wrangler dev` reloads Python changes in a few seconds.
