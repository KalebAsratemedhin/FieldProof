"""Point the Telegram bot at the deployed Worker and register its command menu.

Usage: uv run python scripts/set_webhook.py https://fieldproof.<you>.workers.dev
Reads BOT_TOKEN and WEBHOOK_SECRET from the environment or .dev.vars.
"""

import json
import os
import sys
import urllib.request
from pathlib import Path


def load_vars() -> dict:
    values = {}
    path = Path(__file__).resolve().parent.parent / ".dev.vars"
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"')
    values.update({k: v for k, v in os.environ.items() if k in ("BOT_TOKEN", "WEBHOOK_SECRET")})
    return values


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    base = sys.argv[1].rstrip("/")
    v = load_vars()
    payload = {
        "url": f"{base}/telegram/webhook",
        "secret_token": v["WEBHOOK_SECRET"],
        "allowed_updates": ["message", "edited_message", "callback_query", "my_chat_member"],
        "drop_pending_updates": True,
    }
    api = f"https://api.telegram.org/bot{v['BOT_TOKEN']}"
    req = urllib.request.Request(
        f"{api}/setWebhook",
        data=json.dumps(payload).encode(),
        headers={"content-type": "application/json"},
    )
    print(json.load(urllib.request.urlopen(req)))
    commands = [
        {"command": "newjob", "description": "Post a job: /newjob [install/inspection/repair] [JOB-ID] [title]"},
        {"command": "jobs", "description": "Jobs in progress and open (/jobs all: incl. finished)"},
        {"command": "claim", "description": "Take a job: /claim JOB-1042"},
        {"command": "release", "description": "Give back the job you claimed"},
        {"command": "cancel", "description": "Cancel a job: /cancel JOB-1042"},
        {"command": "reset", "description": "Put a stuck job back to open: /reset JOB-1042 (admins)"},
        {"command": "setops", "description": "Make this chat the ops chat (admins)"},
        {"command": "register", "description": "Enable FieldProof in this group (admins)"},
        {"command": "unregister", "description": "Disable FieldProof in this group (admins)"},
        {"command": "status", "description": "Show this group's status"},
        {"command": "ping", "description": "Check the bot is alive"},
        {"command": "help", "description": "How to use the bot"},
    ]
    req = urllib.request.Request(
        f"{api}/setMyCommands",
        data=json.dumps({"commands": commands}).encode(),
        headers={"content-type": "application/json"},
    )
    print("setMyCommands:", json.load(urllib.request.urlopen(req)))
    print(json.dumps(json.load(urllib.request.urlopen(f"{api}/getWebhookInfo")), indent=2))


if __name__ == "__main__":
    main()
