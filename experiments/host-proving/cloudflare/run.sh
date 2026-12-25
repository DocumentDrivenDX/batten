#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/env.sh"

SLEEP_WAIT_SECONDS="${SLEEP_WAIT_SECONDS:-600}"
CA_PATH="/etc/ssl/certs/ca-certificates.crt"
DB_ROLE="batten_app_login"
STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RESULT="$HERE/results/cloudflare-$STAMP.json"
CRIT="$(mktemp)"
mkdir -p "$HERE/results" "$STATE_DIR"
trap 'rm -f "$CRIT"' EXIT

crit() {
  python3 - "$CRIT" "$1" "$2" "$3" "$4" <<'PY'
import json, sys
path, cid, passed, measured, note = sys.argv[1:]
try:
    m = json.loads(measured)
except ValueError:
    m = measured
p = {"true": True, "false": False}.get(passed)
open(path, "a").write(json.dumps({"id": cid, "pass": p, "measured": m, "note": note}) + "\n")
PY
}

client() {
  local rc=0
  CLIENT_OUT="$(python3 "$HERE/../tools/proof_client.py" "$@")" || rc=$?
  CLIENT_RC=$rc
}

passfail() { if [ "$1" -eq 0 ]; then echo true; else echo false; fi; }

for tool in docker npm openssl curl python3; do command -v "$tool" >/dev/null || { echo "error: $tool is required" >&2; exit 1; }; done
docker image inspect "$LOCAL_IMAGE" >/dev/null 2>&1 || { echo "error: build local image $LOCAL_IMAGE first" >&2; exit 1; }
(cd "$HERE/worker" && npm install --no-audit --no-fund >/dev/null)

neon_existing="$(neon GET "/projects?limit=400" | jget "len([p for p in d['projects'] if p['name']=='$NAME_PREFIX'])")"
[ "$neon_existing" = 0 ] || { echo "error: Neon project $NAME_PREFIX exists; run teardown.sh --yes first" >&2; exit 1; }

echo "== Neon project (PostgreSQL 18, region $NEON_REGION)"
PROJECT="$(neon POST /projects "{\"project\":{\"name\":\"$NAME_PREFIX\",\"pg_version\":18,\"region_id\":\"$NEON_REGION\"}}")"
PG_HOST="$(printf '%s' "$PROJECT" | jget "d['connection_uris'][0]['connection_parameters']['host']")"
OWNER="$(printf '%s' "$PROJECT" | jget "d['connection_uris'][0]['connection_parameters']['role']")"
OWNER_PW="$(printf '%s' "$PROJECT" | jget "d['connection_uris'][0]['connection_parameters']['password']")"
DB_NAME="$(printf '%s' "$PROJECT" | jget "d['connection_uris'][0]['connection_parameters']['database']")"
case "$PG_HOST" in *-pooler*) echo "error: got a pooled host $PG_HOST" >&2; exit 1;; esac
APP_PW="$(openssl rand -hex 24)"

psql_owner() {
  docker run --rm -i -e PGPASSWORD="$OWNER_PW" -e PGSSLMODE=verify-full -e PGSSLROOTCERT=system \
    postgres:18-alpine psql -h "$PG_HOST" -U "$OWNER" -d "$DB_NAME" -v ON_ERROR_STOP=1 -At
}
echo "CREATE ROLE $DB_ROLE LOGIN NOCREATEROLE NOSUPERUSER NOCREATEDB NOBYPASSRLS PASSWORD '$APP_PW';" | psql_owner
FLAGS="$(echo "SELECT rolsuper, rolcreaterole, rolbypassrls FROM pg_roles WHERE rolname='$DB_ROLE';" | psql_owner)"
[ "$FLAGS" = "f|f|f" ] || { echo "error: runtime role flags are $FLAGS" >&2; exit 1; }

PROVISION_DSN="postgresql://$OWNER:$OWNER_PW@$PG_HOST/$DB_NAME?sslmode=verify-full&sslrootcert=$CA_PATH"
RUNTIME_DSN="postgresql://$DB_ROLE:$APP_PW@$PG_HOST/$DB_NAME?sslmode=verify-full&sslrootcert=$CA_PATH"

echo "== Provision from the laptop against $PG_HOST with verify-full"
prc=0
POUT="$(docker run --rm --platform linux/amd64 -e BATTEN_PROVISION_DATABASE_URL="$PROVISION_DSN" -e BATTEN_RUNTIME_ROLE="$DB_ROLE" \
  "$LOCAL_IMAGE" provision 2>&1)" || prc=$?
echo "$POUT" | sed -e "s/$OWNER_PW/[redacted]/g" | tail -5
crit verify_full "$(passfail "$prc")" "{\"host\":\"$PG_HOST\",\"exit\":$prc,\"runtime_role_flags\":\"$FLAGS\"}" \
  "Neon serves a certificate from a public CA, so the Debian system roots in the image ($CA_PATH) are the trust store; no CA file is shipped. Role flags are superuser|createrole|bypassrls."
