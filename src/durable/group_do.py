"""GroupDO: one Durable Object per Telegram chat. Owns that chat's jobs, dedup and outbox.

Pattern for every update:
  1. dedup: record update_id (synchronous, so it can't race)
  2. route: core.commands.route() decides the action (pure)
  3. transition: core.jobs.* returns (new job, effects) (pure); save the job and enqueue its
     messages in one synchronous block, so state and outbox always commit together
  4. flush the outbox (await Telegram), then mirror to D1 (audit + job index)

Durable Objects interleave requests at `await` points, so all state checks happen in
synchronous code right before the write they guard; transitions re-load the job after any await.

RPC arguments/returns are JSON strings to keep the Python<->JS boundary trivial.
"""

import json
import time

from workers import DurableObject

from core import commands, job_types, jobs, rules, texts
from durable.outbox import NON_CHAT, Outbox
from infra import d1
from infra.env import env_get
from obs.log import log
from telegram import api
from telegram.parse import display_name

SEEN_RETENTION_SECONDS = 7 * 24 * 3600
OPS_CACHE_SECONDS = 300
JOB_SEQ_START = 1001


class Turn:
    """Per-update context. Kept off `self` because requests interleave inside a DO."""

    def __init__(self, u: dict):
        self.u = u
        self.n = 0
        self.d1_writes: list = []  # (kind, args) done after the outbox flush

    def key(self, suffix: str = "") -> str:
        self.n += 1
        return f"u{self.u.get('update_id') or self.u.get('key_prefix', 'x')}:{self.n}{suffix}"


