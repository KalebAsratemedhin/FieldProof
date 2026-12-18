"""Decide what to do with an update. Pure: no I/O, no Cloudflare imports.

`route()` returns an action name plus data; the GroupDO carries it out. Keeping the decision
separate from the side effects makes every branch unit-testable.
"""

import re
from dataclasses import dataclass

from core import job_types, texts

GROUP_TYPES = {"group", "supergroup"}
ADMIN_STATUSES = {"creator", "administrator"}
MEMBER_STATUSES = {"member", "administrator", "creator", "restricted"}


@dataclass(frozen=True)
class Command:
    name: str
    args: str


def parse_command(text: str | None, bot_username: str) -> Command | None:
    """'/register@fieldproof_bot foo' -> Command('register', 'foo').

    Commands addressed to a different bot (`/help@otherbot`) are ignored.
    """
    if not text or not text.startswith("/"):
        return None
    head, _, args = text.strip().partition(" ")
    if "\n" in head:
        head, _, rest = head.partition("\n")
        args = f"{rest} {args}".strip()
    name, _, target = head[1:].partition("@")
    if not name:
        return None
    if target and target.lower() != bot_username.lower():
        return None
    return Command(name.lower(), args.strip())


JOB_COMMANDS = {"newjob", "jobs", "claim", "cancel", "release", "reset"}
SETUP_COMMANDS = {"register", "unregister", "status", "setops"}
GROUP_COMMANDS = SETUP_COMMANDS | JOB_COMMANDS
JOB_CODE_RE = re.compile(r"[A-Z]{2,10}-\d{2,10}")


def route(u: dict, registered: bool, bot_username: str, echo: bool = False) -> tuple[str, dict]:
    kind = u.get("kind")
    is_group = u.get("chat_type") in GROUP_TYPES

    if kind == "membership":
        joined = u.get("new_status") in MEMBER_STATUSES and u.get("old_status") not in MEMBER_STATUSES
        left = u.get("new_status") in {"left", "kicked"}
        if joined and is_group:
            return "bot_added", {}
        if left:
            return "bot_removed", {}
        return "ignore", {}

    if kind == "migrate":
        return "migrate", {"new_chat_id": u["new_chat_id"]}

    if kind == "callback":
        if (u.get("data") or "").startswith("rv:"):  # ops review buttons: the ops chat needn't be registered
            parts = u["data"].split(":")
            if len(parts) == 4 and parts[1] in ("a", "r") and parts[2].lstrip("-").isdigit():
                return "cb_review", {"approve": parts[1] == "a", "chat_id": int(parts[2]), "code": parts[3]}
            return "callback_ignore", {}
        if (u.get("data") or "").startswith("nj:"):  # job type picker: nj:<type key | x>:<picker id>
            parts = u["data"].split(":")
            if registered and len(parts) == 3 and parts[2].isdigit():
                return "cb_newjob", {"job_type": None if parts[1] == "x" else parts[1], "picker": parts[2]}
            return "callback_ignore", {}
        action, _, code = (u.get("data") or "").partition(":")
        if not registered or action not in ("claim", "release") or not code:
            return "callback_ignore", {}
        return f"cb_{action}", {"code": code}

    cmd = parse_command(u.get("text"), bot_username) if kind == "text" else None
    if cmd:
        if cmd.name in ("start", "help"):
            return "reply", {"text": texts.HELP_GROUP if is_group else texts.HELP_PRIVATE}
        if cmd.name == "ping":
            return "ping", {}
        if cmd.name not in GROUP_COMMANDS:
            return "ignore", {}  # unknown command: may belong to another bot in the group
        if not is_group:
            return "reply", {"text": texts.GROUP_ONLY}
        if cmd.name in SETUP_COMMANDS:
            return cmd.name, {}
        if not registered:
            return "reply", {"text": texts.NOT_REGISTERED}
        if cmd.name == "newjob":
            return "newjob", parse_newjob_args(cmd.args)
        if cmd.name in ("claim", "cancel", "release", "reset"):
            code = cmd.args.split()[0].upper() if cmd.args else None
            return cmd.name, {"code": code}
        if cmd.name == "jobs":
            return "jobs", {"all": cmd.args.strip().lower() in ("all", "done", "history")}
        return cmd.name, {}

    if not is_group:
        return ("reply", {"text": texts.HELP_PRIVATE}) if kind == "text" else ("ignore", {})
    if not registered:
        return "ignore", {}
    if kind == "photo":
        return "photo", {}
    if kind == "text" and echo:
        return "echo", {}
    return "ignore", {}


def parse_newjob_args(args: str) -> dict:
    """'/newjob [type] [JOB-1042] [title]'. Every part is optional:
    '/newjob repair JOB-2001 Leak at 5 Oak Ave' -> job_type repair, code JOB-2001, title.
    With no type the bot asks with buttons (if there's more than one type)."""
    rest = args.strip()
    job_type = None
    first, _, tail = rest.partition(" ")
    if first and (found := job_types.find(first)):
        job_type, rest = found, tail.strip()
    first, _, tail = rest.partition(" ")
    if first and JOB_CODE_RE.fullmatch(first.upper()):
        return {"job_type": job_type, "code": first.upper(), "title": tail.strip()}
    return {"job_type": job_type, "code": None, "title": rest}


def can_manage_group(member_status: str, user_id: int | None, bot_admin_ids: set[int]) -> bool:
    return member_status in ADMIN_STATUSES or (user_id is not None and user_id in bot_admin_ids)


def parse_id_list(raw: str | None) -> set[int]:
    out = set()
    for part in (raw or "").replace(" ", "").split(","):
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out