[ "$prc" -eq 0 ] || { echo "provision failed; see results" >&2; fi_fail=1; }

echo "== Image push"
docker tag "$LOCAL_IMAGE" "$WORKER_NAME:$IMAGE_TAG"
wr containers push "$WORKER_NAME:$IMAGE_TAG"
IMAGE_URI="registry.cloudflare.com/$CF_ACCOUNT_ID/$WORKER_NAME:$IMAGE_TAG"
sed -e "s#__IMAGE__#$IMAGE_URI#" -e "s#\"name\": \"bhp-host\"#\"name\": \"$WORKER_NAME\"#" \
  "$HERE/worker/wrangler.jsonc" > "$HERE/worker/wrangler.deploy.jsonc"

SUBDOMAIN="$(cf GET /workers/subdomain | jget "d['result']['subdomain']")"
HOST="$WORKER_NAME.$SUBDOMAIN.workers.dev"
ORIGIN="https://$HOST"

deploy() {
  wr deploy --config wrangler.deploy.jsonc --var "BATTEN_APP_ORIGIN:$ORIGIN" --var "ENABLE_INTERNET:$1" --var "SLEEP_AFTER:$SLEEP_AFTER"
}

echo "== Deploy (internet on), then secrets"
deploy true
HOST_MATERIAL="$(openssl rand -base64 64 | tr '+/' '-_' | tr -d '=\n')"
INVITES="{\"$OUTSIDE_EMAIL\":\"ana@example.org\""
[ -z "${OUTSIDE_EMAIL_2:-}" ] || INVITES="$INVITES,\"$OUTSIDE_EMAIL_2\":\"ben@example.org\""
INVITES="$INVITES}"
printf '%s' "$RUNTIME_DSN" | wr secret put BATTEN_DATABASE_URL --config wrangler.deploy.jsonc
printf '%s' "$HOST_MATERIAL" | wr secret put BATTEN_HOST_MATERIAL --config wrangler.deploy.jsonc
printf '%s' "$INVITES" | wr secret put PROOF_INVITES --config wrangler.deploy.jsonc

echo "== Access"
OTP_ID="$(cf GET /access/identity_providers | jget "next((i['id'] for i in d['result'] if i['type']=='onetimepin'), '')")"
if [ -z "$OTP_ID" ]; then
  OTP_ID="$(cf POST /access/identity_providers "{\"name\":\"$NAME_PREFIX-otp\",\"type\":\"onetimepin\",\"config\":{}}" | jget "d['result']['id']")"
  echo "$OTP_ID" > "$STATE_DIR/otp_created"
fi
EMAILS="{\"email\":{\"email\":\"$OUTSIDE_EMAIL\"}}"
[ -z "${OUTSIDE_EMAIL_2:-}" ] || EMAILS="$EMAILS,{\"email\":{\"email\":\"$OUTSIDE_EMAIL_2\"}}"
POLICY_ID="$(cf POST /access/policies "{\"name\":\"$WORKER_NAME-allow\",\"decision\":\"allow\",\"include\":[$EMAILS]}" | jget "d['result']['id']")"
cf POST /access/apps "{\"name\":\"$WORKER_NAME\",\"domain\":\"$HOST\",\"type\":\"self_hosted\",\"session_duration\":\"24h\",\"allowed_idps\":[\"$OTP_ID\"],\"auto_redirect_to_identity\":true,\"policies\":[\"$POLICY_ID\"]}" >/dev/null

AUTH=()
KIND=none
if [ -n "${ACCESS_SERVICE_TOKEN_ID:-}" ] && [ -n "${ACCESS_SERVICE_TOKEN_SECRET:-}" ]; then
  AUTH=(--header "CF-Access-Client-Id=$ACCESS_SERVICE_TOKEN_ID" --header "CF-Access-Client-Secret=$ACCESS_SERVICE_TOKEN_SECRET")
  KIND=token
elif [ -n "${ACCESS_COOKIE:-}" ]; then
  AUTH=(--header "Cookie=CF_Authorization=$ACCESS_COOKIE")
  KIND=cookie
elif [ -t 0 ]; then
  echo "Open $ORIGIN in a browser, sign in as $OUTSIDE_EMAIL with the emailed PIN, then paste the CF_Authorization cookie value (empty to skip):"
  read -r -s ACCESS_COOKIE
  if [ -n "$ACCESS_COOKIE" ]; then AUTH=(--header "Cookie=CF_Authorization=$ACCESS_COOKIE"); KIND=cookie; fi
fi

unauth="$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$ORIGIN/_proof/healthz" || true)"
echo "unauthenticated status: $unauth; auth kind: $KIND"

skip() { crit "$1" null "{\"auth\":\"$KIND\"}" "$2"; }

if [ "$KIND" = none ]; then
  for c in wheels_import unshare_probe access_jwt_maps sse_300 sleep_to_first_byte internet_false_tcp; do
    skip "$c" "Not measured: no Access cookie or service token supplied. Set ACCESS_COOKIE after a PIN sign-in, or ACCESS_SERVICE_TOKEN_ID and ACCESS_SERVICE_TOKEN_SECRET."
  done
  skip rls "Not measured: needs two signed-in identities."