class GroupDO(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.sql = ctx.storage.sql
        self.sql.exec("CREATE TABLE IF NOT EXISTS seen (update_id INTEGER PRIMARY KEY, ts REAL NOT NULL)")
        self.sql.exec("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        self.sql.exec(
            """CREATE TABLE IF NOT EXISTS jobs (
                 code TEXT PRIMARY KEY, status TEXT NOT NULL, claimed_by INTEGER,
                 data TEXT NOT NULL, updated REAL NOT NULL)"""
        )
        self.sql.exec("CREATE INDEX IF NOT EXISTS jobs_claimed ON jobs (claimed_by, status)")
        self.outbox = Outbox(self.sql)
        self.outbox.on_sent = self._on_sent
        self._ops_cached: int | None = None
        self._ops_cached_at = 0.0
        self._bg_writes: list = []  # D1 mirror writes from outbox callbacks, drained after each flush

    # ================================================================== storage helpers
    def _rows(self, query: str, *params) -> list[dict]:
        return [dict(r) if not isinstance(r, dict) else r for r in self.sql.exec(query, *params)]

    def _scalar(self, query: str, *params):
        for row in self._rows(query, *params):
            return next(iter(row.values()))
        return None

    def _get(self, k: str, default=None):
        v = self._scalar("SELECT v FROM kv WHERE k = ?", k)
        return default if v is None else json.loads(v)

    def _set(self, k: str, v) -> None:
        self.sql.exec("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", k, json.dumps(v))

    def _load(self, code: str | None) -> jobs.Job | None:
        if not code:
            return None
        data = self._scalar("SELECT data FROM jobs WHERE code = ?", code.upper())
        return jobs.Job.from_dict(json.loads(data)) if data else None

    def _save(self, job: jobs.Job, touch: bool = True) -> None:
        """`updated` is the last *activity* time; reminders and auto-release are measured from it."""
        updated = time.time()
        if not touch:
            updated = self._scalar("SELECT updated FROM jobs WHERE code = ?", job.code) or updated
        self.sql.exec(
            "INSERT OR REPLACE INTO jobs (code, status, claimed_by, data, updated) VALUES (?, ?, ?, ?, ?)",
            job.code,
            job.status,
            job.claimed_by,
            json.dumps(job.to_dict()),
            updated,
        )

    def _active_job_of(self, user_id) -> jobs.Job | None:
        data = self._scalar(
            f"SELECT data FROM jobs WHERE claimed_by = ? AND status IN {_sql_in(jobs.ACTIVE)} "
            "ORDER BY updated DESC LIMIT 1",
            user_id,
        )
        return jobs.Job.from_dict(json.loads(data)) if data else None

    def _claim_update(self, update_id: int) -> bool:
        """Record update_id. Returns False if it was already seen (a duplicate delivery)."""
        if self._scalar("SELECT 1 FROM seen WHERE update_id = ?", update_id):
            return False
        now = time.time()
        self.sql.exec("INSERT INTO seen (update_id, ts) VALUES (?, ?)", update_id, now)
        if update_id % 50 == 0:  # occasional pruning keeps tables small
            self.sql.exec("DELETE FROM seen WHERE ts < ?", now - SEEN_RETENTION_SECONDS)
            self.outbox.prune(SEEN_RETENTION_SECONDS)
        return True

    # ================================================================== RPC
    async def handle(self, payload: str) -> str:
        u = json.loads(payload)
        if not self._claim_update(u["update_id"]):
            log("update_duplicate", chat_id=u.get("chat_id"), update_id=u["update_id"])
            return json.dumps({"status": "duplicate"})
        if u.get("chat_id") is not None:
            self._set("chat_id", u["chat_id"])
        await self._ops_chat()

        action, data = commands.route(
            u,
            registered=bool(self._get("registered", False)),
            bot_username=env_get(self.env, "BOT_USERNAME", ""),
            echo=env_get(self.env, "ECHO_MODE", "0") == "1",
        )
        log(
            "update_routed",
            chat_id=u.get("chat_id"),
            user_id=u.get("user_id"),
            update_id=u["update_id"],
            kind=u.get("kind"),
            action=action,
        )
        turn = Turn(u)
        try:
            handler = getattr(self, f"_do_{action}", None)
            if handler:
                await handler(turn, data)
        except api.TelegramError as e:
            # A direct Bot API call (e.g. getChatMember) failed before we changed anything.
            if e.retryable:
                self.sql.exec("DELETE FROM seen WHERE update_id = ?", u["update_id"])
                raise  # webhook returns 500, Telegram redelivers
            log("telegram_error_dropped", level="warn", chat_id=u.get("chat_id"), error=str(e))
        await self._flush()
        await self._run_d1_writes(turn)
        return json.dumps({"status": "ok", "action": action})

    async def alarm(self, *args):
        """Outbox retries + job timers (reminders, auto-release, stuck verification)."""
        await self._ops_chat()
        turn = Turn({"update_id": None, "key_prefix": f"sweep{int(time.time())}", "chat_id": self._get("chat_id")})
        self._sweep(turn)
        await self._flush()
        await self._run_d1_writes(turn)

    async def notify_ops(self, code: str) -> str:
        """Admin RPC: (re)post a job in needs_review / verified to the ops chat."""
        job = self._load(code)
        kinds = {jobs.NEEDS_REVIEW: "review", jobs.VERIFIED: "verified", jobs.FORWARDED: "verified"}
        if not job or job.status not in kinds:
            return json.dumps(
                {"status": "error", "message": f"{code}: nothing to send ({job.status if job else 'no job'})"}
            )
        if not await self._ops_chat():
            return json.dumps({"status": "error", "message": "no ops chat configured: send /setops there"})
        stamp = int(time.time())
        self._set(
            "ops_backlog", [*self._get("ops_backlog", []), [job.code, kinds[job.status], f"{job.version}r{stamp}"]]
        )
        await self._flush()
        return json.dumps({"status": "ok", "sent": kinds[job.status]})

    async def review(self, payload: str) -> str:
        """RPC from the ops chat's GroupDO: an Approve/Reject decision on one of this group's jobs."""
        d = json.loads(payload)
        await self._ops_chat()
        job = self._load(d["code"])
        if not job:
            return json.dumps({"status": "error", "message": texts.JOB_NOT_FOUND})
        turn = Turn(
            {
                "update_id": None,
                "key_prefix": f"review:{job.code}:v{job.version}",
                "chat_id": self._get("chat_id"),
                "user_id": d.get("reviewer_id"),
            }
        )
        try:
            job, effects = jobs.review(job, d["approve"], d["reviewer"])
        except jobs.Rejected as e:
            return json.dumps({"status": "error", "message": str(e)})
        self._apply(turn, job, effects)
        await self._flush()
        await self._run_d1_writes(turn)
        return json.dumps({"status": "ok", "job_status": job.status})

    async def adopt(self, payload: str) -> str:
        """Take over state from a group that migrated to a new chat id."""
        state = json.loads(payload)
        for k, v in state.items():
            self._set(k, v)
        return json.dumps({"status": "ok"})

    async def state(self) -> str:
        return json.dumps(
            {
                "registered": bool(self._get("registered", False)),
                "registered_by": self._get("registered_by"),
                "registered_at": self._get("registered_at"),
                "title": self._get("title"),
                "updates_seen": int(self._scalar("SELECT COUNT(*) FROM seen") or 0),
                "jobs": {
                    r["status"]: r["n"] for r in self._rows("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
                },
                "outbox": self.outbox.stats(),
            }
        )

    async def job(self, code: str) -> str:
        job = self._load(code)
        return json.dumps(job.to_dict() if job else None)

    # ================================================================== outbox plumbing
    def _send(self, turn_or_key, text: str, reply_to=None, buttons=None, ref=None) -> None:
        key = turn_or_key.key() if isinstance(turn_or_key, Turn) else turn_or_key
        payload = {
            "chat_id": self._get("chat_id"),
            "text": text[:4096],
            "link_preview_options": {"is_disabled": True},
        }
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        self.outbox.add(key, payload["chat_id"], "sendMessage", payload, ref=ref)

    def _answer_callback(self, turn: Turn, text: str = "", alert: bool = False) -> None:
        cb_id = turn.u.get("callback_id")
        if cb_id:
            payload = {"callback_query_id": cb_id, "text": text[:200], "show_alert": alert}
            self.outbox.add(f"cb:{cb_id}", NON_CHAT, "answerCallbackQuery", payload)

    def _render(self, method: str, payload: dict, ref: str | None):
        """Resolve placeholders at send time:
        `_card`: render the job card from the job's current state.
        `_edit_ref`: edit the message sent under that ref (e.g. "🔎 Checking…"), or send anew."""
        if "_edit_ref" in payload:
            message_id = self._scalar(
                "SELECT message_id FROM outbox WHERE ref = ? AND status = 'sent' AND message_id IS NOT NULL",
                payload["_edit_ref"],
            )
            body = {
                "chat_id": payload["chat_id"],
                "text": payload["text"],
                "link_preview_options": {"is_disabled": True},
            }
            if message_id:
                return "editMessageText", {**body, "message_id": message_id}, ref
            if payload.get("reply_to"):
                body["reply_parameters"] = {"message_id": payload["reply_to"], "allow_sending_without_reply": True}
            return "sendMessage", body, ref
        if "_ops_verified" in payload or "_ops_review" in payload:
            return self._render_ops(payload)
        code = payload.get("_card")
        if not code:
            return method, payload, ref
        job = self._load(code)
        if not job:
            return None
        text, buttons = jobs.render_card(job)
        body = {"chat_id": self._get("chat_id"), "text": text, "reply_markup": {"inline_keyboard": buttons}}
        if method == "editMessageText":
            if not job.card_message_id:  # the original card never got out: post a fresh one
                return "sendMessage", body, f"card:{code}"
            body["message_id"] = job.card_message_id
        return method, body, ref

    def _render_ops(self, payload: dict):
        """Build the ops-chat post for a job at send time (latest state, photos, group title)."""
        job = self._load(payload.get("_ops_verified") or payload.get("_ops_review"))
        if not job:
            return None
        chat, title = payload["chat"], self._get("title")
        if "_ops_verified" in payload:
            caption = jobs.ops_verified_caption(job, title)
            photos = [job.photos[s["key"]] for s in job.steps if job.photos.get(s["key"])]
            if not photos:
                return "sendMessage", {"chat_id": chat, "text": caption}, f"ops_verified:{job.code}"
            media = [{"type": "photo", "media": f} for f in photos]
            media[0]["caption"] = caption
            if len(media) == 1:
                body = {"chat_id": chat, "photo": photos[0], "caption": caption}
                return "sendPhoto", body, f"ops_verified:{job.code}"
            return "sendMediaGroup", {"chat_id": chat, "media": media}, f"ops_verified:{job.code}"
        buttons = {"inline_keyboard": jobs.ops_review_buttons(job, self._get("chat_id"))}
        caption = jobs.ops_review_caption(job, title)
        if job.last_file_id:
            body = {"chat_id": chat, "photo": job.last_file_id, "caption": caption, "reply_markup": buttons}
            return "sendPhoto", body, None
        return "sendMessage", {"chat_id": chat, "text": caption, "reply_markup": buttons}, None

    def _on_sent(self, ref: str, message_id) -> None:
        if ref.startswith("card:") and message_id:
            job = self._load(ref.removeprefix("card:"))
            if job:
                job.card_message_id = message_id
                self._save(job, touch=False)
        elif ref.startswith("ops_verified:"):
            job = self._load(ref.removeprefix("ops_verified:"))
            try:
                job, effects = jobs.mark_forwarded(job)
            except (jobs.Rejected, AttributeError):
                return
            turn = Turn({"update_id": None, "key_prefix": f"fwd:{job.code}", "chat_id": self._get("chat_id")})
            self._apply(turn, job, effects, touch=False)
            self._bg_writes.extend(turn.d1_writes)

    async def _flush(self) -> None:
        backlog = self._get("ops_backlog", [])
        if backlog and await self._ops_chat():
            ops = self._ops_cached
            for code, kind, version in backlog:
                marker = "_ops_verified" if kind == "verified" else "_ops_review"
                ref = f"ops_verified:{code}" if kind == "verified" else None
                self.outbox.add(f"{code}:v{version}:ops", ops, "sendMessage", {marker: code, "chat": ops}, ref=ref)
            self._set("ops_backlog", [])
            log("ops_backlog_sent", count=len(backlog))
        next_at = await self.outbox.flush(env_get(self.env, "BOT_TOKEN", ""), self._render)
        if self._bg_writes:
            bg = Turn({"update_id": None, "key_prefix": "bg"})
            bg.d1_writes, self._bg_writes = self._bg_writes, []
            await self._run_d1_writes(bg)
        await self._schedule(next_at)

    async def _schedule(self, outbox_next: float | None) -> None:
        """One DO alarm serves both outbox retries and job timers: set it to the earliest."""
        due = [t for t in (outbox_next, self._next_job_deadline()) if t]
        if due:
            await self.ctx.storage.setAlarm(int(min(due) * 1000))

    async def _ops_chat(self) -> int | None:
        """The central ops chat id: OPS_CHAT_ID var, else set by /setops (D1), cached for a few minutes."""
        override = env_get(self.env, "OPS_CHAT_ID", "")
        if override:
            self._ops_cached = int(override)
            return self._ops_cached
        now = time.time()
        if now - self._ops_cached_at > OPS_CACHE_SECONDS:
            try:
                value = await d1.get_setting(self.env, "ops_chat_id")
                self._ops_cached = int(value) if value else None
                # Remember "not configured" only briefly, so a fresh /setops is picked up quickly.
                self._ops_cached_at = now if value else now - OPS_CACHE_SECONDS + 60
            except Exception as e:  # keep the last known value
                log("ops_chat_lookup_failed", level="warn", error=str(e))
        return self._ops_cached

    # ================================================================== job timers
    def _timers(self) -> tuple[float, float, float]:
        def minutes(name: str, default: str) -> float:
            return float(env_get(self.env, name, default)) * 60

        return (
            minutes("REMIND_AFTER_MIN", "120"),
            minutes("UNCLAIM_AFTER_MIN", "480"),
            minutes("VERIFY_TIMEOUT_MIN", "10"),
        )

    def _timed_jobs(self):
        for r in self._rows(
            f"SELECT data, updated FROM jobs WHERE status IN {_sql_in(jobs.ACTIVE)}",
        ):
            yield jobs.Job.from_dict(json.loads(r["data"])), r["updated"]

    def _deadline(self, job: jobs.Job, updated: float) -> tuple[float, str]:
        remind, unclaim, verify_timeout = self._timers()
        if job.status == jobs.VERIFYING:
            return updated + verify_timeout, "verify_timeout"
        if not job.reminded and remind < unclaim:
            return updated + remind, "remind"
        return updated + unclaim, "auto_release"

    def _next_job_deadline(self) -> float | None:
        deadlines = [self._deadline(job, updated)[0] for job, updated in self._timed_jobs()]
        return min(deadlines) if deadlines else None

    def _sweep(self, turn: Turn) -> None:
        now = time.time()
        unclaim_hours = self._timers()[1] / 3600
        for job, updated in list(self._timed_jobs()):
            due, what = self._deadline(job, updated)
            if due > now:
                continue
            try:
                if what == "verify_timeout":
                    job, effects = jobs.verify_timeout(job)
                elif what == "remind":
                    job, effects = jobs.remind(job)
                else:
                    job, effects = jobs.auto_release(job, round(unclaim_hours, 2))
            except jobs.Rejected:
                continue
            log("job_timer", job_code=job.code, action=what)
            self._apply(turn, job, effects, touch=what != "remind")

    async def _run_d1_writes(self, turn: Turn) -> None:
        chat_id = self._get("chat_id")
        for kind, args in turn.d1_writes:
            try:
                if kind == "job":
                    await d1.upsert_job(self.env, chat_id, args)
                elif kind == "event":
                    await d1.record_event(self.env, chat_id=chat_id, **args)
            except Exception as e:  # the D1 mirror must never break the chat flow
                log("d1_write_failed", level="error", kind=kind, error=str(e))

    # ================================================================== job plumbing
    def _apply(self, turn: Turn, job: jobs.Job, effects: list, touch: bool = True) -> list[dict]:
        """Persist a transition: save the job and enqueue its messages. Synchronous on purpose.
        Returns any 'verify' effects for the caller to run."""
        self._save(job, touch=touch)
        to_verify = []
        for i, eff in enumerate(effects):
            key = f"{job.code}:v{job.version}:{i}"
            if eff["type"] == "message" and eff.get("edit_ref"):
                payload = {
                    "_edit_ref": eff["edit_ref"],
                    "chat_id": self._get("chat_id"),
                    "text": eff["text"][:4096],
                    "reply_to": eff.get("reply_to"),
                }
                self.outbox.add(key, self._get("chat_id"), "editMessageText", payload)
            elif eff["type"] == "message":
                self._send(key, eff["text"], reply_to=eff.get("reply_to"), ref=eff.get("ref"))
            elif eff["type"] == "card":
                if eff.get("new"):
                    self.outbox.add(
                        key, self._get("chat_id"), "sendMessage", {"_card": job.code}, ref=f"card:{job.code}"
                    )
                else:
                    self.outbox.add(
                        key,
                        self._get("chat_id"),
                        "editMessageText",
                        {"_card": job.code},
                        ref=f"cardedit:{job.code}",
                    )
            elif eff["type"] == "verify":
                to_verify.append(eff)
            elif eff["type"] == "ops":
                ops = self._ops_cached
                if not ops:  # keep it; _flush posts it once the ops chat is known
                    log("ops_not_configured", level="warn", job_code=job.code, kind=eff["kind"])
                    self._set("ops_backlog", [*self._get("ops_backlog", []), [job.code, eff["kind"], job.version]])
                    continue
                marker = "_ops_verified" if eff["kind"] == "verified" else "_ops_review"
                ref = f"ops_verified:{job.code}" if eff["kind"] == "verified" else None
                self.outbox.add(key, ops, "sendMessage", {marker: job.code, "chat": ops}, ref=ref)
            elif eff["type"] == "event":
                turn.d1_writes.append(
                    (
                        "event",
                        {
                            "event": eff["name"],
                            "user_id": turn.u.get("user_id"),
                            "update_id": turn.u.get("update_id"),
                            "job_code": job.code,
                            **eff["detail"],
                        },
                    )
                )
        turn.d1_writes.append(("job", job.to_dict()))
        return to_verify

    async def _is_manager(self, turn: Turn) -> bool:
        u = turn.u
        admins = commands.parse_id_list(env_get(self.env, "BOT_ADMIN_IDS", ""))
        if u.get("user_id") in admins:
            return True
        status = await api.get_chat_member_status(env_get(self.env, "BOT_TOKEN", ""), u["chat_id"], u["user_id"])
        return commands.can_manage_group(status, u.get("user_id"), admins)

    async def _enqueue_verify(self, turn: Turn, job: jobs.Job, eff: dict) -> None:
        """Hand the photo to the verify queue. If even that fails, escalate rather than hang."""
        msg = {
            "chat_id": self._get("chat_id"),
            "code": job.code,
            "job_type": job.job_type,
            "step": eff["step"],
            "attempt": eff["attempt"],
            "file_id": eff["file_id"],
            "caption": eff.get("caption"),
            "reply_to": eff.get("reply_to"),
        }
        try:
            await self.env.VERIFY.send(msg)
            log("verify_enqueued", chat_id=msg["chat_id"], job_code=job.code, step=eff["step"], attempt=eff["attempt"])
        except Exception as e:
            log("verify_enqueue_failed", level="error", job_code=job.code, error=repr(e))
            await self._apply_verdict(turn, {**msg, "error": f"enqueue failed: {e}"})

    async def verdict(self, payload: str) -> str:
        """RPC from the verify queue consumer: a photo's check result (or an error)."""
        d = json.loads(payload)
        await self._ops_chat()  # a verdict can escalate to (or verify for) the ops chat
        job = self._load(d["code"])
        u = {
            "update_id": None,
            "key_prefix": f"verdict:{d['code']}:{d['step']}:{d.get('attempt')}",
            "chat_id": self._get("chat_id"),
            "user_id": job.claimed_by if job else None,
        }
        turn = Turn(u)
        status = await self._apply_verdict(turn, d)
        await self._flush()
        await self._run_d1_writes(turn)
        return json.dumps({"status": status})

    async def _apply_verdict(self, turn: Turn, d: dict) -> str:
        job = self._load(d["code"])
        if not job:
            return "no_job"
        try:
            if d.get("error"):
                job, effects = jobs.verifier_failed(job, d["step"], d.get("attempt"), d["error"])
            else:
                verdict = d["verdict"]
                step = job.steps[d["step"]]
                ok, reasons, fields = rules.evaluate(step, verdict, job.code, job.results)
                meta = {
                    "model": verdict.get("_model"),
                    "latency_ms": verdict.get("_latency_ms"),
                    "tokens": verdict.get("_usage"),
                }
                log(
                    "photo_judged",
                    chat_id=turn.u.get("chat_id"),
                    job_code=job.code,
                    step=d["step"],
                    ok=ok,
                    reasons=reasons,
                )
                job, effects = jobs.apply_verdict(
                    job, d["step"], ok, reasons, fields, d.get("reply_to"), d.get("attempt"), meta
                )
        except jobs.Rejected:
            log("verdict_stale", job_code=d["code"], step=d["step"], attempt=d.get("attempt"))
            return "stale"
        self._apply(turn, job, effects)
        return job.status

    # ================================================================== actions: setup
    async def _do_reply(self, turn, data):
        self._send(turn, data["text"], reply_to=turn.u.get("message_id"))

    async def _do_ping(self, turn, data):
        self._send(turn, "🏓 pong", reply_to=turn.u.get("message_id"))

    async def _do_echo(self, turn, data):
        self._send(turn, f"👋 Got it: {turn.u.get('text', '')[:200]}", reply_to=turn.u.get("message_id"))

    async def _do_status(self, turn, data):
        if not self._get("registered", False):
            self._send(turn, texts.NOT_REGISTERED, reply_to=turn.u.get("message_id"))
            return
        counts = {r["status"]: r["n"] for r in self._rows("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")}
        summary = ", ".join(f"{n} {s.replace('_', ' ')}" for s, n in counts.items()) or "no jobs yet"
        self._send(
            turn,
            f"✅ Registered since {(self._get('registered_at') or '?')[:16].replace('T', ' ')} UTC "
            f"by {self._get('registered_by_name', '?')}.\nJobs: {summary}.",
            reply_to=turn.u.get("message_id"),
        )

    async def _do_register(self, turn, data):
        u = turn.u
        if not await self._is_manager(turn):
            self._send(turn, texts.ADMINS_ONLY, reply_to=u.get("message_id"))
            return
        if self._get("registered", False):
            self._send(turn, texts.ALREADY_REGISTERED, reply_to=u.get("message_id"))
            return
        self._set("registered", True)
        self._set("registered_by", u.get("user_id"))
        self._set("registered_by_name", display_name(u))
        self._set("registered_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        self._set("title", u.get("chat_title"))
        self._send(turn, texts.REGISTERED, reply_to=u.get("message_id"))
        await d1.upsert_group(self.env, u["chat_id"], u.get("chat_title"), u.get("chat_type"), True, u.get("user_id"))
        turn.d1_writes.append(
            (
                "event",
                {
                    "event": "group_registered",
                    "user_id": u.get("user_id"),
                    "update_id": u["update_id"],
                    "title": u.get("chat_title"),
                },
            )
        )

    async def _do_unregister(self, turn, data):
        u = turn.u
        if not await self._is_manager(turn):
            self._send(turn, texts.ADMINS_ONLY, reply_to=u.get("message_id"))
            return
        self._set("registered", False)
        self._send(turn, texts.UNREGISTERED, reply_to=u.get("message_id"))
        await d1.upsert_group(self.env, u["chat_id"], u.get("chat_title"), u.get("chat_type"), False)
        turn.d1_writes.append(
            (
                "event",
                {"event": "group_unregistered", "user_id": u.get("user_id"), "update_id": u["update_id"]},
            )
        )

    async def _do_setops(self, turn, data):
        u = turn.u
        if not await self._is_manager(turn):
            self._send(turn, texts.ADMINS_ONLY, reply_to=u.get("message_id"))
            return
        await d1.set_setting(self.env, "ops_chat_id", str(u["chat_id"]))
        self._ops_cached, self._ops_cached_at = u["chat_id"], time.time()
        self._set("is_ops", True)
        self._set("title", u.get("chat_title"))
        note = ""
        if env_get(self.env, "OPS_CHAT_ID", ""):
            note = "\n(Note: the OPS_CHAT_ID setting overrides this. Clear it to use this chat.)"
        self._send(turn, texts.OPS_SET + note, reply_to=u.get("message_id"))
        turn.d1_writes.append(
            ("event", {"event": "ops_chat_set", "user_id": u.get("user_id"), "update_id": u["update_id"]})
        )

    async def _do_reset(self, turn, data):
        u = turn.u
        job = self._load(data.get("code"))
        if not job:
            self._send(
                turn,
                texts.JOB_NOT_FOUND if data.get("code") else "Usage: /reset JOB-1042",
                reply_to=u.get("message_id"),
            )
            return
        if not await self._is_manager(turn):
            self._send(turn, texts.ADMINS_ONLY, reply_to=u.get("message_id"))
            return
        try:
            job, effects = jobs.reset(self._load(job.code))
        except jobs.Rejected as e:
            self._send(turn, str(e), reply_to=u.get("message_id"))
            return
        self._apply(turn, job, effects)

    async def _do_cb_review(self, turn, data):
        u = turn.u
        if await self._ops_chat() != u.get("chat_id"):
            self._answer_callback(turn, "These buttons only work in the ops chat.", alert=True)
            return
        reviewer = display_name(u)
        request = {
            "code": data["code"],
            "approve": data["approve"],
            "reviewer": reviewer,
            "reviewer_id": u.get("user_id"),
        }
        result = json.loads(await self.env.GROUP.getByName(str(data["chat_id"])).review(json.dumps(request)))
        if result["status"] != "ok":
            self._answer_callback(turn, result.get("message", "Couldn't apply that."), alert=True)
            return
        verb = "Approved" if data["approve"] else "Rejected"
        self._answer_callback(turn, f"{verb} {data['code']}")
        if u.get("message_id"):
            body = {"chat_id": u["chat_id"], "message_id": u["message_id"], "reply_markup": {"inline_keyboard": []}}
            self.outbox.add(turn.key(), u["chat_id"], "editMessageReplyMarkup", body)
        icon = "✅" if data["approve"] else "❌"
        self._send(turn, f"{icon} {verb} {data['code']} ({reviewer}).", reply_to=u.get("message_id"))
        turn.d1_writes.append(
            (
                "event",
                {
                    "event": f"ops_{verb.lower()}",
                    "user_id": u.get("user_id"),
                    "update_id": u["update_id"],
                    "job_code": data["code"],
                    "source_chat_id": data["chat_id"],
                },
            )
        )

    async def _do_bot_added(self, turn, data):
        self._set("title", turn.u.get("chat_title"))
        self._send(turn, texts.BOT_ADDED)
        turn.d1_writes.append(
            (
                "event",
                {
                    "event": "bot_added",
                    "user_id": turn.u.get("user_id"),
                    "update_id": turn.u["update_id"],
                    "title": turn.u.get("chat_title"),
                },
            )
        )

    async def _do_bot_removed(self, turn, data):
        u = turn.u
        self._set("registered", False)
        await d1.upsert_group(self.env, u["chat_id"], u.get("chat_title"), u.get("chat_type"), False)
        turn.d1_writes.append(
            ("event", {"event": "bot_removed", "user_id": u.get("user_id"), "update_id": u["update_id"]})
        )

    async def _do_migrate(self, turn, data):
        new_id = data["new_chat_id"]
        keys = ("registered", "registered_by", "registered_by_name", "registered_at", "title")
        await self.env.GROUP.getByName(str(new_id)).adopt(json.dumps({k: self._get(k) for k in keys}))
        self._set("registered", False)
        await d1.migrate_group(self.env, turn.u["chat_id"], new_id)
        turn.d1_writes.append(
            ("event", {"event": "group_migrated", "update_id": turn.u["update_id"], "new_chat_id": new_id})
        )

    # ================================================================== actions: jobs
    async def _do_newjob(self, turn, data):
        u = turn.u
        if not await self._is_manager(turn):
            self._send(turn, texts.ADMINS_ONLY, reply_to=u.get("message_id"))
            return
        if data.get("code") and self._load(data["code"]):
            self._send(turn, texts.JOB_EXISTS, reply_to=u.get("message_id"))
            return
        job_type = data.get("job_type")
        if not job_type and len(job_types.JOB_TYPES) == 1:
            job_type = job_types.DEFAULT_JOB_TYPE
        if job_type:
            self._create_job(turn, job_type, data.get("code"), data.get("title", ""), u.get("user_id"), display_name(u))
            return
        # No type given: ask with buttons. The request waits in kv until someone picks.
        picker = str(u["update_id"])
        self._set(
            f"picker:{picker}",
            {"code": data.get("code"), "title": data.get("title", ""), "by": u.get("user_id"), "name": display_name(u)},
        )
        rows = [
            [{"text": f"{jt['name']} ({len(jt['steps'])} photos)", "callback_data": f"nj:{key}:{picker}"}]
            for key, jt in job_types.JOB_TYPES.items()
        ]
        rows.append([{"text": "✖️ Cancel", "callback_data": f"nj:x:{picker}"}])
        what = " · ".join(x for x in (data.get("code"), data.get("title")) if x)
        self._send(
            turn, texts.PICK_JOB_TYPE + (f"\n{what}" if what else ""), reply_to=u.get("message_id"), buttons=rows
        )

    def _create_job(self, turn, job_type, code, title, user_id, user_name) -> jobs.Job | None:
        code = code or self._next_job_code()
        if self._load(code):
            self._send(turn, texts.JOB_EXISTS, reply_to=turn.u.get("message_id"))
            return None
        job, effects = jobs.create(code, job_type, title, user_id, user_name)
        self._apply(turn, job, effects)
        return job

    async def _do_cb_newjob(self, turn, data):
        u = turn.u
        key = f"picker:{data['picker']}"
        pending = self._get(key)
        if not pending:
            self._answer_callback(turn, "This was already handled.")
            return
        if u.get("user_id") != pending["by"]:
            self._answer_callback(turn, f"Only {pending['name']} can choose here.", alert=True)
            return
        self.sql.exec("DELETE FROM kv WHERE k = ?", key)
        if data["job_type"] is None:
            self._answer_callback(turn, "Cancelled")
            self._edit_picker(turn, "✖️ New job cancelled.")
            return
        if data["job_type"] not in job_types.JOB_TYPES:
            self._answer_callback(turn, "That job type no longer exists.", alert=True)
            return
        job = self._create_job(
            turn, data["job_type"], pending["code"], pending["title"], pending["by"], pending["name"]
        )
        if job:
            self._answer_callback(turn, f"Created {job.code}")
            self._edit_picker(turn, f"📝 {job.code} · {job_types.get(job.job_type)['name']}")
        else:
            self._answer_callback(turn)
            self._edit_picker(turn, "✖️ That job number is already taken.")

    def _edit_picker(self, turn, text: str) -> None:
        """Replace the picker's text; leaving out reply_markup removes its buttons."""
        if turn.u.get("message_id"):
            body = {"chat_id": turn.u["chat_id"], "message_id": turn.u["message_id"], "text": text}
            self.outbox.add(turn.key(), turn.u["chat_id"], "editMessageText", body)

    def _next_job_code(self) -> str:
        n = int(self._get("job_seq", JOB_SEQ_START - 1))
        while True:
            n += 1
            code = f"JOB-{n}"
            if not self._load(code):
                self._set("job_seq", n)
                return code

    async def _do_jobs(self, turn, data):
        include_done = bool(data.get("all"))
        where = "" if include_done else f"WHERE status NOT IN {_sql_in(jobs.FINAL)}"
        rows = self._rows(f"SELECT data FROM jobs {where} ORDER BY updated DESC LIMIT 60")
        listed = [jobs.Job.from_dict(json.loads(r["data"])) for r in rows]
        text = jobs.render_job_list(listed, include_done)
        self._send(turn, text or texts.NO_JOBS, reply_to=turn.u.get("message_id"))

    async def _do_cancel(self, turn, data):
        u = turn.u
        job = self._load(data.get("code"))
        if not job:
            self._send(
                turn,
                texts.JOB_NOT_FOUND if data.get("code") else "Usage: /cancel JOB-1042",
                reply_to=u.get("message_id"),
            )
            return
        is_manager = u.get("user_id") == job.created_by or await self._is_manager(turn)
        job = self._load(job.code)
        try:
            job, effects = jobs.cancel(job, u.get("user_id"), is_manager)
        except jobs.Rejected as e:
            self._send(turn, str(e), reply_to=u.get("message_id"))
            return
        self._apply(turn, job, effects)

    async def _do_release(self, turn, data):
        u = turn.u
        job = self._load(data.get("code")) if data.get("code") else self._active_job_of(u.get("user_id"))
        if not job:
            self._send(turn, "You don't have a claimed job to release.", reply_to=u.get("message_id"))
            return
        await self._release(turn, job, reply_to=u.get("message_id"))

    async def _release(self, turn, job, reply_to=None, via_button=False):
        u = turn.u
        is_manager = job.claimed_by == u.get("user_id") or await self._is_manager(turn)
        job = self._load(job.code)
        try:
            job, effects = jobs.release(job, u.get("user_id"), is_manager)
        except jobs.Rejected as e:
            if via_button:
                self._answer_callback(turn, str(e), alert=True)
            else:
                self._send(turn, str(e), reply_to=reply_to)
            return
        if via_button:
            self._answer_callback(turn, f"Released {job.code}")
        self._apply(turn, job, effects)

    async def _do_cb_claim(self, turn, data):
        u = turn.u
        job = self._load(data["code"])
        if not job:
            self._answer_callback(turn, texts.JOB_NOT_FOUND, alert=True)
            return
        other = self._active_job_of(u.get("user_id"))
        try:
            job, effects = jobs.claim(
                job, u.get("user_id"), display_name(u), other is not None and other.code != job.code
            )
        except jobs.Rejected as e:
            self._answer_callback(turn, str(e), alert=True)
            return
        self._answer_callback(turn, f"You claimed {job.code}. Send step 1 photo.")
        self._apply(turn, job, effects)

    async def _do_claim(self, turn, data):
        """/claim JOB-1042, the typed twin of the Claim button. With no code: the only open job, if there is one."""
        u = turn.u
        code = data.get("code")
        if not code:
            open_codes = [r["code"] for r in self._rows("SELECT code FROM jobs WHERE status = ? LIMIT 6", jobs.OPEN)]
            if len(open_codes) != 1:
                text = texts.CLAIM_WHICH.format(codes=", ".join(open_codes[:5])) if open_codes else texts.NO_OPEN_JOBS
                self._send(turn, text, reply_to=u.get("message_id"))
                return
            code = open_codes[0]
        job = self._load(code)
        if not job:
            self._send(turn, texts.JOB_NOT_FOUND, reply_to=u.get("message_id"))
            return
        other = self._active_job_of(u.get("user_id"))
        try:
            job, effects = jobs.claim(
                job, u.get("user_id"), display_name(u), other is not None and other.code != job.code
            )
        except jobs.Rejected as e:
            self._send(turn, str(e), reply_to=u.get("message_id"))
            return
        self._apply(turn, job, effects)

    async def _do_cb_release(self, turn, data):
        job = self._load(data["code"])
        if not job:
            self._answer_callback(turn, texts.JOB_NOT_FOUND, alert=True)
            return
        await self._release(turn, job, via_button=True)

    async def _do_callback_ignore(self, turn, data):
        self._answer_callback(turn)

    async def _do_photo(self, turn, data):
        u = turn.u
        job = self._active_job_of(u.get("user_id"))
        if not job:
            has_open = self._scalar("SELECT 1 FROM jobs WHERE status = ? LIMIT 1", jobs.OPEN)
            if has_open:  # only nudge when there is something to claim, to avoid noise in busy groups
                self._send(turn, texts.NO_ACTIVE_JOB, reply_to=u.get("message_id"))
            return
        try:
            job, effects = jobs.submit_photo(job, u.get("user_id"), u["file_id"], u.get("message_id"), u.get("text"))
        except jobs.Rejected as e:
            self._send(turn, str(e), reply_to=u.get("message_id"))
            return
        for eff in self._apply(turn, job, effects):
            await self._enqueue_verify(turn, job, eff)


def _sql_in(values) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"
