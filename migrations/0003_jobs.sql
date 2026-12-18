-- Phase 2: job index (mirror of each GroupDO's jobs, for /status and admin queries).
CREATE TABLE IF NOT EXISTS jobs (
    chat_id         INTEGER NOT NULL,
    code            TEXT NOT NULL,
    job_type        TEXT NOT NULL,
    title           TEXT,
    status          TEXT NOT NULL,
    step            INTEGER NOT NULL DEFAULT 0,
    attempts        INTEGER NOT NULL DEFAULT 0,
    claimed_by      INTEGER,
    claimed_by_name TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (chat_id, code)
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);

ALTER TABLE events ADD COLUMN job_code TEXT;
CREATE INDEX IF NOT EXISTS idx_events_job ON events (job_code, ts);
