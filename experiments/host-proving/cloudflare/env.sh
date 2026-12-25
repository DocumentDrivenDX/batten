#!/usr/bin/env bash
need() {
  if [ -z "${!1:-}" ]; then
    echo "error: $1 is not set" >&2
    return 1
  fi
}

need CF_ACCOUNT_ID
need CF_API_TOKEN
need NEON_API_KEY
need OUTSIDE_EMAIL

NAME_PREFIX="${NAME_PREFIX:-bhp}"
WORKER_NAME="${NAME_PREFIX}-host"
LOCAL_IMAGE="${LOCAL_IMAGE:-batten-host-proving}"
IMAGE_TAG="proof"
NEON_REGION="${NEON_REGION:-aws-us-east-1}"
SLEEP_AFTER="${SLEEP_AFTER:-5m}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_DIR="$HERE/.state"
export CLOUDFLARE_ACCOUNT_ID="$CF_ACCOUNT_ID"
export CLOUDFLARE_API_TOKEN="$CF_API_TOKEN"

cf() {
  local method="$1" path="$2" body="${3:-}" out
  if [ -n "$body" ]; then
    out="$(curl -sS -X "$method" -H "Authorization: Bearer $CF_API_TOKEN" -H 'Content-Type: application/json' \
      --data "$body" "https://api.cloudflare.com/client/v4/accounts/$CF_ACCOUNT_ID$path")"
  else
    out="$(curl -sS -X "$method" -H "Authorization: Bearer $CF_API_TOKEN" \
      "https://api.cloudflare.com/client/v4/accounts/$CF_ACCOUNT_ID$path")"
  fi
  printf '%s' "$out"
  python3 -c 'import json,sys; sys.exit(0 if json.loads(sys.argv[1]).get("success") else 1)' "$out"
}

neon() {
  local method="$1" path="$2" body="${3:-}"
  if [ -n "$body" ]; then
    curl -fsS -X "$method" -H "Authorization: Bearer $NEON_API_KEY" -H 'Content-Type: application/json' \
      --data "$body" "https://console.neon.tech/api/v2$path"
  else
    curl -fsS -X "$method" -H "Authorization: Bearer $NEON_API_KEY" "https://console.neon.tech/api/v2$path"
  fi
}

wr() { (cd "$HERE/worker" && npx --no-install wrangler "$@"); }

jget() { python3 -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1]))' "$1"; }
