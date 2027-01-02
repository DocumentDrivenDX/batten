#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/env.sh"

APP_IDS="$(cf GET "/access/apps?per_page=100" | jget "' '.join(a['id'] for a in d['result'] if a['name']=='$WORKER_NAME')" || true)"
POLICY_IDS="$(cf GET "/access/policies" | jget "' '.join(p['id'] for p in d['result'] if p['name']=='$WORKER_NAME-allow')" || true)"
OTP_ID="$(cat "$STATE_DIR/otp_created" 2>/dev/null || true)"
NEON_IDS="$(neon GET "/projects?limit=400" | jget "' '.join(p['id'] for p in d['projects'] if p['name']=='$NAME_PREFIX')" || true)"
WORKER_THERE=no
cf GET "/workers/scripts/$WORKER_NAME/settings" >/dev/null 2>&1 && WORKER_THERE=yes

echo "Neon projects named $NAME_PREFIX: ${NEON_IDS:-none}"
echo "Access applications named $WORKER_NAME: ${APP_IDS:-none}"
echo "Access policies named $WORKER_NAME-allow: ${POLICY_IDS:-none}"
echo "One-time PIN provider created by run.sh: ${OTP_ID:-none}"
echo "Worker $WORKER_NAME (with its Durable Object and container): $WORKER_THERE"
echo "Registry image $WORKER_NAME:$IMAGE_TAG (deleted if present)"

if [ "${1:-}" != "--yes" ]; then
  echo "Nothing removed. Re-run with --yes to remove the items above." >&2
  exit 2
fi

for id in $APP_IDS; do cf DELETE "/access/apps/$id" >/dev/null || echo "warn: access app $id not removed"; done
for id in $POLICY_IDS; do cf DELETE "/access/policies/$id" >/dev/null || echo "warn: access policy $id not removed"; done
[ -z "$OTP_ID" ] || cf DELETE "/access/identity_providers/$OTP_ID" >/dev/null || echo "warn: OTP provider $OTP_ID not removed"

if [ "$WORKER_THERE" = yes ]; then
  wr delete --name "$WORKER_NAME" --force || echo "warn: worker delete failed"
fi
wr containers list 2>/dev/null | grep -i "$WORKER_NAME" || true
wr containers images delete "$WORKER_NAME:$IMAGE_TAG" || echo "warn: image not removed (may be absent)"
echo "Check the dashboard Containers page: a container application named after $WORKER_NAME must be gone."

for id in $NEON_IDS; do neon DELETE "/projects/$id" >/dev/null || echo "warn: neon project $id not removed"; done
rm -rf "$STATE_DIR" "$HERE/worker/wrangler.deploy.jsonc"
echo "Teardown finished."
