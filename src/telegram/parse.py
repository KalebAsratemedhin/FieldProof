"""Pure parsing/formatting of Telegram updates. No I/O: unit-tested with plain pytest."""

GROUP_TYPES = {"group", "supergroup"}


def parse_update(update: dict) -> dict | None:
    """Flatten the parts of a Telegram update the bot cares about. Returns None if irrelevant."""
    update_id = update.get("update_id")
    if update_id is None:
        return None

    if cb := update.get("callback_query"):
        msg = cb.get("message") or {}
        chat = msg.get("chat") or {}
        return {
            "update_id": update_id,
            "kind": "callback",
            "chat_id": chat.get("id"),
            "chat_type": chat.get("type"),
            "chat_title": chat.get("title"),
            "user_id": (cb.get("from") or {}).get("id"),
            "username": (cb.get("from") or {}).get("username"),
            "callback_id": cb.get("id"),
            "data": cb.get("data"),
            "message_id": msg.get("message_id"),
        }

    if mcm := update.get("my_chat_member"):
        chat = mcm.get("chat") or {}
        return {
            "update_id": update_id,
            "kind": "membership",
            "chat_id": chat.get("id"),
            "chat_type": chat.get("type"),
            "chat_title": chat.get("title"),
            "user_id": (mcm.get("from") or {}).get("id"),
            "username": (mcm.get("from") or {}).get("username"),
            "old_status": (mcm.get("old_chat_member") or {}).get("status"),
            "new_status": (mcm.get("new_chat_member") or {}).get("status"),
        }

    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return None

    chat = msg.get("chat") or {}
    parsed = {
        "update_id": update_id,
        "chat_id": chat.get("id"),
        "chat_type": chat.get("type"),
        "chat_title": chat.get("title"),
        "user_id": (msg.get("from") or {}).get("id"),
        "username": (msg.get("from") or {}).get("username"),
        "message_id": msg.get("message_id"),
    }
    if "migrate_to_chat_id" in msg:
        # A group was upgraded to a supergroup and got a new chat id.
        parsed.update(kind="migrate", new_chat_id=msg["migrate_to_chat_id"])
    elif photos := msg.get("photo"):
        parsed.update(kind="photo", file_id=largest_photo(photos), text=msg.get("caption"))
    elif (doc := msg.get("document")) and str(doc.get("mime_type", "")).startswith("image/"):
        parsed.update(kind="photo", file_id=doc.get("file_id"), text=msg.get("caption"))
    elif "text" in msg:
        parsed.update(kind="text", text=msg["text"])
    else:
        parsed.update(kind="other")
    return parsed


def largest_photo(photos: list[dict]) -> str:
    """Telegram sends several sizes of one photo; pick the biggest for OCR."""
    best = max(photos, key=lambda p: (p.get("width", 0) * p.get("height", 0), p.get("file_size", 0)))
    return best["file_id"]


def display_name(u: dict) -> str:
    return f"@{u['username']}" if u.get("username") else f"user {u.get('user_id')}"
