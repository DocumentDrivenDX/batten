#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
source "$here/env.sh"
: "${IMAGE_SRC:?set IMAGE_SRC to the local linux/amd64 docker tag of the batten-host-proving image}"
: "${IAP_USER_EMAIL:?set IAP_USER_EMAIL (or OUTSIDE_EMAIL) to the Google identity IAP will admit, mapped to ana@example.org}"
IDLE_WAIT_SECONDS="${IDLE_WAIT_SECONDS:-900}"
client="$here/../tools/proof_client.py"
started="$(date -u +%FT%TZ)"
out="$here/../results/gcp-$(date -u +%Y%m%dT%H%M%SZ).json"
crit_file="$(mktemp)"
workdir="$(mktemp -d)"
mkdir -p "$here/../results"

crit() { jq -nc --arg id "$1" --argjson pass "$2" --argjson measured "$3" --arg note "$4" \
  '{id:$id,pass:$pass,measured:$measured,note:$note}' >>"$crit_file"; }
finish() {
  jq -s --arg started "$started" --arg finished "$(date -u +%FT%TZ)" \
    '{platform:"gcp-cloud-run",started:$started,finished:$finished,criteria:.,cost_note:"see gcp/COSTS.md"}' \
    "$crit_file" >"$out"
  rm -rf "$workdir" "$crit_file"
  echo "results: $out"
}
trap finish EXIT

secret_put() {
  if gcloud secrets describe "$1" >/dev/null 2>&1; then gcloud secrets versions add "$1" --data-file=- >/dev/null
  else gcloud secrets create "$1" --replication-policy=automatic --labels="$LABEL" --data-file=- >/dev/null; fi
}
secret_get() { gcloud secrets versions access latest --secret="$1" 2>/dev/null || true; }
password() { local v; v="$(secret_get "$1")"; if [ -z "$v" ]; then v="$(openssl rand -hex 16)"; printf %s "$v" | secret_put "$1"; fi; printf %s "$v"; }

sql_file() {
  printf '%s\n' "$1" >"$workdir/q.sql"
  gcloud storage cp "$workdir/q.sql" "gs://$BUCKET/q.sql" >/dev/null
  gcloud sql import sql "$SQL_INSTANCE" "gs://$BUCKET/q.sql" --database=postgres --user="$PROVISION_USER" --quiet
}
sql_query() {
  local obj="gs://$BUCKET/out-$RANDOM.csv"
  gcloud sql export csv "$SQL_INSTANCE" "$obj" --database=postgres --user="$PROVISION_USER" --query="$1" --quiet >/dev/null
  gcloud storage cat "$obj"
}
token() {
  local aud="${1:-}" tok="${2:-}"
  if [ -n "$tok" ]; then printf %s "$tok"; elif [ -n "$aud" ]; then gcloud auth print-identity-token --audience="$aud"; fi
}
tok1="$(token "${IAP_AUDIENCE:-}" "${IAP_TOKEN:-}")"
tok2="$(token "${IAP_AUDIENCE_2:-}" "${IAP_TOKEN_2:-}")"

gcloud services enable run.googleapis.com sqladmin.googleapis.com compute.googleapis.com \
  servicenetworking.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com \
  iap.googleapis.com logging.googleapis.com storage.googleapis.com iam.googleapis.com cloudresourcemanager.googleapis.com
gcloud beta services identity create --service=iap.googleapis.com >/dev/null || true
project_number="$(gcloud projects describe "$GCP_PROJECT" --format='value(projectNumber)')"

[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$IMAGE_SRC")" = "linux/amd64" ] || { echo "IMAGE_SRC is not linux/amd64" >&2; exit 1; }
gcloud artifacts repositories describe "$AR_REPO" --location "$GCP_REGION" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$AR_REPO" --repository-format=docker --location "$GCP_REGION" --labels="$LABEL"
gcloud auth configure-docker "${GCP_REGION}-docker.pkg.dev" --quiet
docker tag "$IMAGE_SRC" "$IMAGE"
docker push "$IMAGE"

