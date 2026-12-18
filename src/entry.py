"""FieldProof Worker entry point.

  Telegram ──▶ POST /telegram/webhook ──▶ GroupDO (one per chat: dedup, routing, jobs, outbox)
  GroupDO ──photo──▶ Queue fieldproof-verify ──▶ queue() here: download + Gemini ──▶ GroupDO.verdict()

HTTP:
  GET  /health                 public liveness check
  GET  /status                 admin: groups + event counts (Bearer ADMIN_TOKEN)
  GET  /admin/events           admin: recent audit events (?chat_id=&event=&limit=)
  GET  /admin/groups/<chat_id> admin: a group's Durable Object state
  GET  /admin/jobs/<chat_id>/<code>  admin: one job's full state + its audit trail
  POST /admin/jobs/<chat_id>/<code>/notify-ops  admin: (re)post the job's review/verified card to ops
"""

import hmac
import json
from urllib.parse import parse_qs, urlparse

from workers import Response, WorkerEntrypoint

from core import job_types
from durable.group_do import GroupDO  # noqa: F401  (Durable Object classes must be exported here)
from infra import d1
from infra.env import env_get
from obs.log import log
from telegram import api
from telegram.parse import parse_update
from verify import fake, gemini

MAX_VERIFY_TRIES = 4  # then the job goes to manual review instead of waiting forever


def json_response(data, status: int = 200) -> Response:
    return Response.from_json(data, status=status)


