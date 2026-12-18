# AGENTS.md

Notes for coding agents (and humans) changing this repo. Read `README.md` first for what the bot does.

## Ground rules

- **`src/core/` is pure.** No I/O, no `workers`/`js` imports, no clocks. Transitions in `core/jobs.py` take a `Job` and return `(new_job, effects)`; side effects are data (`message`, `card`, `verify`, `ops`, `event`). New behaviour starts here, with unit tests.
- **The GroupDO applies effects synchronously.** `GroupDO._apply()` saves the job and writes outbox rows with no `await` in between, so a state change and its messages commit together. Don't add awaits inside `_apply`.
- **Every Telegram send goes through the outbox** (`self._send`, `self.outbox.add`). Direct `api.call` is only for reads (`getChatMember`, `getFile`). Outbox keys must be deterministic for a given transition (`{code}:v{version}:{i}`), or replays will double-post.
- **Prefer missing over duplicate.** Interrupted sends become `unknown`, not retried.
- **RPC between Worker and DO passes JSON strings**, not dicts (Pyodide proxies are unreliable across the boundary).
- **Stale inputs are rejected, not applied.** Anything async (verdicts, review taps) carries enough identity (`step`, `attempt`, job status) for the transition to raise `jobs.Rejected`.
- User-facing text lives in `core/texts.py` or in the transition that produces it. Keep it short, plain, and specific about what to do next.

## Commands

```bash
make test     # must pass
make lint     # must pass (ruff check + format --check); `make fmt` fixes most of it
make dev      # local worker, fake verifier; then `make smoke` and `make e2e` in another shell
```

`make e2e` (29 checks) exercises the whole job flow through the real webhook, DO, queue and outbox with the fake verifier. Run it after touching `group_do.py`, `outbox.py`, `entry.py` or `jobs.py`.

## Where things go

| Change | Files |
|---|---|
| New job type or step | `core/job_types.py` (data only: give it `short` + `aliases` for `/newjob`); add a `FIELD_LABELS` entry for new fields, and `fake.expected_fields` so the fake verifier can pass it |
| New validation rule | `core/rules.py` + `tests/unit/test_rules.py` |
| New command | `core/commands.py` (route) → `GroupDO._do_<action>` → `texts.py` → `scripts/set_webhook.py` (command menu) |
| New job state or transition | `core/jobs.py` + `tests/unit/test_jobs.py`; update `render_card` / `_STATUS` |
| Gemini prompt or schema | `verify/gemini.py`; then re-record with `uv run python scripts/record_gemini.py` and check `test_recorded_gemini.py` still passes |
| D1 schema | new file in `migrations/NNNN_*.sql` (never edit applied ones); `make migrate-local` |
| DO SQLite schema | `CREATE TABLE IF NOT EXISTS` in `GroupDO.__init__`; add columns with a guarded `ALTER` |

## Runtime gotchas (Cloudflare Python Workers)

- Queue handler signature is `queue(self, batch, env=None, ctx=None)`.
- `ctx.storage.sql.exec` is synchronous; `setAlarm` is async. One alarm per DO: `_schedule()` sets it to the earliest of outbox retry and job timers.
- Removing a cron requires `[triggers] crons = []`, not deleting the section.
- Free plan CPU limit (10 ms) is exceeded routinely; production needs Workers Paid.
- Never print or commit `.dev.vars`. Secrets are uploaded with `wrangler secret`.