gcloud compute networks describe "$NETWORK" >/dev/null 2>&1 || gcloud compute networks create "$NETWORK" --subnet-mode=custom
gcloud compute networks subnets describe "$SUBNET" --region "$GCP_REGION" >/dev/null 2>&1 ||
  gcloud compute networks subnets create "$SUBNET" --network "$NETWORK" --region "$GCP_REGION" --range=10.20.0.0/24
gcloud compute addresses describe "$PSA_RANGE" --global >/dev/null 2>&1 ||
  gcloud compute addresses create "$PSA_RANGE" --global --purpose=VPC_PEERING --prefix-length=20 --network "$NETWORK"
[ -n "$(gcloud services vpc-peerings list --network "$NETWORK" --format='value(peering)')" ] ||
  gcloud services vpc-peerings connect --service=servicenetworking.googleapis.com --ranges="$PSA_RANGE" --network "$NETWORK"

address=(--no-assign-ip)
[ -z "${PUBLIC_AUTHORIZED_NETWORKS:-}" ] || address=(--assign-ip "--authorized-networks=$PUBLIC_AUTHORIZED_NETWORKS")
gcloud sql instances describe "$SQL_INSTANCE" >/dev/null 2>&1 ||
  gcloud sql instances create "$SQL_INSTANCE" --database-version=POSTGRES_18 --edition=ENTERPRISE \
    --tier=db-f1-micro --region "$GCP_REGION" --availability-type=ZONAL --no-backup \
    --storage-type=SSD --storage-size=10 --no-storage-auto-increase \
    --network="projects/$GCP_PROJECT/global/networks/$NETWORK" --allocated-ip-range-name="$PSA_RANGE" "${address[@]}" \
    --ssl-mode=ENCRYPTED_ONLY --server-ca-mode=GOOGLE_MANAGED_CAS_CA --no-deletion-protection
gcloud sql instances patch "$SQL_INSTANCE" --update-labels="$LABEL" --quiet >/dev/null
gcloud sql databases describe batten --instance "$SQL_INSTANCE" >/dev/null 2>&1 || gcloud sql databases create batten --instance "$SQL_INSTANCE"

runtime_pw="$(password "${P}-runtime-password")"
provision_pw="$(password "${P}-provision-password")"
for pair in "$RUNTIME_USER:$runtime_pw" "$PROVISION_USER:$provision_pw"; do
  u="${pair%%:*}"; pw="${pair#*:}"
  gcloud sql users create "$u" --instance "$SQL_INSTANCE" --password "$pw" 2>/dev/null ||
    gcloud sql users set-password "$u" --instance "$SQL_INSTANCE" --password "$pw"
done

gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1 ||
  gcloud storage buckets create "gs://$BUCKET" --location "$GCP_REGION" --uniform-bucket-level-access
gcloud storage buckets update "gs://$BUCKET" --update-labels="$LABEL" >/dev/null
sql_sa="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(serviceAccountEmailAddress)')"
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --member="serviceAccount:$sql_sa" --role=roles/storage.objectAdmin >/dev/null
sql_file "ALTER ROLE $RUNTIME_USER NOCREATEROLE NOSUPERUSER;"

dns_name="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(dnsName)')"
[ -n "$dns_name" ] || dns_name="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(dnsNames[0].name)')"
private_ip="$(gcloud sql instances describe "$SQL_INSTANCE" --format=json | python3 -c 'import json,sys; print(next((a["ipAddress"] for a in json.load(sys.stdin).get("ipAddresses", []) if a["type"] == sys.argv[1]), ""))' PRIVATE)"
db_host="${dns_name:-$private_ip}"
gcloud sql instances describe "$SQL_INSTANCE" --format='value(serverCaCert.cert)' | secret_put "${P}-sql-ca"
opts="sslmode=verify-full&sslrootcert=/certs/ca.pem"
if [ -n "${PUBLIC_AUTHORIZED_NETWORKS:-}" ]; then
  public_ip="$(gcloud sql instances describe "$SQL_INSTANCE" --format=json | python3 -c 'import json,sys; print(next((a["ipAddress"] for a in json.load(sys.stdin).get("ipAddresses", []) if a["type"] == sys.argv[1]), ""))' PRIMARY)"
  printf 'postgresql://%s:%s@%s:5432/batten?sslmode=verify-full' "$RUNTIME_USER" "$runtime_pw" "${dns_name:-$public_ip}" | secret_put "${P}-public-database-url"
