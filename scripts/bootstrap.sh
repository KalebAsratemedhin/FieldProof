#!/usr/bin/env bash
# One-command setup on a fresh Cloudflare account. Safe to re-run: every step is idempotent.
#
#   1. fill in .dev.vars (BOT_TOKEN, GEMINI_API_KEY; WEBHOOK_SECRET/ADMIN_TOKEN are generated if left as placeholders)
#   2. npx wrangler login
#   3. make bootstrap
#
# Creates the D1 database and queues, applies migrations, deploys, uploads secrets,
# points the Telegram webhook at the worker, and runs the smoke test.
set -euo pipefail
cd "$(dirname "$0")/.."
export WRANGLER_HIDE_BANNER=true
W="npx --yes wrangler"
step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

[ -f .dev.vars ] || { cp .dev.vars.example .dev.vars; echo "Created .dev.vars: fill in BOT_TOKEN and GEMINI_API_KEY, then re-run."; exit 1; }

step "Secrets in .dev.vars"
for k in WEBHOOK_SECRET ADMIN_TOKEN; do
  if grep -qE "^$k=(replace-with.*)?$" .dev.vars; then
    v=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
    sed -i.bak "s|^$k=.*|$k=$v|" .dev.vars && rm -f .dev.vars.bak
    echo "generated $k"
  fi
done
set -a; . ./.dev.vars; set +a
for k in BOT_TOKEN GEMINI_API_KEY; do
  v="${!k:-}"; [[ -n $v && $v != replace-with* ]] || { echo "Set $k in .dev.vars first."; exit 1; }
done
echo "ok (values not shown)"

step "Cloudflare login"
$W whoami 2>/dev/null | grep -q "associated with" || { echo "Run: npx wrangler login"; exit 1; }

step "D1 database 'fieldproof'"
db_id=$($W d1 list --json | python3 -c "import json,sys; print(next((d['uuid'] for d in json.load(sys.stdin) if d['name']=='fieldproof'), ''))")
if [ -z "$db_id" ]; then
  db_id=$($W d1 create fieldproof 2>&1 | grep -oE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | head -1)
  echo "created $db_id"
else
  echo "exists $db_id"
fi
sed -i.bak -E "s|^database_id = \"[^\"]*\"|database_id = \"$db_id\"|" wrangler.toml && rm -f wrangler.toml.bak

step "Queues"
existing=$($W queues list 2>/dev/null || true)
for q in fieldproof-verify fieldproof-verify-dlq; do
  if grep -qE "(^|[^a-z-])$q([^a-z-]|$)" <<<"$existing"; then
    echo "exists $q"
  else
    $W queues create "$q" >/dev/null && echo "created $q"
  fi
done

step "Migrations + deploy"
make deploy | tee /dev/stderr > "${TMPDIR:-/tmp}/fieldproof-deploy.log"
url="${WORKER_URL:-$(grep -oE 'https://fieldproof\.[a-z0-9-]+\.workers\.dev' "${TMPDIR:-/tmp}/fieldproof-deploy.log" | head -1)}"
[ -n "$url" ] || { echo "Couldn't find the worker URL in the deploy output; re-run with WORKER_URL=https://..."; exit 1; }

step "Worker secrets"
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
python3 - "$tmp" <<'PY'
import json, os, sys
keys = ["BOT_TOKEN", "WEBHOOK_SECRET", "GEMINI_API_KEY", "ADMIN_TOKEN"]
json.dump({k: os.environ[k] for k in keys}, open(sys.argv[1], "w"))
PY
$W secret bulk "$tmp" | grep -iE "success|error" || true

step "Telegram webhook"
uv run python scripts/set_webhook.py "$url"

step "Smoke test"
sleep 3
bash scripts/smoke.sh "$url"

cat <<EOF

Done. Next, in Telegram:
  • add the bot to a work group, then send /register (as a group admin)
  • add it to your ops group, then send /setops there
  • /newjob JOB-1042 Meter install — tap Claim — send the photos
EOF
