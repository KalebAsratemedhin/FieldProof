#!/usr/bin/env bash
# End-to-end job flow through the real webhook and verify queue, using the fake verifier.
# Usage: scripts/e2e_job.sh [base_url]
# Needs a worker where Telegram user id 1 is in BOT_ADMIN_IDS (`make dev` sets this up locally).
# Uses a fake chat, so Telegram sends fail with "chat not found"; we assert on job state instead.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .dev.vars ] && { set -a; . ./.dev.vars; set +a; }
B="${1:-http://localhost:8787}"
# It needs the fake verifier and user 1 as bot admin, and it sends /setops from a fake chat:
# never point it at production.
if [[ $B != http://localhost* && $B != http://127.0.0.1* && -z ${E2E_ALLOW_REMOTE:-} ]]; then
  echo "e2e_job.sh is for a local 'make dev' worker (fake verifier, BOT_ADMIN_IDS=1)."
  echo "Set E2E_ALLOW_REMOTE=1 only for a disposable staging deployment configured that way."
  exit 2
fi
A="Authorization: Bearer $ADMIN_TOKEN"
CHAT=-$(( (RANDOM << 15) | RANDOM )); UID0=$(( (RANDOM << 15) | RANDOM )); N=0
ADMIN=1; ALICE=2; BOB=3; CODE=JOB-4242
pass=0; fail=0
check() { if eval "$2"; then echo "PASS  $1"; pass=$((pass+1)); else echo "FAIL  $1"; echo "      got: ${out:0:400}"; fail=$((fail+1)); fi; }

post() { curl -s -o /dev/null -w "%{http_code}" -X POST -H "X-Telegram-Bot-Api-Secret-Token: $WEBHOOK_SECRET" \
           -H "content-type: application/json" -d "$1" "$B/telegram/webhook"; }
bump() { N=$((N + 1)); ID=$((UID0 + N)); }  # must not run in a subshell
chat="{\"id\":$CHAT,\"type\":\"group\",\"title\":\"E2E\"}"
text() { bump; post "{\"update_id\":$ID,\"message\":{\"message_id\":$N,\"chat\":$chat,\"from\":{\"id\":$1,\"username\":\"u$1\"},\"text\":\"$2\"}}"; }
tap() { bump; post "{\"update_id\":$ID,\"callback_query\":{\"id\":\"cb$N\",\"from\":{\"id\":$1,\"username\":\"u$1\"},\"data\":\"$2\",\"message\":{\"message_id\":1,\"chat\":$chat}}}"; }
photo_json() { echo "{\"update_id\":$1,\"message\":{\"message_id\":$1,\"chat\":$chat,\"from\":{\"id\":$2,\"username\":\"u$2\"},\"photo\":[{\"file_id\":\"f$1\",\"width\":800,\"height\":600}],\"caption\":\"$3\"}}"; }
photo() { bump; post "$(photo_json "$ID" "$1" "${2:-}")"; }
job() { curl -s -H "$A" "$B/admin/jobs/$CHAT/${1:-$CODE}"; }
# Verification is async (queue -> verifier -> GroupDO), so wait until the job leaves "verifying".
settle() { for _ in $(seq 1 40); do out=$(job "${1:-$CODE}"); [[ $out != *'"status": "verifying"'* ]] && return 0; sleep 0.5; done; }

OPS=-$(( (RANDOM << 15) | RANDOM + 7 ))
ops_chat="{\"id\":$OPS,\"type\":\"supergroup\",\"title\":\"Ops\"}"
ops_text() { bump; post "{\"update_id\":$ID,\"message\":{\"message_id\":$N,\"chat\":$ops_chat,\"from\":{\"id\":$1,\"username\":\"u$1\"},\"text\":\"$2\"}}"; }
ops_tap() { bump; post "{\"update_id\":$ID,\"callback_query\":{\"id\":\"cb$N\",\"from\":{\"id\":$1,\"username\":\"u$1\"},\"data\":\"$2\",\"message\":{\"message_id\":9,\"chat\":$ops_chat}}}"; }
ops_text $ADMIN "/setops" >/dev/null
out=$(curl -s -H "$A" "$B/admin/groups/$OPS");            check "ops chat set"               '[[ $out == *"updates_seen\": 1"* ]]'

text $ADMIN "/register" >/dev/null
out=$(curl -s -H "$A" "$B/admin/groups/$CHAT");          check "admin registers group"      '[[ $out == *"\"registered\": true"* ]]'

text $ALICE "/newjob JOB-9999 nope" >/dev/null
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-9999");   check "non-admin can't create job"  '[[ $out == *"\"job\": null"* ]]'

text $ADMIN "/newjob install $CODE Meter install, 12 Elm St" >/dev/null
out=$(job);                                               check "job created, open"           '[[ $out == *"\"status\": \"open\""* ]]'

photo $ALICE >/dev/null
out=$(job);                                               check "photo before claim ignored"  '[[ $out == *"\"status\": \"open\""* ]]'

tap $ALICE "claim:$CODE" >/dev/null
out=$(job);                                               check "alice claims"                '[[ $out == *"\"claimed_by\": $ALICE"* && $out == *"in_progress"* ]]'

tap $BOB "claim:$CODE" >/dev/null
out=$(job);                                               check "bob can't steal it"          '[[ $out == *"\"claimed_by\": $ALICE"* ]]'

photo $BOB >/dev/null
out=$(job);                                               check "bob's photo ignored"         '[[ $out == *"\"step\": 0"* ]]'

bump; p=$(photo_json "$ID" $ALICE "")
for _ in 1 2 3 4 5; do post "$p" >/dev/null & done; wait
settle; out=$(job);                                               check "step 1 passed once (5x replay)" '[[ $out == *"\"step\": 1"* && $out == *"\"attempts\": 0"* ]]'

photo $ALICE >/dev/null
settle; out=$(job);                                               check "step 2 passed"               '[[ $out == *"\"step\": 2"* ]]'

photo $ALICE "nosign" >/dev/null
settle; out=$(job);                                               check "unsigned form fails"         '[[ $out == *"\"step\": 2"* && $out == *"\"attempts\": 1"* && $out == *"No handwritten signature"* ]]'

photo $ALICE "serial=SN-11111" >/dev/null
settle; out=$(job);                                               check "wrong serial fails"          '[[ $out == *"\"attempts\": 2"* && $out == *"match"* ]]'

photo $ALICE >/dev/null
settle; out=$(job);                                               check "good form -> verified"       '[[ $out == *"\"status\": \"verified\""* || $out == *forwarded* ]]'
check "audit trail recorded" '[[ $out == *job_created* && $out == *job_claimed* && $out == *step_failed* && $out == *job_verified* ]]'

text $ADMIN "/newjob install JOB-5000 second" >/dev/null
tap $ALICE "claim:JOB-5000" >/dev/null
for _ in 1 2 3; do photo $ALICE "blurry" >/dev/null; settle JOB-5000; done
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-5000");   check "3 failures -> needs review"  '[[ $out == *needs_review* ]]'
tap $BOB "rv:a:$CHAT:JOB-5000" >/dev/null   # review buttons pressed outside the ops chat: refused
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-5000");   check "review only from ops chat"   '[[ $out == *needs_review* ]]'
ops_tap 4 "rv:a:$CHAT:JOB-5000" >/dev/null
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-5000");   check "ops approve -> step 2"       '[[ $out == *in_progress* && $out == *"\"step\": 1"* && $out == *review_approved* ]]'
ops_tap 4 "rv:a:$CHAT:JOB-5000" >/dev/null
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-5000");   check "double approve is a no-op"   '[[ $out == *"\"step\": 1"* ]]'
for _ in 1 2 3; do photo $ALICE "blurry" >/dev/null; settle JOB-5000; done
ops_tap 4 "rv:r:$CHAT:JOB-5000" >/dev/null
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-5000");   check "ops reject -> retake step 2" '[[ $out == *in_progress* && $out == *"\"step\": 1"* && $out == *"\"attempts\": 0"* ]]'
text $ADMIN "/reset JOB-5000" >/dev/null
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-5000");   check "admin reset -> open"         '[[ $out == *"\"status\": \"open\""* && $out == *job_reset* ]]'

