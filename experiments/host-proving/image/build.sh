#!/usr/bin/env bash
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
platform="${PLATFORM:-linux/amd64}"
tag="${IMAGE:-batten-host-proving:${platform##*/}}"
ctx="${BUILD_DIR:-$(mktemp -d)}"
mkdir -p "$ctx/app/wheels"

cd "$repo"
for package in batten-storage batten batten-local batten-tether; do
  uv build --wheel "packages/$package" --out-dir "$ctx/app/wheels" >&2
done
rm -f "$ctx/app/wheels/.gitignore"

pythonpath="$(.venv/bin/python - <<'PY'
import os, tomllib
paths = tomllib.load(open("pyproject.toml", "rb"))["tool"]["pytest"]["ini_options"]["pythonpath"]
print(":".join(os.path.abspath(p) for p in paths))
PY
)"
facts="$(PYTHONPATH="$pythonpath" .venv/bin/python "$here/make_deployment.py" "$repo" "$ctx/app" "$ctx/operator" | tail -1)"
sha="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["BATTEN_ENVIRONMENT_SHA256"])' "$facts")"
url="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["umf_runtime_url"])' "$facts")"
cp "$here"/{Dockerfile,Dockerfile.variant,shim.py,probe.py,provision.py,rls_sql.py,lockless.py,entrypoint.sh} "$ctx/"

docker build --platform "$platform" \
  --build-arg "ENVIRONMENT_SHA256=$sha" --build-arg "UMF_RUNTIME_URL=$url" \
  -t "$tag" "$ctx" >&2
docker build --platform "$platform" --build-arg "BASE=$tag" -f "$ctx/Dockerfile.variant" -t "$tag-variant" "$ctx" >&2
echo "$tag"
