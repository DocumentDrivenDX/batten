#!/usr/bin/env bash
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/.." && pwd)"
image="${IMAGE:-batten-host-proving:amd64}"
platform="${PLATFORM:-linux/amd64}"
prefix="${NAME_PREFIX:-bhp-local}"
origin_host="desk.example.org"
port="${LOCAL_PORT:-18080}"
sse_seconds="${SSE_SECONDS:-330}"
work="$(mktemp -d)"
results="$here/results"
mkdir -p "$results"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$results/local-$stamp.json"
criteria="$work/criteria.jsonl"
: > "$criteria"

cleanup() {
  docker rm -f "$prefix-host" "$prefix-pg" >/dev/null 2>&1 || true
  docker network rm "$prefix-net" >/dev/null 2>&1 || true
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

docker network create "$prefix-net" >/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=throwaway local CA" \
  -keyout "$work/ca.key" -out "$work/ca.crt" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=pg.local" -keyout "$work/server.key" \
  -out "$work/server.csr" 2>/dev/null
printf 'subjectAltName=DNS:pg.local\n' > "$work/san.cnf"
openssl x509 -req -in "$work/server.csr" -CA "$work/ca.crt" -CAkey "$work/ca.key" \
  -CAcreateserial -days 1 -extfile "$work/san.cnf" -out "$work/server.crt" 2>/dev/null
chmod 644 "$work"/*.crt "$work"/server.key

admin_pw="$(openssl rand -hex 16)"
prov_pw="$(openssl rand -hex 16)"
app_pw="$(openssl rand -hex 16)"

docker run -d --name "$prefix-pg" --network "$prefix-net" --network-alias pg.local \
  -e POSTGRES_PASSWORD="$admin_pw" -v "$work:/certs:ro" postgres:18 bash -c '
    install -o postgres -g postgres -m 600 /certs/server.key /var/lib/postgresql/server.key
    install -o postgres -g postgres -m 644 /certs/server.crt /var/lib/postgresql/server.crt
    exec docker-entrypoint.sh postgres -c ssl=on \
      -c ssl_cert_file=/var/lib/postgresql/server.crt -c ssl_key_file=/var/lib/postgresql/server.key' >/dev/null
until docker exec "$prefix-pg" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 3

psql_admin() { docker exec -i -e PGPASSWORD="$admin_pw" "$prefix-pg" psql -h 127.0.0.1 -U postgres -v ON_ERROR_STOP=1 -At "$@"; }
psql_admin <<SQL >/dev/null
CREATE ROLE prov LOGIN CREATEROLE CREATEDB PASSWORD '$prov_pw';
CREATE ROLE batten_app_login LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB PASSWORD '$app_pw';
CREATE DATABASE desk OWNER prov;
SQL
version="$(psql_admin -c 'SHOW server_version')"

dsn() { printf 'postgresql://%s:%s@pg.local:5432/desk?sslmode=verify-full&sslrootcert=/certs/ca.crt' "$1" "$2"; }
common=(--platform "$platform" --network "$prefix-net" -v "$work/ca.crt:/certs/ca.crt:ro")

provision_log="$work/provision.log"
if docker run --rm "${common[@]}" -e BATTEN_PROVISION_DATABASE_URL="$(dsn prov "$prov_pw")" \
    "$image" provision >"$provision_log" 2>&1; then
  flags="$(tail -1 "$provision_log")"
  ok="$(python3 -c 'import json,sys; v=json.loads(sys.argv[1]); f=v["runtime_flags"]; print("true" if not f["super"] and not f["createrole"] else "false")' "$flags")"
  record provision true "$flags" "tables installed by a login that is not a superuser"
  record runtime_login_flags "$ok" "$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1])["runtime_flags"]))' "$flags")" "runtime login must be neither superuser nor CREATEROLE"
else
  record provision false "$(tail -c 600 "$provision_log" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')" "provision failed"
fi

host_material="$(openssl rand -base64 64 | tr '+/' '-_' | tr -d '=\n')"
invites='{"ana@mail.example":"ana@example.org","ben@mail.example":"ben@example.org","cam@mail.example":"cam@example.org"}'
url="http://127.0.0.1:$port"
is_true() { python3 -c 'import json,sys; print("true" if json.loads(sys.argv[1]).get("ok") else "false")' "${1:-{\}}" 2>/dev/null || echo false; }

serve() {
  t0="$(python3 -c 'import time; print(time.monotonic())')"
  docker rm -f "$prefix-host" >/dev/null 2>&1 || true
  docker run -d --name "$prefix-host" "${common[@]}" -p "127.0.0.1:$port:8080" \
    -e BATTEN_DATABASE_URL="$(dsn batten_app_login "$app_pw")" \
    -e BATTEN_APP_ORIGIN="https://$origin_host" -e BATTEN_HOST_MATERIAL="$host_material" \
    -e PROOF_INVITES="$invites" "$1" serve >/dev/null
}

sql="$(docker run --rm "${common[@]}" -e BATTEN_DATABASE_URL="$(dsn batten_app_login "$app_pw")" "$image" rls-sql 2>&1 | tail -1)"
record rls_sql "$(is_true "$sql")" "$sql" "runtime login with SET LOCAL ROLE: ana sees her row, cam and ben do not, cam cannot update it; connection is verify-full TLS"

serve "$image"
sleep 45
state="$(docker inspect -f '{{.State.Status}}' "$prefix-host")"
record host_start_stock "$([ "$state" = running ] && echo true || echo false)" "$(docker logs "$prefix-host" 2>&1 | grep -E 'Error|refused|No module' | tail -3 | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')" "stock image: the host with the databricks-apps lock and an installed-tables deployment"

serve "$image-variant"
ana_jwt="$(jwt ana@mail.example)"
docker rm -f "$prefix-host" >/dev/null 2>&1 || true
timing="$(python3 "$root/tools/timed_start.py" "$url" "cf-access-jwt-assertion=$ana_jwt" -- docker run -d --name "$prefix-host" "${common[@]}" -p "127.0.0.1:$port:8080" \
  -e BATTEN_DATABASE_URL="$(dsn batten_app_login "$app_pw")" \
  -e BATTEN_APP_ORIGIN="https://$origin_host" -e BATTEN_HOST_MATERIAL="$host_material" \
  -e PROOF_INVITES="$invites" "$image-variant" serve || true)"
shim="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("shim") or "")' "${timing:-{\}}")"
hostup="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("host") or "")' "${timing:-{\}}")"
record first_byte_shim_seconds "$([ -n "$shim" ] && echo true || echo false)" "${shim:-null}" "docker run to first byte of /_proof/healthz (variant image, $platform, emulated on an arm64 machine)"
record first_byte_host_seconds "$([ -n "$hostup" ] && echo true || echo false)" "${hostup:-null}" "docker run to first 200 from the host's /api/session (variant image, locks bypassed)"
docker logs "$prefix-host" 2>&1 | tail -15 > "$work/hostlog.txt" || true

ana=(--header "cf-access-jwt-assertion=$ana_jwt")
who="$(python3 "$root/tools/proof_client.py" whoami --url "$url" "${ana[@]}" || true)"
record whoami "$(is_true "$who")" "${who:-null}" "shim maps the JWT email to an invited person"

rls="$(python3 "$root/tools/proof_client.py" rls --url "$url" --origin "https://$origin_host" \
  --as-ana "cf-access-jwt-assertion=$ana_jwt" \
  --as-other "cf-access-jwt-assertion=$(jwt cam@mail.example)" || true)"
record rls_http "$(is_true "$rls")" "${rls:-null}" "through the host's own routes, cam cannot list ana's request (variant image)"

probe="$(python3 "$root/tools/proof_client.py" probe --url "$url" "${ana[@]}" || true)"
record unshare_probe true "${probe:-null}" "unshare probe inside the container, recorded as found"
wheels="$(python3 -c 'import json,sys; b=json.loads(sys.argv[1])["body"]; bad=[k for k,v in b["imports"].items() if v.startswith("failed")]; print(json.dumps({"ok": b["machine"]=="x86_64" and not bad, "machine": b["machine"], "failed": bad, "imports": b["imports"]}))' "${probe:-{\}}" 2>/dev/null || echo '{"ok": false}')"
record wheels_import "$(is_true "$wheels")" "$wheels" "compiled wheels import on amd64"

sse="$(python3 "$root/tools/proof_client.py" sse --url "$url" --seconds "$sse_seconds" "${ana[@]}" || true)"
record sse_300 "$(is_true "$sse")" "${sse:-null}" "no platform proxy locally; proves the shim and image hold a stream past 300 s"

python3 - "$criteria" "$out" "$stamp" "$version" "$image" <<'PY'
import json, sys
criteria = [json.loads(line) for line in open(sys.argv[1])]
json.dump({"platform": "local-docker", "started": sys.argv[3], "postgres": sys.argv[4], "image": sys.argv[5], "criteria": criteria, "cost_note": "none"}, open(sys.argv[2], "w"), indent=2)
PY
echo "$out"
cat "$work/hostlog.txt" >&2
