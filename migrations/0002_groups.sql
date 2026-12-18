-- Phase 1: dedup moves into each group's Durable Object (atomic with processing),
-- so the D1 processed_updates table is no longer needed.
DROP TABLE IF EXISTS processed_updates;

-- Registered Telegram groups. The GroupDO is the source of truth; this mirrors it for /status.
CREATE TABLE IF NOT EXISTS groups (
    chat_id       INTEGER PRIMARY KEY,
    title         TEXT,
    chat_type     TEXT,
    active        INTEGER NOT NULL DEFAULT 1,
    registered_by INTEGER,
    registered_at TEXT,
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

ALTER TABLE events ADD COLUMN user_id INTEGER;
CREATE INDEX IF NOT EXISTS idx_events_chat ON events (chat_id, ts);