def group_stub(env, chat_id):
    return env.GROUP.getByName(str(chat_id))


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        url = urlparse(request.url)
        path = url.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if path == "/telegram/webhook" and request.method == "POST":
                return await self.webhook(request)
            if path == "/health":
                return await self.health()
            if path == "/status" or path.startswith("/admin/"):
                if not self.is_admin(request):
                    return json_response({"error": "unauthorized"}, 401)
                return await self.admin(path, query, str(request.method).upper().split(".")[-1])
            return json_response({"error": "not found"}, 404)
        except Exception as e:
            log("http_error", level="error", path=path, error=repr(e))
            return json_response({"error": "internal"}, 500)

    # ------------------------------------------------------------------ Telegram
    async def webhook(self, request):
        secret = env_get(self.env, "WEBHOOK_SECRET")
        given = request.headers.get("x-telegram-bot-api-secret-token", "")
        if not secret or not hmac.compare_digest(given, secret):
            log("webhook_rejected", level="warn", reason="bad secret")
            return json_response({"error": "forbidden"}, 403)

        u = parse_update(await request.json())
        if not u or u.get("chat_id") is None:
            return json_response({"ok": True})

        # Hand off to the chat's Durable Object. If this raises we return 500 and Telegram
        # redelivers; the DO's dedup guarantees the update is still processed only once.
        await group_stub(self.env, u["chat_id"]).handle(json.dumps(u))
        return json_response({"ok": True})

    # ------------------------------------------------------------------ verify queue
    async def queue(self, batch, env=None, ctx=None):  # runtime passes (batch, env, ctx)
        dead_letters = str(batch.queue).endswith("-dlq")
        for message in batch.messages:
            body = message.body
            tries = int(message.attempts or 1)
            try:
                if dead_letters:
                    await self.report(body, error="verification crashed repeatedly")
                else:
                    await self.verify_photo(body)
                message.ack()
            except (gemini.GeminiError, api.TelegramError) as e:
                if e.retryable and tries < MAX_VERIFY_TRIES:
                    delay = 5 * 2 ** (tries - 1)
                    log("verify_retry", level="warn", job_code=body.get("code"), tries=tries, delay=delay, error=str(e))
                    message.retry({"delaySeconds": delay})
                else:
                    log("verify_gave_up", level="error", job_code=body.get("code"), tries=tries, error=str(e))
                    await self.report(body, error=str(e))
                    message.ack()
            except Exception as e:  # unexpected: retry, and the dead-letter queue catches the rest
                log("verify_crashed", level="error", job_code=body.get("code"), tries=tries, error=repr(e))
                message.retry({"delaySeconds": 10})

    async def verify_photo(self, body: dict) -> None:
        step = job_types.get(body["job_type"])["steps"][body["step"]]
        if env_get(self.env, "VERIFIER", "gemini") == "fake":
            verdict = fake.verify(step, body["code"], body.get("caption"))
        else:
            image, mime = await api.download_file(env_get(self.env, "BOT_TOKEN", ""), body["file_id"])
            verdict = await gemini.verify(
                env_get(self.env, "GEMINI_API_KEY", ""),
                env_get(self.env, "GEMINI_MODEL", "gemini-3.1-flash-lite"),
                image,
                mime,
                step,
            )
        log(
            "photo_read",
            chat_id=body["chat_id"],
            job_code=body["code"],
            step=body["step"],
            model=verdict.get("_model"),
            latency_ms=verdict.get("_latency_ms"),
            tokens=verdict.get("_usage"),
            fields=verdict.get("fields"),
            signature=verdict.get("signature_present"),
            stamp=verdict.get("stamp_present"),
            confidence=verdict.get("confidence"),
        )
        await self.report(body, verdict=verdict)

    async def report(self, body: dict, verdict: dict | None = None, error: str | None = None) -> None:
        payload = {**body, "verdict": verdict} if verdict is not None else {**body, "error": error}
        await group_stub(self.env, body["chat_id"]).verdict(json.dumps(payload))

    # ------------------------------------------------------------------ ops
    async def health(self):
        try:
            await d1.run(self.env, "SELECT 1")
            db = "ok"
        except Exception as e:
            db = f"error: {e}"
        ok = db == "ok" and bool(env_get(self.env, "BOT_TOKEN"))
        return json_response(
            {"ok": ok, "version": env_get(self.env, "VERSION", "dev"), "d1": db},
            200 if ok else 503,
        )

    def is_admin(self, request) -> bool:
        expected = env_get(self.env, "ADMIN_TOKEN")
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        return bool(expected) and hmac.compare_digest(given, expected)

    async def admin(self, path: str, query: dict, method: str = "GET"):
        if path == "/status":
            groups = await d1.run(
                self.env,
                "SELECT chat_id, title, active, registered_at FROM groups ORDER BY registered_at DESC",
            )
            events = await d1.run(
                self.env,
                """SELECT event, COUNT(*) AS n FROM events
                   WHERE ts > strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-1 day')
                   GROUP BY event ORDER BY n DESC""",
            )
            job_counts = await d1.run(self.env, "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
            rows = groups["results"]
            return json_response(
                {
                    "version": env_get(self.env, "VERSION", "dev"),
                    "groups_active": sum(1 for g in rows if g["active"]),
                    "groups": rows,
                    "jobs": {r["status"]: r["n"] for r in job_counts["results"]},
                    "events_24h": {e["event"]: e["n"] for e in events["results"]},
                }
            )

        if path == "/admin/events":
            where, params = [], []
            if "chat_id" in query:
                where.append("chat_id = ?")
                params.append(int(query["chat_id"]))
            if "event" in query:
                where.append("event = ?")
                params.append(query["event"])
            sql = "SELECT id, ts, event, chat_id, user_id, update_id, detail FROM events"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY id DESC LIMIT ?"
            params.append(min(int(query.get("limit", "50")), 500))
            return json_response((await d1.run(self.env, sql, *params))["results"])

        if path.startswith("/admin/jobs/") and path.endswith("/notify-ops") and method == "POST":
            chat_id, _, code = path.removeprefix("/admin/jobs/").removesuffix("/notify-ops").partition("/")
            result = json.loads(await group_stub(self.env, chat_id).notify_ops(code.upper()))
            return json_response(result, 200 if result.get("status") == "ok" else 409)

        if path.startswith("/admin/jobs/"):
            chat_id, _, code = path.removeprefix("/admin/jobs/").partition("/")
            job = json.loads(await group_stub(self.env, chat_id).job(code.upper()))
            trail = await d1.run(
                self.env,
                "SELECT ts, event, user_id, detail FROM events WHERE chat_id = ? AND job_code = ? ORDER BY id",
                int(chat_id),
                code.upper(),
            )
            return json_response({"job": job, "events": trail["results"]}, 200 if job else 404)

        if path.startswith("/admin/groups/"):
            chat_id = path.removeprefix("/admin/groups/")
            return json_response(json.loads(await group_stub(self.env, chat_id).state()))

        return json_response({"error": "not found"}, 404)