fi
printf 'postgresql://%s:%s@%s:5432/batten?%s' "$RUNTIME_USER" "$runtime_pw" "$db_host" "$opts" | secret_put "${P}-database-url"
printf 'postgresql://%s:%s@%s:5432/batten?%s' "$PROVISION_USER" "$provision_pw" "$db_host" "$opts" | secret_put "${P}-provision-url"
gcloud secrets describe "${P}-host-material" >/dev/null 2>&1 || openssl rand -base64 64 | tr '+/' '-_' | tr -d '=\n' | secret_put "${P}-host-material"

gcloud iam service-accounts describe "$RUN_SA" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$RUN_SA_NAME" --display-name "$P runtime"
for s in "${P}-database-url" "${P}-provision-url" "${P}-host-material" "${P}-sql-ca"; do
  gcloud secrets add-iam-policy-binding "$s" --member="serviceAccount:$RUN_SA" --role=roles/secretmanager.secretAccessor >/dev/null
done

vpc=(--network "$NETWORK" --subnet "$SUBNET" --vpc-egress=private-ranges-only)
jq -n --arg a "$IAP_USER_EMAIL" --arg b "${IAP_USER_EMAIL_2:-}" \
  '{PROOF_INVITES: ({($a):"ana@example.org"} + (if $b == "" then {} else {($b):"ben@example.org"} end) | tojson), BATTEN_APP_ORIGIN:"https://placeholder.invalid"}' >"$workdir/env.yaml"

gcloud beta run deploy "$SERVICE" --image "$IMAGE" --region "$GCP_REGION" --execution-environment=gen2 \
  --min-instances=0 --max-instances=1 --timeout=3600 --port=8080 --no-allow-unauthenticated --iap \
  --service-account "$RUN_SA" --labels="$LABEL" "${vpc[@]}" --env-vars-file="$workdir/env.yaml" \
  --set-secrets="BATTEN_DATABASE_URL=${P}-database-url:latest,BATTEN_HOST_MATERIAL=${P}-host-material:latest,/certs/ca.pem=${P}-sql-ca:latest"
url="$(gcloud run services describe "$SERVICE" --region "$GCP_REGION" --format='value(status.url)')"
gcloud run services update "$SERVICE" --region "$GCP_REGION" --update-env-vars="BATTEN_APP_ORIGIN=$url" >/dev/null
gcloud run services add-iam-policy-binding "$SERVICE" --region "$GCP_REGION" \
  --member="serviceAccount:service-${project_number}@gcp-sa-iap.iam.gserviceaccount.com" --role=roles/run.invoker >/dev/null
for e in "$IAP_USER_EMAIL" "${IAP_USER_EMAIL_2:-}"; do
  [ -z "$e" ] || gcloud beta iap web add-iam-policy-binding --resource-type=cloud-run --service="$SERVICE" \
    --region "$GCP_REGION" --member="user:$e" --role=roles/iap.httpsResourceAccessor >/dev/null
done

gcloud run jobs deploy "$JOB" --image "$IMAGE" --region "$GCP_REGION" --args=provision --max-retries=0 --task-timeout=600 \
  --service-account "$RUN_SA" --labels="$LABEL" "${vpc[@]}" \
  --set-env-vars="BATTEN_RUNTIME_ROLE=$RUNTIME_USER" \
  --set-secrets="BATTEN_PROVISION_DATABASE_URL=${P}-provision-url:latest,/certs/ca.pem=${P}-sql-ca:latest"
prov_rc=0
gcloud run jobs execute "$JOB" --region "$GCP_REGION" --wait || prov_rc=$?
flags="$(sql_query "select rolname, rolsuper, rolcreaterole from pg_roles where rolname = '$RUNTIME_USER'" || true)"
super="$(printf %s "$flags" | awk -F, -v r="$RUNTIME_USER" '$1==r{print $2}' | tr -d '\r ')"
crole="$(printf %s "$flags" | awk -F, -v r="$RUNTIME_USER" '$1==r{print $3}' | tr -d '\r ')"
if [ "$prov_rc" -eq 0 ] && [ "$super" = f ] && [ "$crole" = f ]; then pp=true; else pp=false; fi
crit provision "$pp" "$(jq -nc --argjson rc "$prov_rc" --arg s "$super" --arg c "$crole" '{job_exit_code:$rc,rolsuper:$s,rolcreaterole:$c}')" \
  "runtime login flags read through Cloud SQL export from the provisioning user; t/f as reported by PostgreSQL"

