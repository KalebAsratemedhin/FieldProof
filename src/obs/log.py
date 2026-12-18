"""Structured JSON logging: one JSON object per line on stdout (shows in Workers Logs / wrangler tail)."""

import json
from datetime import UTC, datetime


def log(event: str, level: str = "info", **fields) -> dict:
    record = {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "level": level,
        "event": event,
        **{k: v for k, v in fields.items() if v is not None},
    }
    print(json.dumps(record, default=str, ensure_ascii=False))
    return record
