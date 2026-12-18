"""Thin async HTTP helpers over the Workers runtime `fetch`.

Imported lazily by other modules so the pure parts of `lib` stay testable with plain pytest.
"""

import json

from workers import fetch


async def post_json(url: str, payload: dict, headers: dict | None = None) -> tuple[int, dict]:
    resp = await fetch(
        url,
        method="POST",
        headers={"content-type": "application/json", **(headers or {})},
        body=json.dumps(payload),
    )
    return resp.status, await _json_or_text(resp)


async def get_json(url: str) -> tuple[int, dict]:
    resp = await fetch(url)
    return resp.status, await _json_or_text(resp)


async def get_bytes(url: str) -> tuple[int, bytes, str]:
    resp = await fetch(url)
    content_type = resp.headers.get("content-type", "application/octet-stream")
    return resp.status, await resp.bytes(), content_type


async def _json_or_text(resp) -> dict:
    text = await resp.text()
    try:
        return json.loads(text)
    except ValueError:
        return {"raw": text[:500]}
