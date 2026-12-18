"""D1 helpers: queries, audit events, and the groups table."""

import json

from obs.log import log


async def run(env, sql: str, *params) -> dict:
    stmt = env.DB.prepare(sql)
    if params:
        stmt = stmt.bind(*params)
    return await stmt.run()


async def record_event(env, event: str, chat_id=None, user_id=None, update_id=None, job_code=None, **detail) -> None:
    """Write an audit row and the matching JSON log line. Never raises."""
    log(event, chat_id=chat_id, user_id=user_id, update_id=update_id, job_code=job_code, **detail)
    try:
        await run(
            env,
            "INSERT INTO events (event, chat_id, user_id, update_id, job_code, detail) VALUES (?, ?, ?, ?, ?, ?)",
            event,
            chat_id,
            user_id,
            update_id,
            job_code,
            json.dumps(detail, default=str) if detail else None,
        )
    except Exception as e:  # auditing must never break message handling
        log("event_write_failed", level="error", event_name=event, error=str(e))


async def upsert_group(env, chat_id: int, title, chat_type, active: bool, registered_by=None) -> None:
    await run(
        env,
        """INSERT INTO groups (chat_id, title, chat_type, active, registered_by, registered_at)
           VALUES (?, ?, ?, ?, ?, CASE WHEN ? THEN strftime('%Y-%m-%dT%H:%M:%fZ', 'now') END)
           ON CONFLICT (chat_id) DO UPDATE SET
             title = COALESCE(excluded.title, groups.title),
             chat_type = COALESCE(excluded.chat_type, groups.chat_type),
             active = excluded.active,
             registered_by = COALESCE(excluded.registered_by, groups.registered_by),
             registered_at = COALESCE(excluded.registered_at, groups.registered_at),
             updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')""",
        chat_id,
        title,
        chat_type,
        1 if active else 0,
        registered_by,
        1 if active else 0,
    )


async def migrate_group(env, old_chat_id: int, new_chat_id: int) -> None:
    await run(env, "UPDATE groups SET chat_id = ? WHERE chat_id = ?", new_chat_id, old_chat_id)


async def upsert_job(env, chat_id: int, job: dict) -> None:
    await run(
        env,
        """INSERT INTO jobs (chat_id, code, job_type, title, status, step, attempts, claimed_by, claimed_by_name)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (chat_id, code) DO UPDATE SET
             status = excluded.status, step = excluded.step, attempts = excluded.attempts,
             claimed_by = excluded.claimed_by, claimed_by_name = excluded.claimed_by_name,
             updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')""",
        chat_id,
        job["code"],
        job["job_type"],
        job["title"],
        job["status"],
        job["step"],
        job["attempts"],
        job["claimed_by"],
        job["claimed_by_name"],
    )


async def get_setting(env, key: str):
    res = await run(env, "SELECT value FROM settings WHERE key = ?", key)
    rows = res["results"]
    return rows[0]["value"] if rows else None


async def set_setting(env, key: str, value: str) -> None:
    await run(
        env,
        """INSERT INTO settings (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value,
             updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')""",
        key,
        value,
    )
