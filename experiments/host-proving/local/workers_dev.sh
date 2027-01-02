#!/usr/bin/env bash
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/.." && pwd)"
worker="$root/cloudflare/worker"
image="${IMAGE:-batten-host-proving:amd64}"
prefix="${NAME_PREFIX:-bhp-wdev}"
origin_host="desk.example.org"
pg_port="${PG_PORT:-15432}"
dev_port="${DEV_PORT:-18787}"
sse_seconds="${SSE_SECONDS:-330}"
work="$(mktemp -d)"
mkdir -p "$here/results"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$here/results/workers-dev-$stamp.json"
criteria="$work/criteria.jsonl"
: > "$criteria"
dev_pid=""

cleanup() {
  [ -z "$dev_pid" ] || kill -INT "$dev_pid" 2>/dev/null || true
  sleep 5
  docker rm -f "$prefix-pg" >/dev/null 2>&1 || true
  rm -rf "$work"
}
[ -n "${KEEP:-}" ] || trap cleanup EXIT

record() {
  python3 - "$criteria" "$1" "$2" "$3" "$4" <<'PY'
import json, sys
path, ident, passed, measured, note = sys.argv[1:]
value = {"true": True, "false": False, "null": None}[passed]
try:
    measured = json.loads(measured)
except ValueError:
    pass
open(path, "a").write(json.dumps({"id": ident, "pass": value, "measured": measured, "note": note}) + "\n")
PY
}

jwt() {
  python3 - "$1" <<'PY'
import base64, json, sys
enc = lambda o: base64.urlsafe_b64encode(json.dumps(o).encode()).rstrip(b"=").decode()
print(f"{enc({'alg': 'none'})}.{enc({'email': sys.argv[1]})}.x")
PY
}

is_true() { python3 -c 'import json,sys; print("true" if json.loads(sys.argv[1]).get("ok") else "false")' "${1:-{\}}" 2>/dev/null || echo false; }

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=throwaway local CA" \
  -keyout "$work/ca.key" -out "$work/ca.crt" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=host.docker.internal" -keyout "$work/server.key" \
  -out "$work/server.csr" 2>/dev/null
printf 'subjectAltName=DNS:host.docker.internal\n' > "$work/san.cnf"
openssl x509 -req -in "$work/server.csr" -CA "$work/ca.crt" -CAkey "$work/ca.key" \
  -CAcreateserial -days 1 -extfile "$work/san.cnf" -out "$work/server.crt" 2>/dev/null