else
  echo "== probe"
  client probe --url "$ORIGIN/_proof/probe" "${AUTH[@]}"
  crit wheels_import "$(passfail "$CLIENT_RC")" "$CLIENT_OUT" "Container probe output through Access, Worker and Durable Object."
  crit unshare_probe "$(passfail "$CLIENT_RC")" "$CLIENT_OUT" "Same probe output; read the unshare field verbatim."

  echo "== whoami"
  client whoami --url "$ORIGIN/_proof/whoami" "${AUTH[@]}"
  if [ "$KIND" = token ]; then
    crit access_jwt_maps null "{\"unauthenticated_status\":\"$unauth\",\"whoami\":$CLIENT_OUT}" "Service token JWT carries no email: this path proves only that Access admits the request and it reaches the container."
  else
    crit access_jwt_maps "$(passfail "$CLIENT_RC")" "{\"unauthenticated_status\":\"$unauth\",\"whoami\":$CLIENT_OUT}" "Access JWT mapped to an invited person by the shim; unauthenticated status shows Access in front."
  fi

  echo "== rls"
  if [ "$KIND" = cookie ] && [ -n "${OUTSIDE_EMAIL_2:-}" ] && [ -n "${ACCESS_COOKIE_2:-}" ]; then
    client rls --url "$ORIGIN" --as-ana "Cookie=CF_Authorization=$ACCESS_COOKIE" --as-ben "Cookie=CF_Authorization=$ACCESS_COOKIE_2"
    crit rls "$(passfail "$CLIENT_RC")" "$CLIENT_OUT" "Two Access identities mapped to ana and ben."
  else
    skip rls "Not measured: needs cookie auth plus OUTSIDE_EMAIL_2 and ACCESS_COOKIE_2."
  fi

  echo "== sse 330s"
  client sse --url "$ORIGIN/_proof/sse?seconds=330" --seconds 330 "${AUTH[@]}"
  crit sse_300 "$(passfail "$CLIENT_RC")" "$CLIENT_OUT" "Through Access, Worker and Durable Object; SLEEP_AFTER=$SLEEP_AFTER is shorter than the stream, so this also shows whether an open stream keeps the container awake."

  echo "== sleep to first byte"
  vals=()
  ok=true
  for i in 1 2 3; do
    echo "waiting $SLEEP_WAIT_SECONDS s"
    sleep "$SLEEP_WAIT_SECONDS"
    client firstbyte --url "$ORIGIN/_proof/healthz" "${AUTH[@]}"
    [ "$CLIENT_RC" -eq 0 ] || ok=false
    vals+=("$CLIENT_OUT")
  done
  crit sleep_to_first_byte "$ok" "[$(IFS=,; echo "${vals[*]}")]" "First byte after waiting $SLEEP_WAIT_SECONDS s past a $SLEEP_AFTER sleepAfter; each value includes container cold start."

  echo "== internet off"
  deploy false
  status_of() {
    python3 - "$1" "$KIND" "${ACCESS_COOKIE:-}" "${ACCESS_SERVICE_TOKEN_ID:-}" "${ACCESS_SERVICE_TOKEN_SECRET:-}" <<'PY'
import sys, urllib.request, urllib.error
url, kind, cookie, tid, tsec = sys.argv[1:]
h = {"Cookie": "CF_Authorization=" + cookie} if kind == "cookie" else {"CF-Access-Client-Id": tid, "CF-Access-Client-Secret": tsec}
try:
    print(urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=240).status)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception as e:
    print(type(e).__name__)
PY
  }
  hz="$(status_of "$ORIGIN/_proof/healthz")"
  session="$(status_of "$ORIGIN/api/session")"
  conn=false
  [ "$hz" = 200 ] && [ "$session" != 502 ] && [ "$session" != 500 ] && [ "$session" != 504 ] && conn=true
  crit internet_false_tcp "$conn" "{\"healthz_status\":\"$hz\",\"api_session_status\":\"$session\"}" "enableInternet=false: only HTTP and HTTPS intercepts can leave the container per the Containers docs, so direct TCP to Neon is expected to fail (pass false). Read the container logs in the dashboard or wrangler tail for the start-check failure; the session call needs the database."
fi

python3 - "$CRIT" "$RESULT" "$STARTED" <<'PY'
import json, sys, datetime
crit_path, out, started = sys.argv[1:]
criteria = [json.loads(l) for l in open(crit_path)]
doc = {"platform": "cloudflare", "started": started,
       "finished": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
       "criteria": criteria, "cost_note": "See COSTS.md; one day is about 0.2 to 0.4 USD plus the Workers Paid plan if not already held."}
json.dump(doc, open(out, "w"), indent=2)
PY
echo "Results: $RESULT"
echo "Remove everything with: $HERE/teardown.sh --yes"
[ -z "${fi_fail:-}" ] || exit 1
