# Demo video: shot list (about 2½ minutes)

Record the screen with Telegram (desktop app) on one side and a terminal on the other.

## Before you record

- Gemini billing on, or at least 10 free requests left today (the shots below use 7).
- Two Telegram groups with @fieldproof_bot in them: **"Crew North"** (registered with `/register`) and **"Ops"** (`/setops`).
- A second Telegram account (or a colleague) as the field worker makes the "only the claimer can upload" point. Optional.
- Images: `tests/fixtures/plate.jpg`, `meter.jpg`, `form_wrong_serial.jpg`, `form_signed.jpg`, `plate_blurry.jpg`.
- Terminal: `make logs | jq -c '{event, job_code, step, ok, reasons}'` running.
- Delete or `/cancel` any earlier JOB-1042 so the code is free.

## Shots

| # | Time | Do | Say (roughly) |
|---|---|---|---|
| 1 | 0:00 | Show the README architecture diagram. | "Telegram webhook → one Durable Object per group → queue → Gemini. Python on Cloudflare Workers, no servers." |
| 2 | 0:15 | In Crew North: `/newjob JOB-1042 Meter install, 12 Elm St`. Pick **Meter installation** on the buttons, then tap **Claim**. | "A dispatcher posts a job and picks its checklist. A worker claims it; nobody else can upload to it now." |
| 3 | 0:30 | Send `plate.jpg`. | "Each photo is read by Gemini into structured fields, then checked by plain Python rules." Point at the "🔎 Checking…" message turning into ✅ SN-88421. |
| 4 | 0:45 | Send `meter.jpg`. | Meter ID and reading extracted. |
| 5 | 0:55 | Send `form_wrong_serial.jpg`. | "This form says SN-88412. The plate said SN-88421. Caught: two digits swapped." |
| 6 | 1:10 | Send `form_signed.jpg`. | "Everything matches, signature and stamp present." Switch to Ops: the album of 3 photos with the summary. |
| 7 | 1:25 | `/newjob JOB-1043`, claim it, send `plate_blurry.jpg` 3 times. | "After three failures the worker isn't stuck: it goes to a person." Show the review card in Ops (photo + reasons), tap **Approve**: Crew North is told step 1 was approved and asked for step 2. |
| 8 | 1:55 | Terminal: `make smoke URL=https://fieldproof.risekab.workers.dev`. | "Ten copies of the same Telegram update at once: processed exactly once. That's the no-double-post guarantee." |
| 9 | 2:10 | Browser or curl: `/admin/jobs/<chat_id>/JOB-1042`. | "Every job has a full audit trail, and every log line is JSON." |
| 10 | 2:20 | `make test` (126 passed). | "Tested, one-command deploy, runbook in the README." |

Tip: shot 7 is quicker with the fake verifier (`VERIFIER=fake`, caption `nosign`), but the real thing is more convincing.
