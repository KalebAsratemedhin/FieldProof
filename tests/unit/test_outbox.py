"""Outbox delivery semantics, run against real SQLite with a scripted fake Telegram.

Covers the failure modes the client cares about: Telegram 429 (honours retry_after), 5xx back-off,
per-chat ordering under failure, per-chat rate limit, idempotent keys, and no resend after a crash.
"""

import asyncio
import sqlite3
import time

import pytest

from durable import outbox as outbox_mod
from durable.outbox import Outbox
from telegram import api


class Cursor(list):
    rowsWritten = 0


class SQL:
    """The slice of the Durable Object `ctx.storage.sql` API the outbox uses."""

    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row

    def exec(self, query, *params):
        cur = self.db.execute(query, params)
        out = Cursor(dict(r) for r in cur.fetchall())
        out.rowsWritten = max(cur.rowcount, 0)
        return out


class FakeTelegram:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.failures: list[tuple[int, dict]] = []  # consumed one per call, in order
        self.next_id = 100

    async def call(self, token, method, payload):
        self.calls.append((method, payload))
        if self.failures:
            status, data = self.failures.pop(0)
            if status:
                raise api.TelegramError(status, data)
        self.next_id += 1
        return {"message_id": self.next_id}


@pytest.fixture
def tg(monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(api, "call", fake.call)
    return fake


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(outbox_mod.time, "time", lambda: now[0])
    return now


def identity(method, payload, ref):
    return method, payload, ref


def flush(box):
    return asyncio.run(box.flush("token", identity))


def texts(tg):
    return [p.get("text") for _, p in tg.calls]


def status_of(box, key):
    return box.sql.exec("SELECT status FROM outbox WHERE key = ?", key)[0]["status"]


def test_idempotent_keys_send_once(tg, clock):
    box = Outbox(SQL())
    assert box.add("k1", 1, "sendMessage", {"text": "a"})
    assert not box.add("k1", 1, "sendMessage", {"text": "a"})  # a replayed update re-adds the same key
    flush(box)
    flush(box)
    assert texts(tg) == ["a"]


def test_429_honours_retry_after_and_holds_back_the_chat(tg, clock):
    box = Outbox(SQL())
    for i in range(3):
        box.add(f"k{i}", 1, "sendMessage", {"text": f"m{i}"})
    box.add("other", 2, "sendMessage", {"text": "other chat"})
    tg.failures = [(429, {"description": "Too Many Requests", "parameters": {"retry_after": 17}})]

    next_at = flush(box)
    assert texts(tg) == ["m0", "other chat"]  # chat 1 waits; chat 2 is not blocked by it
    assert next_at == clock[0] + 17
    assert status_of(box, "k0") == "pending"

    clock[0] += 10
    flush(box)
    assert len(tg.calls) == 2  # still inside retry_after

    clock[0] += 8
    flush(box)
    assert texts(tg)[2:] == ["m0", "m1", "m2"]  # order preserved after the retry


def test_5xx_backs_off_exponentially_then_gives_up(tg, clock):
    box = Outbox(SQL())
    box.add("k", 1, "sendMessage", {"text": "x"})
    tg.failures = [(502, {"description": "Bad Gateway"})] * outbox_mod.MAX_ATTEMPTS
    delays = []
    for _ in range(outbox_mod.MAX_ATTEMPTS):
        next_at = flush(box)
        if next_at:
            delays.append(round(next_at - clock[0]))
            clock[0] = next_at
    assert delays == [2, 4, 8, 16, 32, 64, 128]
    assert status_of(box, "k") == "failed"


def test_permanent_error_fails_fast_and_unblocks_the_chat(tg, clock):
    box = Outbox(SQL())
    box.add("bad", 1, "sendMessage", {"text": "bad"})
    box.add("good", 1, "sendMessage", {"text": "good"})
    tg.failures = [(400, {"description": "Bad Request: chat not found"})]
    flush(box)
    assert status_of(box, "bad") == "failed" and status_of(box, "good") == "sent"


def test_message_not_modified_counts_as_sent(tg, clock):
    box = Outbox(SQL())
    box.add("e", 1, "editMessageText", {"text": "same"}, ref="cardedit:J")
    tg.failures = [(400, {"description": "Bad Request: message is not modified"})]
    assert flush(box) is None
    assert status_of(box, "e") == "sent"


def test_pending_card_edits_coalesce(tg, clock):
    box = Outbox(SQL())
    assert box.add("e1", 1, "editMessageText", {"_card": "J"}, ref="cardedit:J")
    assert not box.add("e2", 1, "editMessageText", {"_card": "J"}, ref="cardedit:J")
    flush(box)
    assert len(tg.calls) == 1


def test_per_chat_rate_limit(tg, clock):
    box = Outbox(SQL())
    for i in range(outbox_mod.RATE_PER_MINUTE + 3):
        box.add(f"k{i}", 1, "sendMessage", {"text": str(i)})
    flush(box)
    assert len(tg.calls) == outbox_mod.RATE_PER_MINUTE
    clock[0] += 61
    flush(box)
    assert len(tg.calls) == outbox_mod.RATE_PER_MINUTE + 3


def test_interrupted_send_is_not_resent(tg, clock):
    """An instance evicted mid-call leaves a row in 'sending'. We can't know whether Telegram got it,
    so it becomes 'unknown' (visible in /admin) rather than risking a duplicate post."""
    box = Outbox(SQL())
    box.add("k", 1, "sendMessage", {"text": "x"})
    box.add("next", 1, "sendMessage", {"text": "y"})
    box.sql.exec("UPDATE outbox SET status = 'sending', next_at = ? WHERE key = 'k'", clock[0])
    clock[0] += outbox_mod.STUCK_SECONDS + 1
    flush(box)
    assert status_of(box, "k") == "unknown"
    assert texts(tg) == ["y"]


def test_render_can_skip_and_on_sent_gets_message_id(tg, clock):
    box = Outbox(SQL())
    seen = []
    box.on_sent = lambda ref, mid: seen.append((ref, mid))
    box.add("skip", 1, "sendMessage", {"text": "gone"})
    box.add("card", 1, "sendMessage", {"text": "card"}, ref="card:J")

    def render(method, payload, ref):
        return None if payload["text"] == "gone" else (method, payload, ref)

    asyncio.run(box.flush("t", render))
    assert status_of(box, "skip") == "skipped"
    assert seen == [("card:J", 101)]


def test_real_clock_smoke(tg):
    box = Outbox(SQL())
    box.add("k", 1, "sendMessage", {"text": "x"})
    assert flush(box) is None
    assert box.stats() == {"sent": 1}
    assert time.time() > 0