auth=()
[ -z "$tok1" ] || auth=(--header "Authorization=Bearer $tok1")
client() { python3 -I "$client" "$@"; }

if [ -z "$tok1" ]; then
  for id in start_checks rls sse_300 cold_start; do
    crit "$id" null null "no IAP_TOKEN or IAP_AUDIENCE: IAP rejects every request without an identity token for the OAuth client audience"
  done
  crit verify_full null "$(jq -nc --arg h "$db_host" --arg d "$dns_name" '{db_host:$h,per_instance_dns_name:$d}')" "needs the host to start; see start_checks"
else
  hz=0; hz_out="$(curl -sS -m 300 -H "Authorization: Bearer $tok1" "$url/_proof/healthz" 2>&1)" || hz=$?
  sleep 20
  logs="$(gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=$SERVICE" \
    --freshness=30m --limit=200 --format='value(textPayload)' | grep -iE 'start.?check' || true)"
  if [ "$hz" -eq 0 ] && [[ "$hz_out" == ok* ]] && [[ "$logs" == *18* ]] && [[ "$logs" == *verify-full* ]]; then sc=true; else sc=false; fi
  crit start_checks "$sc" "$(jq -nc --arg h "$hz_out" --arg l "$logs" '{healthz:$h,start_check_log_lines:$l}')" \
    "log line wording was not known when this script was written; the matching lines are recorded verbatim"
  crit verify_full "$sc" "$(jq -nc --arg h "$db_host" --arg d "$dns_name" --arg i "$private_ip" '{db_host:$h,per_instance_dns_name:$d,private_ip:$i}')" \
    "pass means the host started with sslmode=verify-full against the host shown; empty per_instance_dns_name means the instance exposed none and the private IP was used"

  if [ -n "$tok2" ]; then
    r=0; rls_out="$(client rls --url "$url" --as-ana "Authorization=Bearer $tok1" --as-ben "Authorization=Bearer $tok2")" || r=$?
    crit rls "$([ "$r" -eq 0 ] && echo true || echo false)" "$rls_out" "two IAP identities, mapped to ana and ben"
  else
    crit rls null null "needs a second IAP-allowed Google identity: set IAP_USER_EMAIL_2 (mapped to ben@example.org) and IAP_TOKEN_2 or IAP_AUDIENCE_2"
  fi

  r=0; sse_out="$(client sse --url "$url/_proof/sse?seconds=330" --seconds 330 "${auth[@]}")" || r=$?
  crit sse_300 "$([ "$r" -eq 0 ] && echo true || echo false)" "$sse_out" "SSE held open for 330 s through IAP"

  runs=()
  all=true
  for _ in 1 2 3; do
    gcloud run services update "$SERVICE" --region "$GCP_REGION" --min-instances=0 >/dev/null
    sleep "$IDLE_WAIT_SECONDS"
    r=0; fb="$(client firstbyte --url "$url/_proof/healthz" "${auth[@]}")" || r=$?
    [ "$r" -eq 0 ] || all=false
    runs+=("$fb")
  done
  crit cold_start "$all" "$(printf '%s\n' "${runs[@]}" | jq -sc .)" "first byte after IDLE_WAIT_SECONDS=$IDLE_WAIT_SECONDS idle, min instances 0; instance count was not read from metrics"
fi

if [ -n "$tok1" ]; then
  r=0; probe_out="$(client probe --url "$url/_proof/probe" "${auth[@]}")" || r=$?
  crit unshare_probe null "$(printf %s "$probe_out" | jq -c . 2>/dev/null || jq -nc --arg s "$probe_out" '$s')" "recorded verbatim, client exit code $r; judge against the study"
else
  crit unshare_probe null null "needs IAP token"
fi
