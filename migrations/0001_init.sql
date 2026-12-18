-- Phase 0: dedup table + audit events.

-- Layer 1 dedup: one row per Telegram update_id ever accepted by the webhook.
CREATE TABLE IF NOT EXISTS processed_updates (
    update_id   INTEGER PRIMARY KEY,
    received_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Append-only audit log, mirrors the JSON log lines for querying.
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    event      TEXT NOT NULL,
    chat_id    INTEGER,
    update_id  INTEGER,
    detail     TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events (ts);