text $ADMIN "/newjob install JOB-6000 third" >/dev/null
tap $BOB "claim:JOB-6000" >/dev/null
tap $BOB "release:JOB-6000" >/dev/null
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-6000");   check "claim + release -> open"     '[[ $out == *"\"status\": \"open\""* && $out == *"\"claimed_by\": null"* ]]'
text $ADMIN "/cancel JOB-6000" >/dev/null
out=$(curl -s -H "$A" "$B/admin/jobs/$CHAT/JOB-6000");   check "admin cancels"               '[[ $out == *cancelled* ]]'

# Typed claim
text $ADMIN "/newjob install JOB-8000 typed claim" >/dev/null
text $BOB "/claim job-8000" >/dev/null
out=$(job JOB-8000);                                      check "/claim JOB-ID claims it"     '[[ $out == *in_progress* && $out == *"\"claimed_by\": '"$BOB"'"* ]]'
text $ALICE "/claim JOB-8000" >/dev/null
out=$(job JOB-8000);                                      check "/claim can't steal it"       '[[ $out == *"\"claimed_by\": '"$BOB"'"* ]]'

# Job type picker: /newjob with no type asks with buttons; only the asker can pick.
text $ADMIN "/newjob JOB-7000 Leak at 5 Oak Ave" >/dev/null; PICKER=$ID
out=$(job JOB-7000);                                      check "no type -> picker, no job yet" '[[ $out == *"\"job\": null"* ]]'
tap $BOB "nj:repair:$PICKER" >/dev/null
out=$(job JOB-7000);                                      check "only the asker can pick"     '[[ $out == *"\"job\": null"* ]]'
tap $ADMIN "nj:repair:$PICKER" >/dev/null
out=$(job JOB-7000);                                      check "pick repair -> job created"  '[[ $out == *"\"job_type\": \"repair\""* && $out == *"Leak at 5 Oak Ave"* ]]'
tap $ADMIN "nj:site_inspection:$PICKER" >/dev/null
out=$(job JOB-7000);                                      check "second tap does nothing"     '[[ $out == *"\"job_type\": \"repair\""* ]]'
text $ADMIN "/newjob inspection JOB-7001" >/dev/null
out=$(job JOB-7001);                                      check "type word skips the picker"  '[[ $out == *site_inspection* ]]'

echo "---- $pass passed, $fail failed"
[ "$fail" -eq 0 ]
