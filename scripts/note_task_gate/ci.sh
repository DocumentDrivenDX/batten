#!/bin/bash
set -eu
target=$1
directory=$2
python=${BATTEN_GATE_PYTHON:-python3}
unset PYTHONPATH PYTHONHOME PYTHONOPTIMIZE
export PYTHONNOUSERSITE=1
if [ -e "$directory" ] || [ -L "$directory" ]; then
    echo "CI receipt directory already exists" >&2
    exit 2
fi
cleanup() {
    "$python" -c 'import shutil,sys; from pathlib import Path
root = Path(sys.argv[1])
for name in ("20261111", "catalog-wheels", "postgres-macos-wheels", "postgres-linux-wheels", "postgres-apps-wheels"):
    data = root / name
    if data.is_dir():
        shutil.rmtree(data)
for name in ("packet.tar.gz", "macos-uv"):
    (root / name).unlink(missing_ok=True)' "$directory"
}
trap cleanup EXIT
"$python" scripts/note_task_gate/prepare_ci.py "$directory"
args=()
if [ "$target" = verify ] || [ "$target" = workers ]; then
    if [ "$target" = workers ] || [ -n "${BATTEN_CATALOG_RELEASE:-}${BATTEN_CATALOG_ASSET_SHA256:-}${BATTEN_CATALOG_LOCK_SHA256:-}" ]; then
        "$python" scripts/note_task_gate/prepare_catalog_ci.py "$directory" \
            --release "${BATTEN_CATALOG_RELEASE:?Set the catalog release tag}" \
            --asset-sha256 "${BATTEN_CATALOG_ASSET_SHA256:?Set the catalog archive digest}" \
            --lock-sha256 "${BATTEN_CATALOG_LOCK_SHA256:?Set the catalog wheel lock digest}"
        args+=(--catalog-wheelhouse "$directory/catalog-wheels"
               --catalog-lock-sha256 "$BATTEN_CATALOG_LOCK_SHA256")
        if [ "$target" = workers ]; then
            target=workers-catalog
        fi
    fi
fi
postgres_reader() {
    local host=$1 asset_sha manifest_sha release
    case "$host" in
        macos)
            asset_sha=${BATTEN_POSTGRES_MACOS_ASSET_SHA256:?Set the macOS reader archive digest}
            manifest_sha=${BATTEN_POSTGRES_MACOS_MANIFEST_SHA256:?Set the macOS reader manifest digest}
            release=${BATTEN_POSTGRES_RELEASE:?Set the PostgreSQL reader release}
            ;;
        linux)
            asset_sha=${BATTEN_POSTGRES_LINUX_ASSET_SHA256:?Set the Linux reader archive digest}
            manifest_sha=${BATTEN_POSTGRES_LINUX_MANIFEST_SHA256:?Set the Linux reader manifest digest}
            release=${BATTEN_POSTGRES_RELEASE:?Set the PostgreSQL reader release}
            ;;
        apps)
            asset_sha=${BATTEN_POSTGRES_APPS_ASSET_SHA256:?Set the Apps reader archive digest}
            manifest_sha=${BATTEN_POSTGRES_APPS_MANIFEST_SHA256:?Set the Apps reader manifest digest}
            release=${BATTEN_POSTGRES_APPS_RELEASE:?Set the Apps reader release}
            ;;
    esac
    "$python" scripts/note_task_gate/prepare_postgres_ci.py "$directory" \
        --target "$host" --release "$release" \
        --asset-sha256 "$asset_sha" --manifest-sha256 "$manifest_sha"
    if [ "$target" = "$host" ]; then
        args+=(--postgres-reader-wheels "$directory/postgres-$host-wheels"
               --postgres-reader-manifest-sha256 "$manifest_sha")
    fi
}
if [ "$target" = verify ]; then
    if [ -n "${BATTEN_POSTGRES_RELEASE:-}" ]; then
        postgres_reader macos
        postgres_reader linux
    fi
    if [ -n "${BATTEN_POSTGRES_APPS_RELEASE:-}" ]; then
        postgres_reader apps
    fi
elif [ "$target" = macos ] || [ "$target" = linux ] || [ "$target" = apps ]; then
    postgres_reader "$target"
fi
case "$target" in
    verify|linux) ;;
    macos)
        gate_uv=${BATTEN_GATE_UV:-}
        if [ -z "$gate_uv" ]; then
            gate_uv="$directory/macos-uv"
            "$python" scripts/note_task_gate/prepare_macos_uv.py "$gate_uv"
        fi
        args+=(--uv "$gate_uv"
               --pg-bin "${BATTEN_GATE_PG_BIN:-/opt/homebrew/bin}")
        ;;
    apps)
        args+=(--profile aidev-cus --app "${BATTEN_DATABRICKS_APP:?Set the dedicated qualification app}"
               --workspace-host "${BATTEN_DATABRICKS_HOST:?Set the workspace host}"
               --workspace-id "${BATTEN_DATABRICKS_WORKSPACE_ID:?Set the workspace ID}")
        ;;
    workers|workers-catalog)
        args+=(--cloudflare-account "${CLOUDFLARE_ACCOUNT_ID:?Select the qualification account}")
        ;;
    *) echo "Unknown gate target" >&2; exit 2 ;;
esac
"$python" scripts/note_task_gate/gate.py "$target" \
    --packet "$directory/20261111" --receipt "$directory/receipt.json" ${args[@]+"${args[@]}"}
