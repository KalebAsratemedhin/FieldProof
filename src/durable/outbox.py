"""Transactional outbox for Telegram sends, stored in the GroupDO's SQLite.

Why: every state change and the messages it triggers are written together (no await in
between), then delivered by `flush()`. A crash can't produce "state changed but message never
sent" or "message sent for a change that never happened".

Guarantees:
  * Idempotent: each row has a unique key (e.g. "JOB-1042:v3:m0"); re-adding it is a no-op.
  * Ordered per chat: a chat's rows go out in insertion order; a failing row holds back the rest.
  * Rate limited per chat (Telegram allows ~20 messages/minute in a group).
  * Retryable errors (429, 5xx) back off and are retried from the DO alarm.
  * A row found stuck in 'sending' (instance evicted mid-call) is marked 'unknown', not resent:
    we prefer a rare missing message over a duplicate one. These show up in /admin state.
"""

import json
import time

from obs.log import log
from telegram import api

RATE_PER_MINUTE = 18
STUCK_SECONDS = 120
MAX_ATTEMPTS = 8
NON_CHAT = 0  # chat_id bucket for calls that aren't chat messages (answerCallbackQuery)


class Outbox:
    def __init__(self, sql):
        self.sql = sql
        self._flushing = False
        sql.exec(
            """CREATE TABLE IF NOT EXISTS outbox (
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 key TEXT NOT NULL UNIQUE,
                 chat_id INTEGER NOT NULL,
                 method TEXT NOT NULL,
                 payload TEXT NOT NULL,
                 ref TEXT,
                 status TEXT NOT NULL DEFAULT 'pending',
                 attempts INTEGER NOT NULL DEFAULT 0,
                 next_at REAL NOT NULL,
                 created_at REAL NOT NULL,
                 sent_at REAL,
                 message_id INTEGER,
                 error TEXT)"""
        )
        sql.exec("CREATE INDEX IF NOT EXISTS outbox_status ON outbox (status, chat_id, id)")

    # ------------------------------------------------------------------ enqueue (synchronous)
    def add(self, key: str, chat_id: int, method: str, payload: dict, ref: str | None = None) -> bool:
        if method == "editMessageText" and ref:
            # The card is rendered at send time, so one pending edit already shows the latest state.
            for _ in self.sql.exec(
                "SELECT 1 FROM outbox WHERE ref = ? AND method = ? AND status = 'pending'", ref, method
            ):
                return False
        now = time.time()
        cur = self.sql.exec(
            """INSERT OR IGNORE INTO outbox (key, chat_id, method, payload, ref, next_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            key,
            chat_id,
            method,
            json.dumps(payload),
            ref,
            now,
            now,
        )
        return bool(getattr(cur, "rowsWritten", 1))

    # ------------------------------------------------------------------ delivery
    async def flush(self, token: str, render) -> float | None:
        """Send everything that is due. `render(method, payload)` resolves placeholders and may
        return (method, payload, ref) to change the call, or None to skip the row.
        Returns the epoch seconds of the next retry, if any, for the DO alarm."""
        if self._flushing:
            return self._next_due()
        self._flushing = True
        try:
            self._mark_stuck()
            blocked: set[int] = set()
            while row := self._next_row(blocked):
                await self._send_row(token, render, row, blocked)
        finally:
            self._flushing = False
        return self._next_due()

    async def _send_row(self, token, render, row, blocked):
        row_id, chat_id, method, payload, ref, attempts = row
        now = time.time()
        if chat_id != NON_CHAT and self._sent_last_minute(chat_id, now) >= RATE_PER_MINUTE:
            self.sql.exec("UPDATE outbox SET next_at = ? WHERE id = ?", now + 5, row_id)
            blocked.add(chat_id)
            log("outbox_rate_limited", chat_id=chat_id)
            return

        resolved = render(method, json.loads(payload), ref)
        if resolved is None:
            self.sql.exec("UPDATE outbox SET status = 'skipped' WHERE id = ?", row_id)
            return
        method, body, ref = resolved
        self.sql.exec("UPDATE outbox SET status = 'sending', next_at = ? WHERE id = ?", now, row_id)
        try:
            result = await api.call(token, method, body)
        except api.TelegramError as e:
            desc = str(e.data.get("description", ""))
            if "message is not modified" in desc:
                self._mark_sent(row_id, None)
                return
            if e.retryable and attempts + 1 < MAX_ATTEMPTS:
                delay = (e.data.get("parameters") or {}).get("retry_after") or min(2 ** (attempts + 1), 300)
                self.sql.exec(
                    "UPDATE outbox SET status = 'pending', attempts = ?, next_at = ?, error = ? WHERE id = ?",
                    attempts + 1,
                    time.time() + delay,
                    desc[:300],
                    row_id,
                )
                blocked.add(chat_id)
                log("outbox_retry", level="warn", chat_id=chat_id, method=method, delay=delay, error=desc)
                return
            self.sql.exec(
                "UPDATE outbox SET status = 'failed', attempts = ?, error = ? WHERE id = ?",
                attempts + 1,
                desc[:300],
                row_id,
            )
            log("outbox_failed", level="warn", chat_id=chat_id, method=method, error=desc)
            return
        message_id = result.get("message_id") if isinstance(result, dict) else None
        self._mark_sent(row_id, message_id)
        if self.on_sent and ref:
            self.on_sent(ref, message_id)

    on_sent = None  # callback(ref, message_id), set by the owner

    def _mark_sent(self, row_id, message_id):
        self.sql.exec(
            "UPDATE outbox SET status = 'sent', sent_at = ?, message_id = ? WHERE id = ?",
            time.time(),
            message_id,
            row_id,
        )

    def _next_row(self, blocked: set[int]):
        now = time.time()
        rows = self.sql.exec(
            """SELECT o.id, o.chat_id, o.method, o.payload, o.ref, o.attempts FROM outbox o
               WHERE o.status = 'pending' AND o.next_at <= ?
                 AND o.id = (SELECT MIN(p.id) FROM outbox p
                             WHERE p.chat_id = o.chat_id AND p.status IN ('pending', 'sending'))
               ORDER BY o.id""",
            now,
        )
        for r in rows:
            row = _tuple(r, ("id", "chat_id", "method", "payload", "ref", "attempts"))
            if row[1] not in blocked:
                return row
        return None

    def _sent_last_minute(self, chat_id: int, now: float) -> int:
        for r in self.sql.exec(
            "SELECT COUNT(*) AS n FROM outbox WHERE chat_id = ? AND status = 'sent' AND sent_at > ?",
            chat_id,
            now - 60,
        ):
            return _tuple(r, ("n",))[0]
        return 0

    def _mark_stuck(self):
        self.sql.exec(
            "UPDATE outbox SET status = 'unknown', error = 'interrupted while sending' "
            "WHERE status = 'sending' AND next_at < ?",
            time.time() - STUCK_SECONDS,
        )

    def _next_due(self) -> float | None:
        # Only each chat's head row can go out next; rows queued behind a backed-off head must not
        # pull the alarm forward (that would spin the alarm until the head's retry_after expires).
        for r in self.sql.exec(
            """SELECT MIN(o.next_at) AS t FROM outbox o
               WHERE o.status = 'pending'
                 AND o.id = (SELECT MIN(p.id) FROM outbox p
                             WHERE p.chat_id = o.chat_id AND p.status IN ('pending', 'sending'))"""
        ):
            return _tuple(r, ("t",))[0]
        return None

    def prune(self, older_than_seconds: float) -> None:
        self.sql.exec(
            "DELETE FROM outbox WHERE status IN ('sent', 'skipped') AND created_at < ?",
            time.time() - older_than_seconds,
        )

    def stats(self) -> dict:
        out = {}
        for r in self.sql.exec("SELECT status, COUNT(*) AS n FROM outbox GROUP BY status"):
            status, n = _tuple(r, ("status", "n"))
            out[status] = n
        return out


def _tuple(row, names):
    if isinstance(row, dict):
        return tuple(row.get(n) for n in names)
    try:
        return tuple(getattr(row, n) for n in names)
    except AttributeError:
        return tuple(row)
