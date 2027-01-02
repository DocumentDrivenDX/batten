#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
source "$here/env.sh"

found=()
probe() { if "${@:2}" >/dev/null 2>&1; then found+=("$1"); fi; }

probe "run service $SERVICE" gcloud beta run services describe "$SERVICE" --region "$GCP_REGION"
probe "run job $JOB" gcloud run jobs describe "$JOB" --region "$GCP_REGION"
probe "cloud sql instance $SQL_INSTANCE" gcloud sql instances describe "$SQL_INSTANCE"
probe "bucket gs://$BUCKET" gcloud storage buckets describe "gs://$BUCKET"
for s in "${SECRETS[@]}"; do probe "secret $s" gcloud secrets describe "$s"; done
probe "artifact registry repo $AR_REPO" gcloud artifacts repositories describe "$AR_REPO" --location "$GCP_REGION"
probe "service account $RUN_SA" gcloud iam service-accounts describe "$RUN_SA"
probe "vpc peering for $NETWORK" bash -c "gcloud services vpc-peerings list --network '$NETWORK' --format='value(peering)' | grep -q ."
probe "address range $PSA_RANGE" gcloud compute addresses describe "$PSA_RANGE" --global
probe "subnet $SUBNET" gcloud compute networks subnets describe "$SUBNET" --region "$GCP_REGION"
probe "network $NETWORK" gcloud compute networks describe "$NETWORK"

if [ "${#found[@]}" -eq 0 ]; then echo "nothing to delete under prefix $P in $GCP_PROJECT"; exit 0; fi
echo "project $GCP_PROJECT will lose:"
printf '  %s\n' "${found[@]}"
if [ "${1:-}" != "--yes" ]; then echo "re-run with --yes to delete"; exit 2; fi

gcloud beta run services delete "$SERVICE" --region "$GCP_REGION" --quiet 2>/dev/null || true
gcloud run jobs delete "$JOB" --region "$GCP_REGION" --quiet 2>/dev/null || true
gcloud sql instances patch "$SQL_INSTANCE" --no-deletion-protection --quiet 2>/dev/null || true
gcloud sql instances delete "$SQL_INSTANCE" --quiet 2>/dev/null || true
gcloud storage rm -r "gs://$BUCKET" 2>/dev/null || true
for s in "${SECRETS[@]}"; do gcloud secrets delete "$s" --quiet 2>/dev/null || true; done
gcloud artifacts repositories delete "$AR_REPO" --location "$GCP_REGION" --quiet 2>/dev/null || true
gcloud iam service-accounts delete "$RUN_SA" --quiet 2>/dev/null || true
gcloud services vpc-peerings delete --network "$NETWORK" --service servicenetworking.googleapis.com --quiet 2>/dev/null || true
gcloud compute addresses delete "$PSA_RANGE" --global --quiet 2>/dev/null || true
gcloud compute networks subnets delete "$SUBNET" --region "$GCP_REGION" --quiet 2>/dev/null || true
gcloud compute networks delete "$NETWORK" --quiet 2>/dev/null || true

left=()
probe_left() { if "${@:2}" >/dev/null 2>&1; then left+=("$1"); fi; }
probe_left "cloud sql instance $SQL_INSTANCE" gcloud sql instances describe "$SQL_INSTANCE"
probe_left "subnet $SUBNET" gcloud compute networks subnets describe "$SUBNET" --region "$GCP_REGION"
probe_left "network $NETWORK" gcloud compute networks describe "$NETWORK"
if [ "${#left[@]}" -gt 0 ]; then
  echo "still present (the peering may need a few minutes after the instance is gone; run again):"
  printf '  %s\n' "${left[@]}"
  exit 1
fi
echo "deleted"
echo "note: Cloud SQL instance name $SQL_INSTANCE cannot be reused for about a week; set SQL_INSTANCE to a new name for the next run"
