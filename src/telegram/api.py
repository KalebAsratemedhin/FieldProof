"""Telegram Bot API calls (need the Workers runtime for `fetch`)."""

API = "https://api.telegram.org"


class TelegramError(Exception):
    def __init__(self, status: int, data: dict):
        super().__init__(f"telegram {status}: {data.get('description', data)}")
        self.status = status
        self.data = data

    @property
    def retryable(self) -> bool:
        # 429 (rate limited) and 5xx are worth retrying; 4xx like "chat not found" are not.
        return self.status == 429 or self.status >= 500


async def call(token: str, method: str, payload: dict) -> dict:
    from infra.http import post_json

    status, data = await post_json(f"{API}/bot{token}/{method}", payload)
    if status != 200 or not data.get("ok"):
        raise TelegramError(status, data)
    return data["result"]


async def send_message(token: str, chat_id: int, text: str, reply_to: int | None = None) -> dict:
    payload = {"chat_id": chat_id, "text": text[:4096], "link_preview_options": {"is_disabled": True}}
    if reply_to:
        payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    return await call(token, "sendMessage", payload)


async def get_chat_member_status(token: str, chat_id: int, user_id: int) -> str:
    result = await call(token, "getChatMember", {"chat_id": chat_id, "user_id": user_id})
    return result.get("status", "")


async def download_file(token: str, file_id: str) -> tuple[bytes, str]:
    from infra.http import get_bytes

    info = await call(token, "getFile", {"file_id": file_id})
    status, data, content_type = await get_bytes(f"{API}/file/bot{token}/{info['file_path']}")
    if status != 200:
        raise TelegramError(status, {"description": "file download failed"})
    if content_type in ("application/octet-stream", ""):
        content_type = "image/png" if info["file_path"].endswith(".png") else "image/jpeg"
    return data, content_type