chmod 644 "$work"/*.crt "$work"/server.key

admin_pw="$(openssl rand -hex 16)"
prov_pw="$(openssl rand -hex 16)"
app_pw="$(openssl rand -hex 16)"

docker run -d --name "$prefix-pg" -p "127.0.0.1:$pg_port:5432" \
  -e POSTGRES_PASSWORD="$admin_pw" -v "$work:/certs:ro" postgres:18 bash -c '
    install -o postgres -g postgres -m 600 /certs/server.key /var/lib/postgresql/server.key
    install -o postgres -g postgres -m 644 /certs/server.crt /var/lib/postgresql/server.crt
    exec docker-entrypoint.sh postgres -c ssl=on \
      -c ssl_cert_file=/var/lib/postgresql/server.crt -c ssl_key_file=/var/lib/postgresql/server.key' >/dev/null
until docker exec "$prefix-pg" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 3
docker exec -i -e PGPASSWORD="$admin_pw" "$prefix-pg" psql -h 127.0.0.1 -U postgres -v ON_ERROR_STOP=1 -At >/dev/null <<SQL
CREATE ROLE prov LOGIN CREATEROLE CREATEDB PASSWORD '$prov_pw';
CREATE ROLE batten_app_login LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB PASSWORD '$app_pw';
CREATE DATABASE desk OWNER prov;
SQL

dsn() { printf 'postgresql://%s:%s@host.docker.internal:%s/desk?sslmode=verify-full&sslrootcert=/certs/ca.crt' "$1" "$2" "$pg_port"; }

docker run --rm --platform linux/amd64 -v "$work/ca.crt:/certs/ca.crt:ro" \
  -e BATTEN_PROVISION_DATABASE_URL="$(dsn prov "$prov_pw")" "$image" provision >"$work/provision.log" 2>&1 \
  && record provision true "$(tail -1 "$work/provision.log")" "tables installed over host.docker.internal" \
  || record provision false null "$(tail -c 300 "$work/provision.log" | tr '\n"' '  ')"

mkdir -p "$work/dev"
cp "$work/ca.crt" "$work/dev/ca.crt"
printf 'FROM %s\nUSER root\nCOPY ca.crt /certs/ca.crt\nUSER batten\n' "$image" > "$work/dev/Dockerfile"
host_material="$(openssl rand -base64 64 | tr '+/' '-_' | tr -d '=\n')"
invites='{"ana@mail.example":"ana@example.org","cam@mail.example":"cam@example.org"}'
python3 - "$work/dev" "$worker" "$origin_host" <<'PY'
import json, sys
dev, worker, host = sys.argv[1:]
config = {
    "name": "bhp-host",
    "main": f"{worker}/src/index.ts",
    "compatibility_date": "2025-11-17",
    "containers": [{"class_name": "HostContainer", "image": f"{dev}/Dockerfile",
                    "instance_type": "standard-1", "max_instances": 1}],
    "durable_objects": {"bindings": [{"name": "HOST", "class_name": "HostContainer"}]},
    "exports": {"HostContainer": {"type": "durable-object", "storage": "sqlite"}},
    "vars": {"ENABLE_INTERNET": "true", "SLEEP_AFTER": "5m", "BATTEN_APP_ORIGIN": f"https://{host}"},
}
open(f"{dev}/wrangler.jsonc", "w").write(json.dumps(config))
PY
umask 077
{
  printf 'BATTEN_DATABASE_URL=%s\n' "$(dsn batten_app_login "$app_pw")"
  printf 'BATTEN_HOST_MATERIAL=%s\n' "$host_material"
  printf 'PROOF_INVITES=%s\n' "$invites"
} > "$work/dev/vars.env"

(cd "$worker" && npm ci --silent >/dev/null 2>&1 || true)
(cd "$worker" && exec node_modules/.bin/wrangler dev --config "$work/dev/wrangler.jsonc" \
  --env-file "$work/dev/vars.env" --port "$dev_port" --ip 127.0.0.1 >"$work/wrangler.log" 2>&1) &
dev_pid=$!

url="http://127.0.0.1:$dev_port"
ana_jwt="$(jwt ana@mail.example)"
ana=(--header "cf-access-jwt-assertion=$ana_jwt")
first="$(python3 "$root/tools/timed_start.py" "$url" "cf-access-jwt-assertion=$ana_jwt" -- true || true)"
record cold_to_first_byte "$([ -n "$first" ] && echo true || echo false)" "${first:-null}" "Worker dev server up, then container started by the first request"
sleep 5

who="$(python3 "$root/tools/proof_client.py" whoami --url "$url" "${ana[@]}" || true)"
record access_jwt_maps "$(is_true "$who")" "${who:-null}" "stub JWT through Worker and Durable Object reaches the shim"
rls="$(python3 "$root/tools/proof_client.py" rls --url "$url" --origin "https://$origin_host" \
  --as-ana "cf-access-jwt-assertion=$ana_jwt" --as-other "cf-access-jwt-assertion=$(jwt cam@mail.example)" || true)"
record rls "$(is_true "$rls")" "${rls:-null}" "cam cannot list ana's request"
probe="$(python3 "$root/tools/proof_client.py" probe --url "$url" "${ana[@]}" || true)"
record unshare_probe true "${probe:-null}" "recorded as found"
sse="$(python3 "$root/tools/proof_client.py" sse --url "$url" --seconds "$sse_seconds" "${ana[@]}" || true)"
record sse_300 "$(is_true "$sse")" "${sse:-null}" "through the local Worker and Durable Object"

python3 - "$criteria" "$out" "$stamp" <<'PY'
import json, sys
criteria = [json.loads(line) for line in open(sys.argv[1])]
json.dump({"platform": "workers-dev-local", "started": sys.argv[3], "criteria": criteria, "cost_note": "none"}, open(sys.argv[2], "w"), indent=2)
PY
echo "$out"
tail -5 "$work/wrangler.log" >&2
