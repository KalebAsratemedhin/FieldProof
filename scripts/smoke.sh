#!/usr/bin/env bash
# End-to-end smoke test. Usage: scripts/smoke.sh [base_url]   (default http://localhost:8787)
# Needs ADMIN_TOKEN and WEBHOOK_SECRET (read from .dev.vars if present).
# Uses fake chat ids, so Telegram replies fail with "chat not found"; the bot must shrug that off.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .dev.vars ] && { set -a; . ./.dev.vars; set +a; }
B="${1:-http://localhost:8787}"
A="Authorization: Bearer $ADMIN_TOKEN"
pass=0; fail=0
check() { if eval "$2"; then echo "PASS  $1"; pass=$((pass+1)); else echo "FAIL  $1"; echo "      got: ${out:0:300}"; fail=$((fail+1)); fi; }
hook() { curl -s -o /dev/null -w "%{http_code}" -X POST -H "X-Telegram-Bot-Api-Secret-Token: $WEBHOOK_SECRET" \
           -H "content-type: application/json" -d "$1" "$B/telegram/webhook"; }

out=$(curl -s "$B/health");                 check "health"                 '[[ $out == *"\"ok\": true"* ]]'
out=$(curl -s "$B/status");                 check "status needs auth"      '[[ $out == *unauthorized* ]]'
out=$(curl -s -H "$A" "$B/status");         check "status with auth"       '[[ $out == *groups_active* ]]'
out=$(curl -s -X POST -H "X-Telegram-Bot-Api-Secret-Token: wrong" -d '{}' "$B/telegram/webhook")
check "webhook rejects bad secret" '[[ $out == *forbidden* ]]'

chat=-$(( (RANDOM << 15) | RANDOM ))
uid=$(( (RANDOM << 15) | RANDOM ))
upd="{\"update_id\":$uid,\"message\":{\"message_id\":1,\"chat\":{\"id\":$chat,\"type\":\"group\"},\"from\":{\"id\":1},\"text\":\"/ping\"}}"

out=$(hook "$upd");                          check "webhook accepts update" '[[ $out == 200 ]]'
out=$(curl -s -H "$A" "$B/admin/groups/$chat")
check "group DO saw it once" '[[ $out == *"\"updates_seen\": 1"* ]]'

# Telegram redelivers + concurrent duplicates: 10 parallel copies of the same update.
for _ in $(seq 1 10); do hook "$upd" > /dev/null & done; wait
out=$(curl -s -H "$A" "$B/admin/groups/$chat")
check "replay storm x10 -> still processed once" '[[ $out == *"\"updates_seen\": 1"* ]]'

upd2="${upd/\"update_id\":$uid/\"update_id\":$((uid + 1))}"
hook "$upd2" > /dev/null
out=$(curl -s -H "$A" "$B/admin/groups/$chat")
check "next update processed" '[[ $out == *"\"updates_seen\": 2"* ]]'

out=$(curl -s -H "$A" "$B/admin/groups/$chat")
check "unregistered by default" '[[ $out == *"\"registered\": false"* ]]'

echo "---- $pass passed, $fail failed"
[ "$fail" -eq 0 ]
