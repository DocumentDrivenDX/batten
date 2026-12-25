#!/usr/bin/env bash
set -euo pipefail

command="${1:-serve}"
export PORT="${PORT:-8080}"

case "$command" in
  probe)
    exec /opt/app/bin/python -P /opt/shim/probe.py
    ;;
  provision)
    exec /opt/operator/bin/python -P /opt/shim/provision.py
    ;;
  shim)
    cd /opt/shim && exec /opt/app/bin/python shim.py
    ;;
  rls-sql)
    exec /opt/operator/bin/python -P /opt/shim/rls_sql.py
    ;;
  serve)
    : "${BATTEN_DATABASE_URL:?}" "${BATTEN_APP_ORIGIN:?}" "${BATTEN_HOST_MATERIAL:?}"
    export DATABRICKS_APP_PORT=8081
    if [ "${PROOF_LOCKLESS:-}" = 1 ]; then
      (cd /srv/app && exec /opt/app/bin/python -P /opt/shim/lockless.py app.bab deployment) &
    else
      (cd /srv/app && exec /opt/app/bin/python -P -m batten.hosting.databricks app.bab deployment) &
    fi
    host=$!
    (cd /opt/shim && exec /opt/app/bin/python shim.py) &
    shim=$!
    trap 'kill "$host" "$shim" 2>/dev/null || true' TERM INT
    while kill -0 "$host" 2>/dev/null && kill -0 "$shim" 2>/dev/null; do sleep 1; done
    kill "$host" "$shim" 2>/dev/null || true
    wait || true
    exit 1
    ;;
  *)
    echo "unknown command: $command" >&2
    exit 2
    ;;
esac
